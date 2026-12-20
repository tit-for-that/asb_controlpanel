"""Copia de seguridad en un NAS (Configuración → Panel → Backups → «Copia en NAS»).

El mismo backup que se descarga (backup.py: sin logs), pero CIFRADO con la contraseña de las copias
(backup.Encryptor: AES-256-GCM, clave con scrypt) y subido a una carpeta compartida del NAS:

- SMB/CIFS (lo normal en una carpeta compartida de OpenMediaVault, Synology, Windows…) con «smbclient», el cliente
  oficial de Samba (paquete de Debian; actualizaciones de seguridad con apt). Se usa en espacio de usuario: no se
  monta nada en el sistema, así que funciona igual en un LXC sin privilegios, en Docker y en una instalación a mano.
  La contraseña le llega por una tubería (PASSWD_FD): no aparece en la línea de órdenes ni en el entorno.
- SFTP (el servicio SSH del NAS) con paramiko (paquete de Debian python3-paramiko). La huella del servidor se guarda
  la primera vez que se conecta (como hace ssh) y, si cambia, no se envía nada hasta que se acepte en la página.

Archivos (carpeta del panel, permisos 600):
  nas.json         ajustes (sin contraseñas) y la clave pública del servidor SFTP           → entra en los backups
  nas-secret.json  contraseña del NAS y contraseña de las copias                            → entra en los backups
  nas-state.json   resultado de la última copia, la lista del NAS y la programación         → no (es de este equipo)

Las contraseñas nunca vuelven al navegador (solo «guardada») ni se escriben en logs. En el NAS solo se borran copias
de este panel: atomicmarket-backup-<equipo>-<AAAAMMDD-HHMMSS>.tar.bz2.enc (y sus .part a medias); nada más.
"""
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import i18n

SETTINGS_FILE = "nas.json"
SECRET_FILE = "nas-secret.json"
STATE_FILE = "nas-state.json"
PROTOCOLS = ("smb", "sftp")
DEFAULT_PORT = {"smb": 445, "sftp": 22}
MODES = ("interval", "daily")
DEFAULTS = {"protocol": "smb", "host": "", "port": None, "user": "", "share": "", "dir": "", "auto": False,
            "mode": "daily", "every_hours": 24, "at": "03:30", "keep": 14, "hostkey": None}
KEEP_MAX = 365
HOURS_MAX = 168
PW_MIN = 12               # contraseña de las copias
PW_MAX = 256
RETRY_SECS = 3600         # tras un fallo de la copia automática, se reintenta a la hora (hasta RETRIES veces)
RETRIES = 3
FIRST_DELAY = 600         # «cada N horas» recién activado: la primera copia a los 10 min
ALERT_EVERY = 86400       # con fallos seguidos, como mucho un aviso al día
OP_TIMEOUT = 60           # operaciones pequeñas (listar, borrar…), en segundos
UPLOAD_MIN_BPS = 256 * 1024  # para el tiempo máximo de una subida: como poco 256 KB/s (y nunca menos de 10 min)
HISTORY = 20
NAME_RE = re.compile(r"^atomicmarket-backup-([A-Za-z0-9-]{1,24})-(\d{8}-\d{6})\.tar\.bz2(\.enc)?\Z")
SMB_BAD = set('\\/:*?"<>|;')   # nombres de recurso: lo que SMB no admite (y «;», que smbclient usa de separador)
DIR_BAD = set('\\:*?"<>|;')
REQUEST = "nas"              # petición al actualizador (deploy/update.py nas): instala smbclient y python3-paramiko
UPDATE_STATE = Path("/var/lib/atomic-market-updater")
DOCKERENV = Path("/.dockerenv")


def host_tag(name=None):
    """El equipo en el nombre de las copias (igual que el backup que se descarga: panel.backup_filename)."""
    return re.sub(r"[^A-Za-z0-9-]", "", socket.gethostname() if name is None else name)[:24] or "asb"


def own_re(tag):
    return re.compile(rf"^atomicmarket-backup-{re.escape(tag)}-(\d{{8}}-\d{{6}})\.tar\.bz2\.enc\Z")


def part_re(tag):
    return re.compile(rf"^\.atomicmarket-backup-{re.escape(tag)}-\d{{8}}-\d{{6}}\.tar\.bz2\.enc\.part\Z")


class NasError(Exception):
    """Error con su código (panelcfg.nas.err.<código>) para enseñarlo en cualquier idioma."""

    def __init__(self, code, detail="", **params):
        self.code, self.detail, self.params = code, str(detail or "")[:300], params
        super().__init__(self.text())

    def text(self, lang=None):
        params = dict(self.params, detalle=self.detail)
        msg = i18n.catalog().t("panelcfg.nas.err." + self.code, params, lang=lang, default="") if lang else \
            i18n.tr("panelcfg.nas.err." + self.code, **params)
        if not msg:
            msg = self.detail or self.code
        elif self.detail and "{detalle}" not in _raw("panelcfg.nas.err." + self.code):
            msg += f" ({self.detail})"
        return msg


def _raw(key):
    try:
        return i18n.catalog().t(key, {}, lang=i18n.BASE, default="") or ""
    except Exception:  # noqa: BLE001
        return ""


# ------------------------------------------------------------------ ajustes ---
def _bad_chars(s, bad=()):
    return any(ord(c) < 32 or ord(c) == 127 or c in bad for c in s)


def clean_dir(d, protocol):
    """Directorio dentro del recurso (SMB) o ruta (SFTP: absoluta o desde la carpeta del usuario), con «/»."""
    d = str(d or "").strip().replace("\\", "/") if protocol == "smb" else str(d or "").strip()
    absolute = protocol == "sftp" and d.startswith("/")
    parts = [p for p in d.split("/") if p not in ("", ".")]
    if len(d) > 255 or any(p == ".." for p in parts) or any(_bad_chars(p, DIR_BAD if protocol == "smb" else ()) for p in parts):
        raise NasError("dir_invalido")
    return ("/" if absolute else "") + "/".join(parts)


def validate(new, old=None):
    """Ajustes (sin contraseñas) comprobados. ValueError → NasError con su código."""
    s = dict(DEFAULTS, **(old or {}))
    new = new if isinstance(new, dict) else {}
    for k in ("protocol", "host", "user", "share", "dir", "mode", "at"):
        if k in new:
            s[k] = str(new[k] if new[k] is not None else "").strip()
    if s["protocol"] not in PROTOCOLS:
        raise NasError("protocolo")
    h = s["host"]
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        ipaddress.ip_address(h)
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*", h or "-") \
                or len(h) > 253:
            raise NasError("host") from None
    s["host"] = h
    if "port" in new:
        p = new["port"]
        if p in (None, "", 0, "0"):
            s["port"] = None
        else:
            try:
                p = int(str(p).strip())
            except ValueError:
                raise NasError("puerto") from None
            if not 1 <= p <= 65535:
                raise NasError("puerto")
            s["port"] = None if p == DEFAULT_PORT[s["protocol"]] else p
    if not s["user"] or len(s["user"]) > 128 or _bad_chars(s["user"], ('"', "%")):
        raise NasError("usuario")
    if s["protocol"] == "smb":
        if not s["share"] or len(s["share"]) > 80 or _bad_chars(s["share"], SMB_BAD):
            raise NasError("recurso")
    else:
        s["share"] = ""
    s["dir"] = clean_dir(s["dir"], s["protocol"])
    if "auto" in new:
        s["auto"] = bool(new["auto"])
    if s["mode"] not in MODES:
        raise NasError("modo")
    for k, lo, hi, code in (("every_hours", 1, HOURS_MAX, "horas"), ("keep", 1, KEEP_MAX, "guardar")):
        if k in new:
            try:
                v = int(str(new[k]).strip())
            except ValueError:
                raise NasError(code) from None
            if not lo <= v <= hi:
                raise NasError(code)
            s[k] = v
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s["at"])
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise NasError("hora")
    s["at"] = f"{int(m.group(1)):02d}:{m.group(2)}"
    if "hostkey" in new:
        hk = new["hostkey"]
        if hk is not None and not (isinstance(hk, str) and re.fullmatch(r"[a-z0-9@.-]{3,64} [A-Za-z0-9+/=]{16,4096}", hk)):
            raise NasError("huella_invalida")
        s["hostkey"] = hk
    if old and any(old.get(k) != s[k] for k in ("protocol", "host", "port")) and "hostkey" not in new:
        s["hostkey"] = None   # otro servidor: su huella se vuelve a aprender
    return {k: s[k] for k in DEFAULTS}


def check_password(pw, code="pw_copias"):
    if not isinstance(pw, str) or len(pw) < PW_MIN or len(pw) > PW_MAX or _bad_chars(pw):
        raise NasError(code, minimo=PW_MIN)
    return pw


def check_nas_password(pw):
    if not isinstance(pw, str) or not pw or len(pw) > PW_MAX or any(c in pw for c in "\n\r\0"):
        raise NasError("pw_nas")
    return pw


def port_of(s):
    return s.get("port") or DEFAULT_PORT[s["protocol"]]


def target(s):
    """Para enseñar: smb://192.168.1.10/backups/atomic o sftp://nas:22/srv/…"""
    if s["protocol"] == "smb":
        port = f":{s['port']}" if s.get("port") else ""
        return f"smb://{s['host']}{port}/{s['share']}" + (f"/{s['dir']}" if s["dir"] else "")
    d = s["dir"] if s["dir"].startswith("/") else ("~/" + s["dir"] if s["dir"] else "~")
    return f"sftp://{s['user']}@{s['host']}:{port_of(s)}{'' if d.startswith('/') else '/'}{d}"


# ------------------------------------------------------------- programación ---
def next_run(s, st, now=None):
    """Cuándo toca la próxima copia automática (epoch) o None. st: estado (last_attempt, enabled_at, fail_streak)."""
    if not s.get("auto") or not s.get("host"):
        return None
    now = time.time() if now is None else now
    last = st.get("last_attempt")
    base = last or st.get("enabled_at") or now
    if s["mode"] == "interval":
        due = base + s["every_hours"] * 3600 if last else base + FIRST_DELAY
    else:
        hh, mm = (int(x) for x in s["at"].split(":"))
        t = time.localtime(base)
        due = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hh, mm, 0, 0, 0, -1))
        while due <= base:
            t = time.localtime(due + 86400 - 3600 * 3)   # día siguiente (con margen por el cambio de hora)
            due = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hh, mm, 0, 0, 0, -1))
            if due <= base:
                t = time.localtime(due + 86400)
                due = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hh, mm, 0, 0, 0, -1))
    streak = st.get("fail_streak") or 0
    if last and 0 < streak <= RETRIES:
        due = min(due, last + RETRY_SECS)
    return int(due)


def retention(names, tag, keep):
    """De una lista de nombres del NAS, las copias de ESTE panel que sobran (las más antiguas) y sus .part."""
    own = sorted((n for n in names if own_re(tag).match(n)), key=lambda n: own_re(tag).match(n).group(1), reverse=True)
    return own[keep:] + [n for n in names if part_re(tag).match(n)]


# ------------------------------------------------------------------ clientes ---
def smbclient_path():
    return shutil.which("smbclient") or next((p for p in ("/usr/bin/smbclient", "/opt/homebrew/bin/smbclient",
                                                          "/usr/local/bin/smbclient") if os.access(p, os.X_OK)), None)


def paramiko_ok():
    try:
        import paramiko  # noqa: F401
        return True
    except ImportError:
        return False


_SMB_ERR = (  # NT_STATUS → código de error
    (("LOGON_FAILURE", "WRONG_PASSWORD", "ACCOUNT_DISABLED", "ACCOUNT_LOCKED_OUT", "PASSWORD_EXPIRED",
      "ACCOUNT_RESTRICTION", "NO_SUCH_USER", "LOGON_TYPE_NOT_GRANTED"), "auth"),
    (("BAD_NETWORK_NAME",), "recurso_no"),
    (("ACCESS_DENIED", "MEDIA_WRITE_PROTECTED", "NETWORK_ACCESS_DENIED"), "permiso"),
    (("DISK_FULL", "QUOTA_EXCEEDED"), "lleno"),
    (("OBJECT_PATH_NOT_FOUND", "OBJECT_NAME_NOT_FOUND", "NOT_A_DIRECTORY", "OBJECT_NAME_INVALID", "OBJECT_PATH_SYNTAX_BAD",
      "NO_SUCH_FILE"), "no_encontrado"),
    (("CONNECTION_REFUSED",), "rechazada"),
    (("IO_TIMEOUT", "HOST_UNREACHABLE", "NETWORK_UNREACHABLE", "CONNECTION_RESET", "CONNECTION_DISCONNECTED",
      "PORT_UNREACHABLE", "NO_MEMORY"), "no_responde"),
    (("UNSUCCESSFUL", "NOT_FOUND", "INVALID_ADDRESS", "BAD_NETWORK_PATH", "INVALID_PARAMETER_MIX"), "no_host"),
)


def _smb_error(out):
    """El primer NT_STATUS_* de la salida de smbclient → NasError (o None si no hay)."""
    m = re.search(r"NT_STATUS_([A-Z_]+)", out)
    if not m:
        return None
    st = m.group(1)
    for names, code in _SMB_ERR:
        if st in names:
            return NasError(code, "NT_STATUS_" + st)
    return NasError("otro", "NT_STATUS_" + st)


class SmbRemote:
    """Un recurso compartido SMB con smbclient (una orden por conexión: cada paso dice si ha ido bien)."""
    LS = re.compile(r"^  (.+?)\s+([A-Za-z]*)\s+(\d+)\s+\w{3} \w{3} [ \d]\d \d\d:\d\d:\d\d \d{4}$")
    FREE = re.compile(r"(\d+) blocks of size (\d+)\. (\d+) blocks available")

    def __init__(self, s, password, exe=None):
        self.s, self.password = s, password
        self.exe = exe or smbclient_path()
        if not self.exe:
            raise NasError("falta_smbclient")
        self.home = Path(tempfile.mkdtemp(prefix="nas-smb-"))   # smbclient escribe su caché en $HOME/.smb

    def close(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _run(self, cmd, directory=None, timeout=OP_TIMEOUT):
        args = [self.exe, f"//{self.s['host']}/{self.s['share']}", "-U", self.s["user"], "-p", str(port_of(self.s)),
                "-t", str(max(20, min(timeout, 600))), "-m", "SMB3", "--option=client min protocol=SMB2"]
        if directory:
            args += ["-D", directory]
        args += ["-c", cmd]
        r, w = os.pipe()
        try:
            os.write(w, self.password.encode() + b"\n")
        finally:
            os.close(w)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home), "PASSWD_FD": str(r),
               "LC_ALL": "C"}
        try:
            p = subprocess.run(args, pass_fds=(r,), env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               timeout=timeout, errors="replace")
        except subprocess.TimeoutExpired:
            raise NasError("tiempo") from None
        finally:
            os.close(r)
        out = (p.stdout or "") + "\n" + "\n".join(ln for ln in (p.stderr or "").splitlines()
                                                   if "reading password from file descriptor" not in ln)
        err = _smb_error(out)
        if err:
            raise err
        if p.returncode:
            raise NasError("otro", out.strip()[-200:] or f"smbclient {p.returncode}")
        return p.stdout

    def _dirarg(self):
        return self.s["dir"].replace("/", "\\") or None

    def ensure_dir(self):
        """Crea el directorio (y los de por medio) si no está. True si lo ha creado."""
        try:
            self._run("ls", self._dirarg())
            return False
        except NasError as e:
            if e.code != "no_encontrado":
                raise
        cur = ""
        for part in self.s["dir"].split("/"):
            cur = f"{cur}\\{part}" if cur else part
            try:
                self._run(f'mkdir "{cur}"')
            except NasError as e:
                if e.code == "no_encontrado":
                    raise NasError("dir_no", self.s["dir"]) from None
                raise
        try:
            self._run("ls", self._dirarg())
        except NasError as e:
            if e.code == "no_encontrado":
                raise NasError("dir_no", self.s["dir"]) from None
            raise
        return True

    def list(self):
        out = self._run("ls", self._dirarg())
        files, free = [], None
        for ln in out.splitlines():
            m = self.LS.match(ln)
            if m and "D" not in m.group(2) and m.group(1) not in (".", ".."):
                files.append({"name": m.group(1), "size": int(m.group(3))})
            f = self.FREE.search(ln)
            if f:
                free = int(f.group(3)) * int(f.group(2))
        return files, free

    @staticmethod
    def _local(path):
        path = Path(path)
        if any(c in str(path.parent) for c in '";'):
            raise NasError("otro", "carpeta temporal con caracteres no admitidos")
        return path

    def put(self, local, name, timeout):
        local = self._local(local)
        self._run(f'lcd "{local.parent}"; put "{local.name}" "{name}"', self._dirarg(), timeout=timeout)

    def get(self, name, local, timeout):
        local = self._local(local)
        self._run(f'lcd "{local.parent}"; get "{name}" "{local.name}"', self._dirarg(), timeout=timeout)

    def rename(self, old, new):
        self._run(f'rename "{old}" "{new}"', self._dirarg())

    def delete(self, name):
        self._run(f'del "{name}"', self._dirarg())

    def hostkey(self):
        return None


def _fingerprint(key_line):
    import base64
    import hashlib
    try:
        raw = base64.b64decode(key_line.split(" ", 1)[1])
    except (ValueError, IndexError):
        return "?"
    return "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")


class SftpRemote:
    """SFTP con paramiko. known: clave del servidor guardada («tipo base64») o None (se aprende y se devuelve)."""

    def __init__(self, s, password, known=None):
        try:
            import paramiko
        except ImportError:
            raise NasError("falta_paramiko") from None
        self.s, self.pm = s, paramiko
        try:
            sock = socket.create_connection((s["host"], port_of(s)), timeout=20)
        except socket.gaierror:
            raise NasError("no_host", s["host"]) from None
        except ConnectionRefusedError:
            raise NasError("rechazada") from None
        except (socket.timeout, TimeoutError):
            raise NasError("no_responde") from None
        except OSError as e:
            raise NasError("no_responde", e.strerror or e) from None
        self.t = paramiko.Transport(sock)
        self.t.banner_timeout = self.t.auth_timeout = 30
        try:
            self.t.start_client(timeout=30)
            k = self.t.get_remote_server_key()
            self.key = f"{k.get_name()} {k.get_base64()}"
            if known and known != self.key:
                raise NasError("huella_cambiada", huella=_fingerprint(self.key))
            try:
                self.t.auth_password(s["user"], password)
            except paramiko.AuthenticationException:
                raise NasError("auth") from None
            self.sftp = paramiko.SFTPClient.from_transport(self.t)
            self.sftp.get_channel().settimeout(OP_TIMEOUT)
        except NasError:
            self.close()
            raise
        except (paramiko.SSHException, EOFError, OSError) as e:
            self.close()
            raise NasError("ssh", str(e) or e.__class__.__name__) from None
        self.base = None

    def close(self):
        try:
            self.t.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def hostkey(self):
        return self.key

    def _err(self, e, missing="no_encontrado"):
        import errno as E
        n = getattr(e, "errno", None)
        if isinstance(e, PermissionError) or n == E.EACCES:
            return NasError("permiso")
        if isinstance(e, FileNotFoundError) or n == E.ENOENT:
            return NasError(missing, self.s["dir"])
        if n == E.ENOSPC:
            return NasError("lleno")
        if isinstance(e, (socket.timeout, TimeoutError)):
            return NasError("tiempo")
        return NasError("otro", str(e) or e.__class__.__name__)

    def _path(self, name=""):
        return f"{self.base}/{name}" if name else self.base

    def ensure_dir(self):
        d = self.s["dir"] or "."
        created = False
        try:
            st = self.sftp.stat(d)
        except FileNotFoundError:
            st = None
        except IOError as e:
            raise self._err(e, "dir_no") from None
        if st is not None:
            if not stat.S_ISDIR(st.st_mode or 0):
                raise NasError("dir_no", d)
            self.base = self.sftp.normalize(d)
            return False
        cur = "/" if d.startswith("/") else ""
        for part in [p for p in d.split("/") if p]:
            cur = f"{cur}{part}" if cur in ("", "/") else f"{cur}/{part}"
            try:
                self.sftp.stat(cur)
            except IOError:
                try:
                    self.sftp.mkdir(cur, 0o700)
                    created = True
                except IOError as e:
                    raise self._err(e, "dir_no") from None
        self.base = self.sftp.normalize(d)
        return created

    def list(self):
        try:
            files = [{"name": a.filename, "size": a.st_size or 0} for a in self.sftp.listdir_attr(self._path())
                     if not (a.st_mode or 0) & 0o040000]
        except IOError as e:
            raise self._err(e) from None
        free = None
        try:   # statvfs@openssh.com: espacio libre, si el servidor lo da (OpenSSH sí)
            msg = self.sftp._request(self.pm.sftp.CMD_EXTENDED, "statvfs@openssh.com", self._path())[1]
            bsize, frsize, _blocks, _bfree, bavail = (msg.get_int64() for _ in range(5))
            free = bavail * (frsize or bsize)
        except Exception:  # noqa: BLE001
            pass
        return files, free

    def put(self, local, name, timeout, progress=None):
        self.sftp.get_channel().settimeout(max(OP_TIMEOUT, 120))
        try:
            self.sftp.put(str(local), self._path(name), callback=progress, confirm=True)
        except IOError as e:
            raise self._err(e, "dir_no") from None
        except self.pm.SSHException as e:
            raise NasError("ssh", str(e)) from None

    def get(self, name, local, timeout, progress=None):
        try:
            self.sftp.get(self._path(name), str(local), callback=progress)
        except IOError as e:
            raise self._err(e) from None

    def rename(self, old, new):
        try:
            try:
                self.sftp.posix_rename(self._path(old), self._path(new))
            except IOError as e:
                if getattr(e, "errno", None) not in (None, 8):   # sin la extensión: rename normal
                    raise
                self.sftp.rename(self._path(old), self._path(new))
        except IOError as e:
            raise self._err(e) from None

    def delete(self, name):
        try:
            self.sftp.remove(self._path(name))
        except IOError as e:
            raise self._err(e) from None


def connect(s, password, known=None):
    return SmbRemote(s, password) if s["protocol"] == "smb" else SftpRemote(s, password, known)


# --------------------------------------------------------------- componentes ---
def package():
    return os.environ.get("ASB_SERVICE_MANAGER") == "supervisor"


def clients():
    """Qué cliente hay para cada protocolo y, si falta, cómo se pone."""
    smb, sftp = bool(smbclient_path()), paramiko_ok()
    out = {"smb": smb, "sftp": sftp, "package": package(), "docker": DOCKERENV.exists(), "job": None}
    if package() and not DOCKERENV.exists():
        try:
            j = json.loads((UPDATE_STATE / "nas.json").read_text())
            out["job"] = {k: j[k] for k in ("phase", "message", "t") if k in j} if isinstance(j, dict) else None
        except (OSError, ValueError):
            pass
    out["can_request"] = (not (smb and sftp)) and package() and not DOCKERENV.exists() \
        and os.access(UPDATE_STATE / "request", os.W_OK)
    return out


def request_install():
    """Pide al actualizador (root) que instale smbclient y python3-paramiko (apt, sin recomendados)."""
    c = clients()
    if not c["can_request"]:
        return False
    if (c.get("job") or {}).get("phase") in ("queued", "running") and time.time() - (c["job"].get("t") or 0) < 900:
        return True
    req = UPDATE_STATE / "request"
    try:
        if time.time() - req.stat().st_mtime < 60 and req.read_text()[:64].strip() not in ("", REQUEST):
            return False   # otra petición sin atender (tor, simplex…): no se pisa
        req.write_text(REQUEST + "\n")
    except OSError:
        return False
    return True


# -------------------------------------------------------------------- la copia ---
def _write_json(path, obj):
    tmp = path.with_name(path.name + f".{secrets.token_hex(3)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _read_json(path):
    try:
        v = json.loads(path.read_text())
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _localized(r):
    """Un resultado guardado con el error en el idioma de ahora (se guardó con su código y sus valores)."""
    if not isinstance(r, dict) or not r.get("code"):
        return r
    try:
        return dict(r, error=NasError(r["code"], r.get("detail") or "", **(r.get("params") or {})).text())
    except Exception:  # noqa: BLE001
        return r


class Nas:
    """Ajustes, copia manual y automática, lista del NAS y descarga para restaurar.

    create(path, password): escribe el backup cifrado en path (panel.py: backup.create con sus metadatos).
    lock: el cerrojo de los backups del panel (no a la vez que una descarga o una restauración).
    notify(error_nas): avisa de un fallo de la copia automática (campana y SimpleX)."""

    def __init__(self, folder, create, lock, notify=None, log=None, tag=None, clock=time.time):
        self.dir = Path(folder)
        self.create_backup, self.lock, self.notify, self.log = create, lock, notify, log
        self.tag = tag or host_tag()
        self.clock = clock
        self.mu = threading.Lock()
        self.progress = None
        self.rs_progress = None   # bajada de una copia del NAS para restaurarla (fetch): fase, bytes y total
        self._thread = None

    # --- archivos
    def settings(self):
        raw = _read_json(self.dir / SETTINGS_FILE)
        try:
            return validate(raw, None) if raw.get("host") else dict(DEFAULTS)
        except NasError:
            return dict(DEFAULTS, **{k: raw[k] for k in DEFAULTS if k in raw})

    def configured(self, s=None):
        s = s or self.settings()
        sec = self.secrets()
        return bool(s.get("host") and s.get("user") and (s["protocol"] != "smb" or s.get("share"))
                    and sec.get("password") and sec.get("backup_password"))

    def secrets(self):
        return _read_json(self.dir / SECRET_FILE)

    def state(self):
        return _read_json(self.dir / STATE_FILE)

    def _set_state(self, **kw):
        with self.mu:
            st = self.state()
            st.update(kw)
            _write_json(self.dir / STATE_FILE, st)
            return st

    def view(self):
        """Para la página: sin contraseñas (solo si están guardadas)."""
        s, sec, st = self.settings(), self.secrets(), self.state()
        return {"settings": s, "has_password": bool(sec.get("password")), "has_backup_password": bool(sec.get("backup_password")),
                "configured": self.configured(s), "target": target(s) if s.get("host") else None,
                "fingerprint": _fingerprint(s["hostkey"]) if s.get("hostkey") else None,
                "last": _localized(st.get("last")), "history": [_localized(x) for x in (st.get("history") or [])[:HISTORY]],
                "remote": st.get("remote"),
                "next_run": next_run(s, st, self.clock()) if self.configured(s) else None,
                "progress": dict(self.progress) if self.progress else None, "tag": self.tag,
                "pattern": f"atomicmarket-backup-{self.tag}-AAAAMMDD-HHMMSS.tar.bz2.enc", "clients": clients(),
                "pw_min": PW_MIN, "restore": self.restore_view()}

    def restore_view(self):
        """Progreso de la bajada para restaurar (la página lo enseña mientras espera): connect, download o check."""
        p = self.rs_progress
        if not p:
            return None
        out = {k: p.get(k) for k in ("name", "phase", "done", "total", "started")}
        if p.get("phase") == "download" and p.get("dest"):
            try:  # smbclient no da progreso: lo que ya hay en el archivo local
                out["done"] = max(out.get("done") or 0, Path(p["dest"]).stat().st_size)
            except OSError:
                pass
        return out

    def save(self, data):
        """Guarda ajustes y contraseñas (las vacías no cambian). Devuelve lo que ha cambiado (sin valores secretos)."""
        old = self.settings()
        s = validate(data, old if old.get("host") else None)
        sec = self.secrets()
        changed = [k for k in DEFAULTS if old.get(k) != s.get(k) and k != "hostkey"]
        if data.get("password"):
            sec["password"] = check_nas_password(data["password"])
            changed.append("password")
        if data.get("backup_password"):
            pw = check_password(data["backup_password"])
            if data.get("backup_password2") is not None and data["backup_password2"] != pw:
                raise NasError("pw_no_coinciden")
            sec["backup_password"] = pw
            changed.append("backup_password")
        if not sec.get("password"):
            raise NasError("pw_nas")
        if not sec.get("backup_password"):
            raise NasError("pw_copias", minimo=PW_MIN)
        _write_json(self.dir / SECRET_FILE, sec)
        _write_json(self.dir / SETTINGS_FILE, s)
        st = self.state()
        if s["auto"] and (not old.get("auto") or any(old.get(k) != s[k] for k in ("mode", "every_hours", "at"))):
            self._set_state(enabled_at=int(self.clock()), last_attempt=None if not st.get("last_attempt") else st["last_attempt"])
        return changed

    def forget(self):
        """Quita la configuración del NAS (las copias que hay en el NAS no se tocan)."""
        for f in (SETTINGS_FILE, SECRET_FILE):
            (self.dir / f).unlink(missing_ok=True)
        self._set_state(remote=None)

    def _merged(self, data):
        """Ajustes del formulario (para «Probar conexión» antes de guardar) con las contraseñas guardadas."""
        old = self.settings()
        s = validate(data, old if old.get("host") else None) if data else old
        same = all(old.get(k) == s.get(k) for k in ("protocol", "host", "port"))
        pw = (data or {}).get("password") or self.secrets().get("password")
        if not pw:
            raise NasError("pw_nas")
        return s, check_nas_password(pw), (old.get("hostkey") if same else None), same

    def _learn_key(self, remote, same):
        k = remote.hostkey()
        if k and same:
            s = self.settings()
            if not s.get("hostkey"):
                s["hostkey"] = k
                _write_json(self.dir / SETTINGS_FILE, s)
        return k

    # --- probar
    def test(self, data=None):
        s, pw, known, same = self._merged(data)
        probe = f".atomicmarket-prueba-{secrets.token_hex(4)}"
        with tempfile.TemporaryDirectory(prefix="nas-") as tmp:
            local = Path(tmp) / "prueba.txt"
            local.write_text("atomic market: prueba de escritura, se borra sola\n")
            with connect(s, pw, known) as r:
                key = self._learn_key(r, same)
                created = r.ensure_dir()
                try:
                    r.put(local, probe, OP_TIMEOUT)
                except NasError as e:
                    raise NasError("permiso", e.detail) if e.code in ("permiso", "no_encontrado") else e from None
                files, free = r.list()
                if probe not in {f["name"] for f in files}:
                    raise NasError("no_se_ve")
                r.delete(probe)
                files = [f for f in files if f["name"] != probe]
        backups = sum(1 for f in files if NAME_RE.match(f["name"]))
        if same:
            self._set_state(remote=self._remote_view(files, free))
        return {"ok": True, "created": created, "free": free, "files": len(files), "backups": backups, "target": target(s),
                "hostkey": key, "fingerprint": _fingerprint(key) if key else None, "new_key": bool(key and not known)}

    def _remote_view(self, files, free):
        rows = []
        for f in files:
            m = NAME_RE.match(f["name"])
            if not m:
                continue
            t = time.mktime(time.strptime(m.group(2), "%Y%m%d-%H%M%S"))
            rows.append({"name": f["name"], "size": f["size"], "t": int(t), "own": m.group(1) == self.tag,
                         "encrypted": bool(m.group(3))})
        rows.sort(key=lambda x: x["t"], reverse=True)
        return {"t": int(self.clock()), "files": rows, "free": free}

    def refresh_list(self):
        s, pw, known, same = self._merged(None)
        with connect(s, pw, known) as r:
            self._learn_key(r, same)
            r.ensure_dir()
            files, free = r.list()
        return self._set_state(remote=self._remote_view(files, free))["remote"]

    # --- copia
    def busy(self):
        return bool(self.progress)

    def start(self, auto=False):
        """«Copia ahora» (o la automática): en otro hilo. Devuelve el progreso."""
        if not self.configured():
            raise NasError("sin_configurar")
        with self.mu:
            if self.progress:
                raise NasError("en_marcha")
            self.progress = {"phase": "create", "done": 0, "total": None, "started": int(self.clock()), "auto": auto}
        self._thread = threading.Thread(target=self._run_safe, args=(auto,), daemon=True, name="nas-backup")
        self._thread.start()
        return dict(self.progress)

    def _run_safe(self, auto):
        try:
            self.run(auto)
        except Exception as e:  # noqa: BLE001  (ya queda en el estado)
            print("nas: copia fallida:", getattr(e, "code", e.__class__.__name__), flush=True)
        finally:
            self.progress = None

    def run(self, auto=False):
        """La copia entera (en el hilo que llama). Deja el resultado en el estado y avisa si falla la automática."""
        t0 = self.clock()
        if not self.progress:
            self.progress = {"phase": "create", "done": 0, "total": None, "started": int(t0), "auto": auto}
        st = self.state()
        result = {"t": int(t0), "auto": auto, "ok": False}
        if not self.lock.acquire(timeout=5 if auto else 1):
            # Otra copia, una descarga o una restauración: la automática lo vuelve a mirar en 30 s, sin contarlo como
            # fallo; «Copia ahora» lo deja como resultado para que se vea en la página.
            err = NasError("ocupado")
            if not auto:
                result.update(error=err.text(), code=err.code, detail="", params={}, duration=0)
                self._set_state(last=result, history=([result] + (st.get("history") or []))[:HISTORY])
            raise err
        try:
            result.update(self._copy())
            result["ok"] = True
            streak, alerted = 0, None
        except Exception as e:  # noqa: BLE001
            err = e if isinstance(e, NasError) else NasError("otro", str(e) or e.__class__.__name__)
            result.update(error=err.text(), code=err.code, detail=err.detail, params=err.params)
            streak = (st.get("fail_streak") or 0) + 1 if auto else (st.get("fail_streak") or 0)
            alerted = st.get("alerted_at")
            if auto and self.notify and (streak == 1 or self.clock() - (alerted or 0) >= ALERT_EVERY):
                try:
                    self.notify(err)
                    alerted = int(self.clock())
                except Exception as x:  # noqa: BLE001
                    print("nas: no se pudo avisar:", repr(x), flush=True)
            raise err from None
        finally:
            result["duration"] = round(self.clock() - t0, 1)
            hist = [result] + (st.get("history") or [])
            upd = {"last": result, "history": hist[:HISTORY]}
            if auto:
                upd.update(last_attempt=int(t0), fail_streak=streak, alerted_at=alerted)
            elif result["ok"]:
                upd.update(fail_streak=0)
            if result["ok"]:
                upd["last_ok"] = result
            try:
                self._set_state(**upd)
            finally:
                self.lock.release()
            if self.log:
                try:
                    self.log({"nas_copia": result.get("name") or "-", "ok": result["ok"], "auto": auto,
                              "error": result.get("code")})
                except Exception:  # noqa: BLE001
                    pass

    def _copy(self):
        s, sec = self.settings(), self.secrets()
        work = self.dir / "backups" / ".tmp-nas"
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        for old in work.iterdir():
            if old.is_file():
                old.unlink(missing_ok=True)
        name = f"atomicmarket-backup-{self.tag}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(self.clock()))}.tar.bz2.enc"
        local = work / name
        try:
            self.progress.update(phase="create")
            man = self.create_backup(local, sec["backup_password"])
            size = local.stat().st_size
            self.progress.update(phase="connect", total=size, done=0)
            known = s.get("hostkey")
            with connect(s, sec["password"], known) as r:
                self._learn_key(r, True)
                r.ensure_dir()
                self.progress.update(phase="upload")
                part = f".{name}.part"
                timeout = max(600, int(size / UPLOAD_MIN_BPS) + 300)

                def prog(done, total=None):
                    self.progress["done"] = done

                if isinstance(r, SftpRemote):
                    r.put(local, part, timeout, prog)
                else:
                    r.put(local, part, timeout)
                self.progress["done"] = size
                r.rename(part, name)
                self.progress.update(phase="clean")
                files, free = r.list()
                if not any(f["name"] == name and f["size"] == size for f in files):
                    raise NasError("no_se_ve")
                deleted, clean_error = [], None
                for old in retention([f["name"] for f in files], self.tag, s["keep"]):
                    try:
                        r.delete(old)
                        deleted.append(old)
                    except NasError as e:
                        clean_error = e.text()
                files = [f for f in files if f["name"] not in deleted]
                self._set_state(remote=self._remote_view(files, free))
        finally:
            local.unlink(missing_ok=True)
        return {"name": name, "size": size, "files": len(man.get("files") or {}), "deleted": len(deleted),
                "clean_error": clean_error}

    # --- restaurar
    def fetch(self, name, dest):
        """Baja una copia del NAS a dest (para restaurarla). Solo nombres de backups del panel."""
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise NasError("nombre")
        s, sec = self.settings(), self.secrets()
        if not self.configured(s):
            raise NasError("sin_configurar")
        total = next((f.get("size") for f in ((self.state().get("remote") or {}).get("files") or [])
                      if isinstance(f, dict) and f.get("name") == name), None)
        self.rs_progress = {"name": name, "phase": "connect", "done": 0, "total": total, "started": int(self.clock()),
                            "dest": str(dest)}
        with connect(s, sec["password"], s.get("hostkey")) as r:
            self._learn_key(r, True)
            r.ensure_dir()
            self.rs_progress["phase"] = "download"
            if isinstance(r, SftpRemote):
                def prog(done, size=None):
                    self.rs_progress.update(done=done, total=size or self.rs_progress.get("total"))
                r.get(name, dest, max(600, 6 * 3600), prog)
            else:
                r.get(name, dest, max(600, 6 * 3600))
        self.rs_progress.update(phase="check", done=Path(dest).stat().st_size if Path(dest).exists() else None)
        return dest

    # --- programación
    def due(self):
        s = self.settings()
        if not self.configured(s) or self.progress:
            return False
        n = next_run(s, self.state(), self.clock())
        return n is not None and n <= self.clock()

    def loop(self, stop=None, every=30, sleep=time.sleep):
        """Hilo de la copia automática: mira cada 30 s si toca."""
        while not (stop and stop.is_set()):
            sleep(every)
            try:
                if self.due():
                    self.progress = {"phase": "create", "done": 0, "total": None, "started": int(self.clock()), "auto": True}
                    self._run_safe(True)
            except Exception as e:  # noqa: BLE001
                print("nas: programación:", repr(e), flush=True)
