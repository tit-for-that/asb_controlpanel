# Funciones comunes de los instaladores para Linux (systemd) y macOS (launchd).
# Se carga con:  . "$(dirname "$0")/lib-sistema.sh"   (o desde install.sh: . "$REPO/scripts/lib-sistema.sh")
# Compatible con el bash 3.2 de macOS (sin arrays asociativos ni ${x,,}).
#
# En macOS los servicios son LaunchAgents del usuario (~/Library/LaunchAgents/org.asb-panel.<nombre>.plist):
# no necesitan root y corren con la sesión del usuario abierta. Sus logs van a ~/Library/Logs/asb-panel/.

OS="$(uname -s)"   # Linux | Darwin
LAUNCHD_PREFIX="${ASB_LAUNCHD_PREFIX:-org.asb-panel.}"
LOG_DIR_MAC="$HOME/Library/Logs/asb-panel"

es_mac() { [ "$OS" = Darwin ]; }

# Etiqueta launchd de un servicio. El panel es «asb-panel» en systemd y org.asb-panel.panel en launchd.
svc_label() { case "$1" in asb-panel) echo "${LAUNCHD_PREFIX}panel" ;; *) echo "$LAUNCHD_PREFIX$1" ;; esac; }
svc_plist() { echo "$HOME/Library/LaunchAgents/$(svc_label "$1").plist"; }
svc_log()   { echo "$LOG_DIR_MAC/$1.log"; }

svc_exists() {
  if es_mac; then [ -f "$(svc_plist "$1")" ]; else systemctl cat "$1" >/dev/null 2>&1; fi
}

# Usuario con el que corre el servicio (vacío si no se sabe).
svc_user() {
  if es_mac; then id -un; else systemctl show "$1" -p User --value 2>/dev/null; fi
}

svc_is_active() {
  if es_mac; then launchctl print "gui/$(id -u)/$(svc_label "$1")" 2>/dev/null | grep -q "^[[:space:]]*state = running"
  else systemctl is-active --quiet "$1"; fi
}

# Últimas líneas del log del servicio.
svc_logs() {
  if es_mac; then tail -n "${2:-30}" "$(svc_log "$1")" 2>/dev/null || true
  else journalctl -u "$1" -n "${2:-30}" --no-pager; fi
}

# Comando para seguir el log (para los mensajes).
svc_logs_cmd() {
  if es_mac; then echo "tail -f $(svc_log "$1")"; else echo "journalctl -u $1 -f"; fi
}

# Escribe el LaunchAgent (solo macOS). Uso:
#   svc_write_plist NOMBRE CARPETA_DE_TRABAJO SEGUNDOS_ENTRE_REINICIOS "VAR=valor VAR2=valor2" programa arg1 arg2…
# Las variables van separadas por espacios (sus valores no pueden llevar espacios).
svc_write_plist() {
  local name="$1" wd="$2" throttle="$3" envs="$4"; shift 4
  mkdir -p "$HOME/Library/LaunchAgents" "$LOG_DIR_MAC"; chmod 700 "$LOG_DIR_MAC"
  python3 - "$(svc_plist "$name")" "$(svc_label "$name")" "$wd" "$throttle" "$envs" "$(svc_log "$name")" "$@" <<'PY'
import os, plistlib, sys
path, label, wd, throttle, envs, log, *args = sys.argv[1:]
d = {
    "Label": label,
    "ProgramArguments": args,
    "WorkingDirectory": wd,
    "RunAtLoad": True,
    "KeepAlive": True,               # como Restart=always: si el proceso termina, launchd lo relanza
    "ThrottleInterval": int(throttle),  # como RestartSec
    "Umask": 0o077,
    "ProcessType": "Standard",
    "StandardOutPath": log,
    "StandardErrorPath": log,
    "EnvironmentVariables": dict(kv.split("=", 1) for kv in envs.split() if "=" in kv),
}
d["EnvironmentVariables"].setdefault("PATH", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")
tmp = path + ".tmp"
with open(tmp, "wb") as f:
    plistlib.dump(d, f)
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PY
}

# Carga (o recarga) el servicio y lo arranca. En Linux: daemon-reload + enable + restart (pide sudo).
svc_start() {
  if es_mac; then
    local dom="gui/$(id -u)" label plist i; label="$(svc_label "$1")"; plist="$(svc_plist "$1")"
    launchctl bootout "$dom/$label" 2>/dev/null || true
    # bootout es asíncrono: hasta que launchd suelta el servicio, bootstrap falla con «5: Input/output error»
    for i in $(seq 1 20); do launchctl print "$dom/$label" >/dev/null 2>&1 || break; sleep 0.5; done
    launchctl enable "$dom/$label"
    for i in 1 2 3 4 5; do
      launchctl bootstrap "$dom" "$plist" 2>/dev/null && break
      [ "$i" = 5 ] && { launchctl bootstrap "$dom" "$plist" || true; return 1; }
      sleep 2
    done
    launchctl kickstart -k "$dom/$label" 2>/dev/null || true
  else
    sudo systemctl daemon-reload
    sudo systemctl enable "$1" >/dev/null 2>&1
    sudo systemctl restart "$1"
  fi
}

svc_restart() {
  if es_mac; then launchctl kickstart -k "gui/$(id -u)/$(svc_label "$1")"; else sudo systemctl restart "$1"; fi
}

# Primera IP privada del equipo (192.168.x, 10.x o 172.16-31.x; sin la red de Docker).
lan_ip() {
  local ips
  if es_mac; then ips="$(ifconfig 2>/dev/null | awk '/inet /{print $2}')"
  else ips="$(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1)"; fi
  echo "$ips" | grep -E '^(192\.168\.|10\.|172\.(1[6-9]|2[0-9]|3[01])\.)' | grep -v '^172\.17\.' | head -1 || true
}

# Comprueba un SHA-256:  sha256_ok HUELLA ARCHIVO
sha256_ok() {
  if command -v sha256sum >/dev/null; then echo "$1  $2" | sha256sum -c --quiet - >/dev/null 2>&1
  else [ "$(shasum -a 256 "$2" 2>/dev/null | cut -d' ' -f1)" = "$1" ]; fi
}

# ¿Hay algo escuchando en 127.0.0.1:PUERTO?
port_open() { python3 -c 'import socket,sys; socket.create_connection(("127.0.0.1", int(sys.argv[1])), 2).close()' "$1" 2>/dev/null; }

# Cómo instalar paquetes que falten (para los mensajes de error).
pkg_hint() { if es_mac; then echo "brew install $*"; else echo "sudo apt install $*"; fi; }

# OpenSSL 3 (en macOS el del sistema es LibreSSL y no entiende todas las opciones del certificado).
openssl_bin() {
  if es_mac; then
    local p
    for p in /opt/homebrew/opt/openssl@3/bin/openssl /usr/local/opt/openssl@3/bin/openssl; do [ -x "$p" ] && { echo "$p"; return; }; done
  fi
  command -v openssl
}
