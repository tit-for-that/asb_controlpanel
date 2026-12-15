"""Ayudante root de NymVPN para Atomic Market (Red → Nym).

El panel no es root: escribe una petición en /var/lib/atomic-market-nym/request y una unidad .path de systemd
ejecuta este programa como root. Solo hay dos acciones y ningún argumento libre:
- install: descarga nym-vpn-core (versión y SHA-256 fijados aquí), instala nym-vpnd y nym-vpnc en /usr/local/bin,
  crea el grupo nym-vpn con el usuario del panel dentro (así nym-vpnc habla con el daemon sin root) y arranca
  nym-vpnd.service. Repetirla actualiza los binarios si cambian.
- sync: deja el equipo como pide el panel (cada petición trae el estado completo, así que si una pisa a otra no se
  pierde nada): {"lockdown": bool, "lan": bool, "guard": "token"}.
  · lockdown: el bloqueo («kill switch») de nftables: con él, el tráfico de los usuarios que no son root (el ASB y el
    panel) solo sale por el túnel de Nym o a la red local. Quitarlo borra la tabla de verdad.
  · lan: la red local por fuera del túnel aunque esté en otra subred. nym-vpnd solo deja en la tabla main las rutas
    directas (`lookup main suppress_prefixlength 0`): la respuesta a un navegador de otra 192.168.x se iba por el
    túnel. Con esto, todo lo que sale hacia 10/8, 172.16/12, 192.168/16, 169.254/16, fc00::/7 y fe80::/10 lleva la
    marca 0x14d (salvo las rutas concretas del túnel): así la regla `not fwmark 0x14d lookup 333` de nym-vpnd no se
    aplica, su cortafuegos lo deja salir (también el DNS de la red local) y reglas `ip rule` propias lo mandan por la
    tabla main (salvo las rutas concretas del túnel). nym-vpnd añade sus reglas sin prioridad y el kernel les da la
    de la primera menos uno: tras cada reconexión quedan por delante de las nuestras. Con la marca da igual el orden;
    aun así, si están por delante, las nuestras se vuelven a poner justo antes (para el filtro de ruta inversa).
  · guard: vuelta atrás automática. Se programa (systemd-run) un «revert» para dentro de N segundos; si para entonces
    el panel no ha escrito ese token en /var/lib/atomic-market-nym/confirm (lo hace cuando el navegador le sigue
    llegando después del cambio), se desconecta Nym y se quitan el bloqueo, las reglas y «asb fuera de Nym».
  Después deja en firewall.json lo que hay de verdad en nftables y en las reglas de rutas (lo muestra el panel).
- lockdown: como sync pero solo el bloqueo (peticiones de versiones anteriores del panel).

«asb fuera de Nym» (petición aparte en /var/lib/atomic-market-nym/asb-request, otra unidad .path): el proceso del
asb pasa a un cgroup hijo «asb-direct» del suyo y una tabla de nftables marca sus paquetes con 0x14d, la marca de
nym-vpnd para el tráfico que no va por el túnel (TUNNEL_FWMARK). Con esa marca, las reglas de nym-vpnd lo mandan por
la tabla main (`not fwmark 0x14d lookup 0x14d`) y su cortafuegos lo deja salir como túnel dividido (lo pasa a
ct mark 0xf42, lo acepta y le hace masquerade). Así el Tor del asb sale directo y el resto del servidor sigue en Nym.

Uso: nym-helper.py request | asb | watch | install | boot | revert TOKEN
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

STATE = Path(os.environ.get("NYM_HELPER_STATE", "/var/lib/atomic-market-nym"))
VERSION = "2026.17.0"
URL = ("https://github.com/nymtech/nym-vpn-client/releases/download/"
       f"nym-vpn-v{VERSION}/nym-vpn-core-v{VERSION}_linux_x86_64.tar.gz")
SHA256 = "2312c08bde366f34b18892f2b31554c7fff14f4b8fd59c2a436bbb1a003b9238"
BINARIES = ("nym-vpnd", "nym-vpnc")
BIN = Path(os.environ.get("NYM_HELPER_BIN", "/usr/local/bin"))
UNIT = Path(os.environ.get("NYM_HELPER_UNIT", "/etc/systemd/system/nym-vpnd.service"))
TUN = Path(os.environ.get("NYM_HELPER_TUN", "/dev/net/tun"))
GROUP = "nym-vpn"
TABLE = "atomic_market_nym"
ASB_TABLE = "atomic_market_asb"
NYM_FWMARK = 0x14d  # TUNNEL_FWMARK de nym-vpnd 2026.17 (nym-firewall-config)
NYM_SPLIT_MARK = "0x00000f42"  # SPLIT_TUNNEL_MARK: ct mark que nym-vpnd pone al tráfico que sale fuera del túnel
ASB_CG = "asb-direct"
LAN_TABLE = "atomic_market_lan"
NYM_ROUTE_TABLE = 0x14d  # TUNNEL_TABLE_ID de nym-vpnd: la tabla de rutas del túnel
LAN4 = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
LAN6 = ("fc00::/7", "fe80::/10")
RULE_TUNNEL = 32700  # to LAN lookup 333 suppress_prefixlength 0: las rutas concretas del túnel (p. ej. la pasarela)
RULE_MAIN = 32701    # to LAN lookup main: el resto de la red local, también otras subredes por la puerta de enlace
GUARD_UNIT = "atomic-market-nym-revert"
HELPER = os.path.abspath(__file__)
CGROOT = Path(os.environ.get("NYM_HELPER_CGROUP", "/sys/fs/cgroup"))
PROC = Path(os.environ.get("NYM_HELPER_PROC", "/proc"))
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}

UNIT_TEXT = f"""[Unit]
Description=NymVPN daemon (Atomic Market)
StartLimitBurst=6
StartLimitIntervalSec=24
After=network.target atomic-market-nym-lockdown.service

[Service]
ExecStart={BIN}/nym-vpnd -v run-as-service
Restart=on-failure
RestartSec=2
LimitCORE=0

[Install]
WantedBy=multi-user.target
"""

TUN_HELP = ("Falta el dispositivo /dev/net/tun. En un LXC de Proxmox hay que pasárselo al contenedor: "
            "en el host, añade a /etc/pve/lxc/ID.conf las líneas "
            "«lxc.cgroup2.devices.allow: c 10:200 rwm» y "
            "«lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file» "
            "(o, en Proxmox 8.1 o posterior, «dev0: /dev/net/tun») y reinicia el LXC.")

# Bloqueo: lo de root (nym-vpnd, apt, el actualizador) sale siempre; el resto, solo por el túnel (tun*/nym*), a la
# red local o, si lleva la marca de fuera del túnel (el asb con «asb fuera de Nym»), directo. Las respuestas a quien
# se conecta al panel (ct direction reply) salen siempre: el panel nunca deja de contestar.
LOCKDOWN_RULES = f"""table inet {TABLE}
delete table inet {TABLE}
table inet {TABLE} {{
  chain output {{
    type filter hook output priority 10; policy accept;
    oifname "lo" accept
    ct direction reply accept
    meta skuid 0 accept
    oifname "tun*" accept
    oifname "nym*" accept
    meta mark {NYM_FWMARK:#x} accept
    ip daddr {{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 224.0.0.0/4, 255.255.255.255 }} accept
    ip6 daddr {{ fe80::/10, fc00::/7, ff00::/8 }} accept
    counter reject
  }}
}}
"""


def lan_rules_text(skip4=(), skip6=()):
    """Marca 0x14d para todo lo que sale hacia la red local (no solo el DNS). Con la marca, la regla de nym-vpnd
    `not fwmark 0x14d lookup 333` no se aplica, sea cual sea el orden de las reglas: la consulta sigue por las
    nuestras (las rutas concretas del túnel en 333, luego main) y nunca cae en la ruta por defecto del túnel. Su
    cortafuegos lo deja salir como túnel dividido (ct mark 0xf42). Se excluyen lo que va a lo (las direcciones del
    propio equipo) y las rutas concretas de la tabla del túnel (sus direcciones 10.x: siguen en el túnel)."""
    lines = ['    oifname "lo" return']
    if skip4:
        lines.append(f"    ip daddr {{ {', '.join(skip4)} }} return")
    if skip6:
        lines.append(f"    ip6 daddr {{ {', '.join(skip6)} }} return")
    lines.append(f"    ip daddr {{ {', '.join(LAN4)} }} meta mark set {NYM_FWMARK:#x}")
    lines.append(f"    ip6 daddr {{ {', '.join(LAN6)} }} meta mark set {NYM_FWMARK:#x}")
    body = "\n".join(lines)
    return f"""table inet {LAN_TABLE}
delete table inet {LAN_TABLE}
table inet {LAN_TABLE} {{
  chain output {{
    type route hook output priority -160; policy accept;
{body}
  }}
}}
"""


LAN_RULES = lan_rules_text()


def run(cmd, check=True, timeout=120, **kw):
    return subprocess.run(cmd, check=check, timeout=timeout, env=ENV, capture_output=True, text=True, **kw)


def status(req_id, action, phase, message):
    tmp = STATE / "status.tmp"
    tmp.write_text(json.dumps({"id": req_id, "action": action, "phase": phase, "message": message, "t": int(time.time())}))
    tmp.chmod(0o644)
    tmp.replace(STATE / "status.json")


def tun_problem():
    """None si /dev/net/tun existe y root lo puede abrir; si no, qué hacer."""
    if not TUN.exists():
        return TUN_HELP
    try:
        os.close(os.open(TUN, os.O_RDWR))
    except OSError as exc:
        return f"No se puede abrir /dev/net/tun ({exc.strerror}). " + TUN_HELP
    return None


def panel_user():
    user = (STATE / "user").read_text().strip()
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
        raise ValueError("El usuario del panel guardado no es válido.")
    return user


def download(dest):
    req = urllib.request.Request(URL, headers={"User-Agent": "Atomic-Market"})
    digest = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=120) as response, open(dest, "wb") as out:
        while chunk := response.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != SHA256:
        raise ValueError("El paquete de Nym descargado no coincide con su SHA-256: no se instala.")


def extract(archive, into):
    """Solo nym-vpnd y nym-vpnc, como archivos normales y sin rutas raras."""
    prefix = f"nym-vpn-core-v{VERSION}_linux_x86_64/"
    found = {}
    with tarfile.open(archive) as tar:
        for member in tar:
            name = member.name[len(prefix):] if member.name.startswith(prefix) else None
            if name in BINARIES:
                if not member.isfile():
                    raise ValueError("El paquete de Nym contiene entradas inesperadas.")
                src = tar.extractfile(member)
                path = Path(into) / name
                with open(path, "wb") as out:
                    shutil.copyfileobj(src, out)
                path.chmod(0o755)
                found[name] = path
    if set(found) != set(BINARIES):
        raise ValueError("Al paquete de Nym le faltan nym-vpnd o nym-vpnc.")
    return found


def same(a, b):
    try:
        return Path(a).read_bytes() == Path(b).read_bytes()
    except OSError:
        return False


def ensure_group(user):
    if run(["getent", "group", GROUP], check=False).returncode:
        run(["groupadd", "--system", GROUP])
    # nym-vpnd mira la pertenencia en /etc/group en cada conexión: no hace falta reiniciar el panel.
    run(["usermod", "-aG", GROUP, user])


def ensure_nft():
    if shutil.which("nft", path=ENV["PATH"]):
        return
    if shutil.which("apt-get", path=ENV["PATH"]):
        run(["apt-get", "install", "-y", "--no-install-recommends", "nftables"], timeout=600,
            stdin=subprocess.DEVNULL)
    if not shutil.which("nft", path=ENV["PATH"]):
        raise ValueError("Falta nft (paquete nftables), necesario para el bloqueo sin VPN.")


def install():
    if os.uname().machine != "x86_64":
        raise ValueError("Solo hay binarios de Nym preparados para Linux x86_64.")
    problem = tun_problem()
    if problem:
        raise ValueError(problem)
    user = panel_user()
    with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
        archive = Path(tmp) / "nym.tar.gz"
        download(archive)
        files = extract(archive, tmp)
        version = run([str(files["nym-vpnd"]), "--version"]).stdout.strip()
        if VERSION.split(".")[0] not in version:
            raise ValueError(f"nym-vpnd no responde como se esperaba: {version[:80]}")
        ensure_group(user)
        ensure_nft()
        changed = False
        for name, path in files.items():
            target = BIN / name
            if not same(path, target):
                shutil.copyfile(path, BIN / f".{name}.new")
                (BIN / f".{name}.new").chmod(0o755)
                (BIN / f".{name}.new").replace(target)
                changed = True
    if not UNIT.exists() or UNIT.read_text() != UNIT_TEXT:
        UNIT.write_text(UNIT_TEXT)
        changed = True
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "nym-vpnd.service"])
    active = run(["systemctl", "is-active", "--quiet", "nym-vpnd.service"], check=False).returncode == 0
    run(["systemctl", "restart" if changed or not active else "start", "nym-vpnd.service"])
    (STATE / "installed.json").write_text(json.dumps({"version": VERSION, "t": int(time.time())}))
    (STATE / "installed.json").chmod(0o644)
    return f"NymVPN {VERSION} instalado y nym-vpnd en marcha."


def apply_lockdown(on):
    if on:
        ensure_nft()
        run(["nft", "-f", "-"], input=LOCKDOWN_RULES)
    elif shutil.which("nft", path=ENV["PATH"]):
        run(["nft", "delete", "table", "inet", TABLE], check=False)


def lockdown(on):
    apply_lockdown(on)
    set_flag("lockdown", on)
    report()
    return ("Bloqueo sin VPN activado: el atomic_xmr y el panel solo salen a internet por Nym (la red local sigue abierta)."
            if on else "Bloqueo sin VPN desactivado.")


# ------------------------------------------------------------- red local ---
def has_nft():
    return bool(shutil.which("nft", path=ENV["PATH"]))


FAMILIES = (("-4", LAN4), ("-6", LAN6))


def ip_json(*args):
    """Salida JSON de `ip -j …` ([] si falla, p. ej. una tabla vacía o un equipo sin IPv6)."""
    r = run(["ip", "-j", *args], check=False, timeout=10)
    try:
        data = json.loads(r.stdout or "[]") if not r.returncode else []
    except ValueError:
        return []
    return data if isinstance(data, list) else []


SELECTORS = {"not", "fwmark", "iif", "oif", "srclen", "tos", "ipproto", "sport", "dport", "uid_start", "l3mdev",
             "suppress_ifgroup", "goto", "nat"}  # una regla con cualquiera de estos no es nuestra


def ours(rule, nets):
    """¿Es una de nuestras reglas «to <red local> lookup 333 suppress_prefixlength 0» o «to <red local> lookup main»?"""
    if not isinstance(rule, dict) or f"{rule.get('dst')}/{rule.get('dstlen')}" not in nets:
        return False
    if rule.get("src") != "all" or set(rule) & SELECTORS:
        return False
    return ((rule.get("table") == str(NYM_ROUTE_TABLE) and rule.get("suppress_prefixlen") == 0)
            or (rule.get("table") == "main" and "suppress_prefixlen" not in rule))


def nym_rule(rule):
    """Las reglas de nym-vpnd: `not fwmark 0x14d lookup 333` y `lookup main suppress_prefixlength 0` (sin destino)."""
    return (isinstance(rule, dict) and "dst" not in rule and isinstance(rule.get("priority"), int)
            and (rule.get("table") == str(NYM_ROUTE_TABLE)
                 or (rule.get("table") == "main" and rule.get("suppress_prefixlen") == 0)))


def lan_rule_state(fam, nets, rules=None):
    """{prio, complete, order, nym}: nuestras reglas (red, tabla) → prioridades, si están todas, si van antes que las
    de nym-vpnd y la prioridad más baja de las de nym-vpnd (None si no hay). nym-vpnd añade las suyas sin prioridad:
    el kernel les da la de la primera regla menos uno, así que al reconectar quedan por delante de las nuestras."""
    rules = ip_json(fam, "rule", "show") if rules is None else rules
    mine = {}
    for r in rules:
        if ours(r, nets):
            key = (f"{r['dst']}/{r['dstlen']}", "main" if r["table"] == "main" else "tunnel")
            mine.setdefault(key, []).append(r["priority"])
    nym = [r["priority"] for r in rules if nym_rule(r)]
    complete = all((n, k) in mine for n in nets for k in ("tunnel", "main"))
    order = (all(p < min(nym) for ps in mine.values() for p in ps) if nym and mine else True)
    tunnel_ok = all(max(mine.get((n, "tunnel"), [0])) < min(mine.get((n, "main"), [1 << 32])) for n in nets)
    return {"prio": mine, "complete": complete, "order": order and tunnel_ok, "nym": min(nym) if nym else None}


def lan_prefs(st):
    """Prioridades para nuestras reglas: las de siempre o, si nym-vpnd ya tiene las suyas antes, justo por delante."""
    low = st["nym"]
    if low is None or low > RULE_MAIN:
        return RULE_TUNNEL, RULE_MAIN
    if low < 3:
        return RULE_TUNNEL, RULE_MAIN  # sin hueco: la marca 0x14d basta para las rutas
    return low - 2, low - 1


def rule_args(fam, pref, net, kind):
    tail = ["lookup", str(NYM_ROUTE_TABLE), "suppress_prefixlength", "0"] if kind == "tunnel" else ["lookup", "main"]
    return ["ip", fam, "rule", "{op}", "pref", str(pref), "to", net, *tail]


def fix_lan_rules(fam, nets):
    """Pone las reglas que falten (y en orden) antes de quitar las viejas: nunca hay un instante sin ellas."""
    st = lan_rule_state(fam, nets)
    if st["complete"] and st["order"]:
        return True
    pt, pm = lan_prefs(st)
    want = {(n, "tunnel"): pt for n in nets} | {(n, "main"): pm for n in nets}
    for net in nets:
        for kind in ("tunnel", "main"):
            if want[(net, kind)] in st["prio"].get((net, kind), []):
                continue
            cmd = rule_args(fam, want[(net, kind)], net, kind)
            cmd[3] = "add"
            if run(cmd, check=False, timeout=10).returncode:
                if fam == "-6":
                    return False  # sin IPv6 en el equipo
                raise ValueError(f"No se pudo añadir la regla de rutas para {net}.")
    for (net, kind), prios in st["prio"].items():
        for p in prios:
            if p != want[(net, kind)]:
                cmd = rule_args(fam, p, net, kind)
                cmd[3] = "del"
                run(cmd, check=False, timeout=10)
    return True


def remove_lan_rules():
    for fam, nets in FAMILIES:
        for (net, kind), prios in lan_rule_state(fam, nets)["prio"].items():
            for p in prios:
                cmd = rule_args(fam, p, net, kind)
                cmd[3] = "del"
                run(cmd, check=False, timeout=10)


def tunnel_routes():
    """Las rutas concretas de la tabla del túnel que caen en la red local (p. ej. las direcciones 10.1.x de los
    extremos del túnel de nym-vpnd): esas no se marcan, siguen en el túnel."""
    out = []
    for fam, nets in FAMILIES:
        lan = [ipaddress.ip_network(n) for n in nets]
        found = []
        for r in ip_json(fam, "route", "show", "table", str(NYM_ROUTE_TABLE)):
            try:
                net = ipaddress.ip_network(r.get("dst", ""), strict=False)
            except ValueError:
                continue  # «default» y lo raro
            if any(net.version == n.version and net.subnet_of(n) for n in lan):
                found.append(net)
        out.append([str(n) for n in ipaddress.collapse_addresses(found)])
    return out


def apply_lan(on):
    """Reglas de rutas y marca 0x14d para la red local (ver el principio). Las reglas que ya están no se tocan (así no
    hay ni un instante sin ellas); si nym-vpnd ha puesto las suyas por delante, las nuestras se mueven antes."""
    if not on:
        if has_nft():
            run(["nft", "delete", "table", "inet", LAN_TABLE], check=False)
        remove_lan_rules()
        return
    for fam, nets in FAMILIES:
        fix_lan_rules(fam, nets)
    ensure_nft()
    # Atómico (borrar y crear la tabla va en la misma transacción): la marca no falta ni un instante.
    run(["nft", "-f", "-"], input=lan_rules_text(*tunnel_routes()))


def lan_rule_count():
    """Cuántas redes IPv4 van por la tabla main con nuestras reglas (4 si está todo)."""
    return sum(1 for (_, kind) in lan_rule_state("-4", LAN4)["prio"] if kind == "main")


def lan_order():
    """¿Van nuestras reglas antes que las de nym-vpnd (en todas las familias)?"""
    return all(lan_rule_state(fam, nets)["order"] for fam, nets in FAMILIES)


def report():
    """Lo que hay de verdad (nftables y reglas de rutas) en firewall.json, para que el panel lo enseñe."""
    tables, nym_lan = set(), None
    if has_nft():
        r = run(["nft", "list", "tables"], check=False, timeout=20)
        tables = {ln.split()[-1] for ln in r.stdout.splitlines() if ln.startswith("table inet ")}
        if "nym" in tables:
            c = run(["nft", "list", "chain", "inet", "nym", "input"], check=False, timeout=20)
            nym_lan = "192.168.0.0/16 accept" in c.stdout
    data = {"t": int(time.time()), "nft": has_nft(), "lockdown": TABLE in tables, "asb": ASB_TABLE in tables,
            "lan_dns_mark": LAN_TABLE in tables, "nym": "nym" in tables, "nym_lan": nym_lan,
            "nym_split": nym_split() if "nym" in tables else None, "lan_rules": lan_rule_count(),
            "lan_order": lan_order(), "lan_tunnel": sum(tunnel_routes(), [])}
    tmp = STATE / "firewall.tmp"
    tmp.write_text(json.dumps(data))
    tmp.chmod(0o644)
    tmp.replace(STATE / "firewall.json")
    return data


# ------------------------------------------------------- vuelta atrás automática ---
def read_json(name):
    try:
        d = json.loads((STATE / name).read_text()[:4096])
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(name, data):
    tmp = STATE / (name + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.chmod(0o644)
    tmp.replace(STATE / name)


def confirmed(token):
    return bool(token) and read_json("confirm").get("token") == token


def schedule_guard(token, seconds, kind):
    """Programa «revert TOKEN» para dentro de `seconds` (una unidad transitoria de systemd: sobrevive a este proceso)."""
    run(["systemctl", "stop", f"{GUARD_UNIT}.timer", f"{GUARD_UNIT}.service"], check=False, timeout=30)
    run(["systemctl", "reset-failed", f"{GUARD_UNIT}.timer", f"{GUARD_UNIT}.service"], check=False, timeout=30)
    now = int(time.time())
    write_json("guard.json", {"token": token, "t": now, "deadline": now + seconds, "kind": kind})
    run(["systemd-run", f"--unit={GUARD_UNIT}", f"--on-active={seconds}s", "--timer-property=AccuracySec=1s",
         "--property=Type=oneshot", "/usr/bin/python3", "-I", HELPER, "revert", token], timeout=30)


def vpnc_root(*args, timeout=25):
    try:
        return run([str(BIN / "nym-vpnc"), *args], check=False, timeout=timeout).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


def nym_table():
    return has_nft() and not run(["nft", "list", "table", "inet", "nym"], check=False, timeout=20).returncode


def undo(reason, token="", sleep=time.sleep):
    """Todo como sin Nym: desconectado y sin conexión automática, sin bloqueo, sin reglas y sin «asb fuera de Nym».
    Si nym-vpnd no suelta su cortafuegos, se para el servicio y se quitan su tabla y sus reglas de rutas."""
    vpnc_root("auto-connect", "set", "off")
    vpnc_root("disconnect")
    for flagname in ("lockdown", "lan", "asb_direct"):
        set_flag(flagname, False)
    apply_lockdown(False)
    apply_lan(False)
    if has_nft():
        run(["nft", "delete", "table", "inet", ASB_TABLE], check=False)
    for _ in range(15):
        if not nym_table():
            break
        sleep(1)
    else:
        run(["systemctl", "stop", "nym-vpnd.service"], check=False, timeout=60)
        run(["nft", "delete", "table", "inet", "nym"], check=False)
        for fam in ("-4", "-6"):
            run(["ip", fam, "rule", "del", "not", "fwmark", f"{NYM_FWMARK:#x}", "table", str(NYM_ROUTE_TABLE)],
                check=False, timeout=10)
            run(["ip", fam, "rule", "del", "table", "main", "suppress_prefixlength", "0"], check=False, timeout=10)
    write_json("revert.json", {"t": int(time.time()), "token": token, "reason": reason})
    (STATE / "guard.json").unlink(missing_ok=True)
    report()


def revert(token, sleep=time.sleep):
    guard = read_json("guard.json")
    if not token or guard.get("token") != token:
        return "Nada que deshacer."
    if confirmed(token):
        (STATE / "guard.json").unlink(missing_ok=True)
        return "Cambio confirmado por el navegador."
    undo("El navegador no confirmó el cambio a tiempo.", token, sleep)
    return "Cambio deshecho: Nym desconectado y sin bloqueo."


GUARD_MIN, GUARD_MAX = 60, 600


def sync(req):
    lock, lan = req.get("lockdown") is True, req.get("lan") is True
    token = req.get("guard") if isinstance(req.get("guard"), str) and re.fullmatch(r"[0-9a-f]{8,32}", req["guard"]) else ""
    apply_lockdown(lock)
    set_flag("lockdown", lock)
    apply_lan(lan)
    set_flag("lan", lan)
    msg = "Red de Nym al día."
    if token and read_json("guard.json").get("token") != token and not confirmed(token):
        seconds = req.get("guard_seconds")
        seconds = min(max(seconds, GUARD_MIN), GUARD_MAX) if isinstance(seconds, int) else 150
        kind = req.get("guard_kind") if req.get("guard_kind") in ("connect", "config") else "config"
        schedule_guard(token, seconds, kind)
        msg += f" Vuelta atrás automática en {seconds} s si el navegador no confirma."
    report()
    return msg


def flag(name):
    try:
        return (STATE / name).read_text().strip() == "1"
    except OSError:
        return False


def set_flag(name, on):
    (STATE / name).write_text("1\n" if on else "0\n")
    (STATE / name).chmod(0o644)


# ------------------------------------------------------------ asb fuera de Nym ---
# Nombres del proceso del maker: atomic_xmr desde v1.0.24; asb antes (y el oficial de una instalación a mano).
ASB_NAMES = ("atomic_xmr", "asb")
ASB_LAUNCHERS = ("/deploy/atomic_xmr-start", "/deploy/asb-start")
# El Tor del panel del paquete (programa «tor» de Supervisor, desde v1.0.67) sale por el mismo camino que el del
# atomic_xmr: su lanzador antes del exec y el tor con la configuración del paquete.
PANEL_TOR_LAUNCHER = "/deploy/tor-start"
PANEL_TORRC = "/opt/atomic-market/deploy/torrc"


def is_asb(argv):
    """El maker («atomic_xmr … start …», o «asb … start …» de antes del cambio de nombre o de una instalación a mano) o su
    lanzador del paquete del LXC («sh …/deploy/atomic_xmr-start», o el antiguo «sh …/deploy/asb-start»), y el Tor del
    panel del paquete («sh …/deploy/tor-start» y «tor … -f /opt/atomic-market/deploy/torrc»)."""
    if not argv:
        return False
    if os.path.basename(argv[0]) in ASB_NAMES and "start" in argv[1:]:
        return True
    if os.path.basename(argv[0]) == "tor" and PANEL_TORRC in argv[1:]:
        return True
    return (os.path.basename(argv[0]) in ("sh", "dash", "bash") and len(argv) > 1
            and argv[1].endswith(ASB_LAUNCHERS + (PANEL_TOR_LAUNCHER,)))


def find_asb(uid):
    """PIDs del asb (y de asb-start antes de su exec) que corren con el usuario del panel."""
    pids = []
    for d in PROC.iterdir():
        if not d.name.isdigit():
            continue
        try:
            if d.stat().st_uid != uid:
                continue
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if is_asb([a.decode(errors="replace") for a in argv if a]):
            pids.append(int(d.name))
    return sorted(pids)


def cgroup_of(pid):
    for line in (PROC / str(pid) / "cgroup").read_text().splitlines():
        if line.startswith("0::"):
            return line[3:].strip("/")
    raise ValueError("Sin cgroup v2 (hace falta el modo unificado de cgroups).")


def move_asb(pid):
    """Pasa el proceso a un cgroup hijo «asb-direct» del suyo (systemd lo sigue parando con su unidad).
    Devuelve (cgroup, ¿lo ha movido ahora?)."""
    cg = cgroup_of(pid)
    target = cg if os.path.basename(cg) == ASB_CG else f"{cg}/{ASB_CG}".lstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.@:/-]{1,400}", target) or ".." in target.split("/"):
        raise ValueError(f"Ruta de cgroup no admitida: {target[:120]}")
    path = CGROOT / target
    path.mkdir(exist_ok=True)
    if cg != target:
        (path / "cgroup.procs").write_text(str(pid))
    return target, cg != target


def is_maker(pid):
    """¿Es el atomic_xmr ya en marcha (no su lanzador antes del exec)? Sus sockets ya abiertos se quedan en el
    cgroup de antes: el kernel fija el cgroup de un socket al crearlo, así que no llevan la marca."""
    try:
        argv = [a.decode(errors="replace") for a in (PROC / str(pid) / "cmdline").read_bytes().split(b"\0") if a]
    except OSError:
        return False
    return bool(argv) and os.path.basename(argv[0]) in ASB_NAMES


def asb_rules(cgroups):
    """Marca 0x14d para lo que sale de los cgroups del asb. El DNS no se marca: va por el túnel como el resto
    (el cortafuegos de nym-vpnd no deja DNS fuera del túnel). El nivel de `socket cgroupv2` es el de la ruta vista
    desde este cgroup namespace (LXC), pero los kernels sin el arreglo para namespaces cuentan desde la raíz real:
    se ponen varios niveles; como se compara el inode exacto, solo coincide el bueno."""
    lines = []
    for cg in cgroups:
        depth = len(cg.split("/"))
        for level in range(depth, depth + 7):
            lines.append(f'    socket cgroupv2 level {level} "{cg}" meta mark set {NYM_FWMARK:#x}')
    body = "\n".join(lines)
    return f"""table inet {ASB_TABLE}
delete table inet {ASB_TABLE}
table inet {ASB_TABLE} {{
  chain output {{
    type route hook output priority -160; policy accept;
    oifname "lo" return
    meta l4proto {{ tcp, udp }} th dport 53 return
{body}
  }}
}}
"""


def nym_split():
    """¿Deja salir nym-vpnd el tráfico con la marca 0x14d? None si su tabla no está (desconectado)."""
    if not shutil.which("nft", path=ENV["PATH"]):
        return None
    r = run(["nft", "list", "table", "inet", "nym"], check=False, timeout=20)
    if r.returncode:
        return None
    lines = [ln.strip() for ln in r.stdout.splitlines()]
    # La regla que pasa la marca del socket (SO_MARK) a ct mark y la que acepta ese ct mark: solo las pone si su
    # túnel dividido funciona (cgroup creado y nftables con `socket cgroupv2`).
    bridge = any(ln.startswith(f"meta mark 0x{NYM_FWMARK:08x} ct mark set {NYM_SPLIT_MARK}") for ln in lines)
    accept = any(ln.startswith(f"ct mark {NYM_SPLIT_MARK} accept") for ln in lines)
    return bridge and accept


def asb_table():
    """Los cgroups que marca ahora nuestra tabla (None si no está)."""
    if not has_nft():
        return None
    r = run(["nft", "list", "table", "inet", ASB_TABLE], check=False, timeout=20)
    if r.returncode:
        return None
    return sorted(set(re.findall(r'socket cgroupv2 level \d+ "([^"]+)"', r.stdout)))


def asb_report(**data):
    tmp = STATE / "asb-direct.tmp"
    tmp.write_text(json.dumps({"t": int(time.time()), **data}))
    tmp.chmod(0o644)
    tmp.replace(STATE / "asb-direct.json")


def known_cgroups():
    """Los cgroups asb-direct del último informe que siguen existiendo: la tabla se mantiene aunque el atomic_xmr esté
    reiniciándose (así su proceso nuevo, que nace dentro, nunca sale sin la marca)."""
    cgs = read_json("asb-direct.json").get("cgroups")
    ok = re.compile(r"[A-Za-z0-9_.@:/-]{1,400}")
    return {c for c in (cgs if isinstance(cgs, list) else [])
            if isinstance(c, str) and ok.fullmatch(c) and ".." not in c.split("/")
            and os.path.basename(c) == ASB_CG and (CGROOT / c).is_dir()}


def asb_sync():
    if not flag("asb_direct"):
        if shutil.which("nft", path=ENV["PATH"]):
            run(["nft", "delete", "table", "inet", ASB_TABLE], check=False)
        asb_report(on=False)
        return "atomic_xmr fuera de Nym desactivado: el atomic_xmr vuelve a salir por Nym."
    ensure_nft()
    uid = pwd.getpwnam(panel_user()).pw_uid
    cgroups, pids, errors, moved = set(), [], [], []
    for pid in find_asb(uid):
        try:
            maker = is_maker(pid)
            cg, did = move_asb(pid)
            cgroups.add(cg)
            pids.append(pid)
            if did and maker:
                moved.append(pid)
        except (OSError, ValueError) as exc:
            errors.append(f"{pid}: {exc}"[:200])
    running = bool(cgroups)
    cgroups |= known_cgroups()
    split = nym_split()
    if cgroups and split is not False:
        run(["nft", "-f", "-"], input=asb_rules(sorted(cgroups)))
    else:
        # Sin el túnel dividido de nym-vpnd (p. ej. no pudo crear su cgroup), su cortafuegos tiraría lo marcado y el asb
        # se quedaría sin Tor: mejor dentro de Nym.
        run(["nft", "delete", "table", "inet", ASB_TABLE], check=False)
    if flag("lockdown"):
        apply_lockdown(True)  # por si el bloqueo es de una versión sin la regla de la marca 0x14d
    # Procesos del atomic_xmr movidos ya en marcha: sus conexiones de antes siguen sin la marca (el panel lo reinicia).
    prev = read_json("asb-direct.json").get("moved_running")
    stale = sorted({p for p in (prev if isinstance(prev, list) else []) if isinstance(p, int) and p in pids} | set(moved))
    asb_report(on=True, cgroups=sorted(cgroups), pids=pids, errors=errors, nym_split=split,
               applied=bool(cgroups) and split is not False, moved_running=stale, table=asb_table())
    if errors:
        raise ValueError("No se pudo sacar el atomic_xmr de Nym: " + "; ".join(errors))
    if split is False:
        return "nym-vpnd no tiene el túnel dividido en este equipo: el atomic_xmr sigue dentro de Nym."
    return ("atomic_xmr fuera de Nym aplicado." if running
            else "atomic_xmr fuera de Nym: el atomic_xmr no está en marcha; se aplica al arrancar.")


def asb_lock():
    """Una sola pasada a la vez (petición, vigilancia del temporizador, arranque)."""
    import fcntl
    fh = open(STATE / "asb.lock", "a")
    fcntl.flock(fh, fcntl.LOCK_EX)
    return fh


def asb_request():
    """Petición del panel o de atomic_xmr-start: {"on": true|false}. Siempre se repasa (es idempotente). Si llega otra
    mientras tanto (systemd no vuelve a lanzar la unidad si aún está en marcha), se repasa otra vez."""
    with asb_lock():
        msg = ""
        for _ in range(4):
            try:
                seen = (STATE / "asb-request").stat().st_mtime_ns
            except OSError:
                seen = None
            msg = asb_request_once()
            try:
                if (STATE / "asb-request").stat().st_mtime_ns == seen:
                    break
            except OSError:
                break
        return msg


def asb_request_once():
    try:
        with (STATE / "asb-request").open() as f:
            req = json.loads(f.read(4096) or "{}")
    except (OSError, ValueError):
        req = {}
    if isinstance(req, dict) and isinstance(req.get("on"), bool):
        set_flag("asb_direct", req["on"])
    try:
        return asb_sync()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", "") or ""
        asb_report(on=flag("asb_direct"), errors=[(str(exc) + (" " + detail.strip()[-300:] if detail else ""))[:600]])
        raise


def asb_needs_sync(uid=None):
    """Lo que mira el temporizador cada 20 s, sin tocar nada: ¿algún atomic_xmr fuera de asb-direct, la tabla que falta
    (o sobra) según el túnel dividido de nym-vpnd, o un informe viejo?"""
    if not flag("asb_direct"):
        return asb_table() is not None
    rep = read_json("asb-direct.json")
    if not rep.get("on") or time.time() - rep.get("t", 0) > 600:
        return True
    uid = pwd.getpwnam(panel_user()).pw_uid if uid is None else uid
    for pid in find_asb(uid):
        try:
            if os.path.basename(cgroup_of(pid)) != ASB_CG:
                return True
        except (OSError, ValueError):
            return True
    split, table = nym_split(), asb_table()
    if split != rep.get("nym_split"):
        return True
    want = sorted(set(rep.get("cgroups") or [])) if split is not False else None
    return (table or None) != (want or None)


def asb_watch():
    """Temporizador (atomic-market-nym-asb-watch.timer): no depende de que el panel ni la unidad .path funcionen."""
    if not (STATE / "user").exists():
        return "Sin usuario del panel."
    with asb_lock():
        try:
            if not asb_needs_sync():
                return "atomic_xmr fuera de Nym: al día."
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
        try:
            return asb_sync()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            detail = getattr(exc, "stderr", "") or ""
            asb_report(on=flag("asb_direct"), errors=[(str(exc) + (" " + detail.strip()[-300:] if detail else ""))[:600]])
            raise


def boot():
    guard = read_json("guard.json")
    if guard.get("token") and not confirmed(guard["token"]):
        # Se reinició a mitad de un cambio sin confirmar: no se pone nada y se deshace cuando arranque nym-vpnd.
        for flagname in ("lockdown", "lan", "asb_direct"):
            set_flag(flagname, False)
        try:
            schedule_guard(guard["token"], GUARD_MIN, guard.get("kind", "config"))
        except (OSError, subprocess.SubprocessError):
            pass
        return
    if flag("lockdown"):
        apply_lockdown(True)
    if flag("lan"):
        try:
            apply_lan(True)
        except (OSError, subprocess.SubprocessError):
            pass
    if flag("asb_direct"):
        try:
            asb_sync()  # al arrancar el asb aún no corre: asb-start lo pedirá
        except (OSError, ValueError, subprocess.SubprocessError):
            pass


def read_request():
    try:
        with (STATE / "request").open() as f:
            req = json.loads(f.read(4096))
    except (OSError, ValueError):
        return None
    return req if isinstance(req, dict) else None


def handle(req):
    req_id = str(req.get("id", ""))[:40]
    action = req.get("action")
    if action not in ("install", "lockdown", "sync"):
        status(req_id, str(action)[:20], "error", "Acción no válida.")
        return False
    status(req_id, action, "running", {"install": "Instalando NymVPN…", "lockdown": "Aplicando el bloqueo…",
                                       "sync": "Aplicando la red de Nym…"}[action])
    try:
        message = (install() if action == "install" else lockdown(req.get("on") is True) if action == "lockdown"
                   else sync(req))
        status(req_id, action, "done", message)
        return True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", "") or ""
        status(req_id, action, "error", (str(exc) + (" " + detail.strip()[-300:] if detail else ""))[:600])
        try:
            report()
        except (OSError, subprocess.SubprocessError):
            pass
        return False


def request():
    """Atiende la petición y, si mientras tanto llegó otra (systemd no siempre vuelve a lanzar la unidad), también."""
    done, ok = set(), True
    for _ in range(5):
        req = read_request()
        if not req or str(req.get("id", "")) in done:
            break
        done.add(str(req.get("id", "")))
        ok = handle(req) and ok
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("Hace falta root.")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "request":
        request()
    elif cmd == "asb":
        print(asb_request())
    elif cmd == "watch":
        print(asb_watch())
    elif cmd == "install":
        print(install())
    elif cmd == "boot":
        boot()
    elif cmd == "revert":
        print(revert(sys.argv[2] if len(sys.argv) > 2 else ""))
    else:
        sys.exit(__doc__)
