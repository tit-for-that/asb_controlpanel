#!/bin/bash
# Instalador del panel web del ASB (eigenwallet). Ejecútalo con tu usuario normal (el mismo que ejecuta el ASB):
#   ./install.sh
# Pide lo necesario, instala el ASB si no lo hay, crea el servicio asb-panel y genera el certificado HTTPS.
# Linux: servicios systemd. macOS (Apple Silicon o Intel): LaunchAgents de tu usuario (ver docs/macos.md).
# Se puede volver a ejecutar: si ya hay un panel, ofrece usar su configuración (Intro) o cambiarla. No borra los datos del panel.
set -euo pipefail

# --- idioma ---
# Idioma de los mensajes (es/en): --lang en|es (o --lang=en), si no ATOMIC_LANG=en|es, si no el del entorno (LC_ALL,
# LC_MESSAGES o LANG, el primero que tenga valor): «en…» → inglés; si no, español. Los demás argumentos no cambian.
# Se exporta en ATOMIC_LANG para los scripts que se llamen desde aquí. _t 'español' 'English' escribe uno de los dos.
L=; n=$#
while [ "$n" -gt 0 ]; do
  a=$1; shift; n=$((n - 1))
  case "$a" in
    --lang=*) L=${a#--lang=} ;;
    --lang) if [ "$n" -gt 0 ]; then L=$1; shift; n=$((n - 1)); fi ;;
    *) set -- ${1+"$@"} "$a" ;;
  esac
done
case "$L" in en|es) ;; *) L=${ATOMIC_LANG:-} ;; esac
case "$L" in en|es) ;; *) case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in en*) L=en ;; *) L=es ;; esac ;; esac
export ATOMIC_LANG="$L"
_t() { if [ "$L" = en ] && [ $# -ge 2 ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
msg() { _t "$@"; printf '\n'; }
# --- fin idioma ---
REPO="$(cd "$(dirname "$0")" && pwd)"
APP="$REPO/panel"
ME="$(id -un)"
say()  { printf '\n\033[1m%s\033[0m\n' "$(_t "$@")"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$(_t "$@")"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$(_t "$@")"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$(_t "$@")"; exit 1; }
ask()  { local q def a; q="$(_t "$1" "$2")"; def="${3:-}"; read -r -p "  $q${def:+ [$def]}: " a; echo "${a:-$def}"; }
yes()  { local a; read -r -p "  $(_t "$1" "$2") $(_t '[s/N]' '[y/N]'): " a; [[ "$a" =~ ^[sSyY] ]]; }
si()   { local a; read -r -p "  $(_t "$1" "$2") $(_t '[S/n]' '[Y/n]'): " a; [[ ! "$a" =~ ^[nN] ]]; }   # Intro = sí
. "$REPO/scripts/lib-sistema.sh"

[ "$(id -u)" -ne 0 ] || die "No lo ejecutes como root: usa tu usuario normal (se pedirá sudo cuando haga falta)." "Do not run it as root: use your normal user (sudo will be asked for when needed)."

say "1/6 · Requisitos" "1/6 · Requirements"
command -v python3 >/dev/null || die "Falta python3 ($(pkg_hint python))" "python3 is missing ($(pkg_hint python))"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || die "Hace falta Python 3.11 o superior ($(pkg_hint python); en macOS, que el de Homebrew vaya primero en el PATH)" "Python 3.11 or later is required ($(pkg_hint python); on macOS, put the Homebrew one first in the PATH)"
ok "Python $(python3 -c 'import platform; print(platform.python_version())')"
OPENSSL="$(openssl_bin || true)"; export OPENSSL
[ -n "$OPENSSL" ] || die "Falta openssl ($(pkg_hint openssl))" "openssl is missing ($(pkg_hint openssl))"
if es_mac; then
  "$OPENSSL" version | grep -q "^OpenSSL 3" || die "Hace falta OpenSSL 3 (el de macOS es LibreSSL): brew install openssl@3" "OpenSSL 3 is required (the macOS one is LibreSSL): brew install openssl@3"
fi
ok "openssl"
if es_mac; then
  [ "$(uname -m)" = arm64 ] || warn "Este Mac no es Apple Silicon: debería funcionar, pero solo se ha probado en Apple Silicon" "This Mac is not Apple Silicon: it should work, but it has only been tested on Apple Silicon"
  for c in curl launchctl sudo; do command -v "$c" >/dev/null || die "Falta «${c}»" "Missing: ${c}"; done
  sudo -v || die "Tu usuario necesita ser administrador (se usa sudo para instalar los programas en /usr/local/bin)" "Your user must be an administrator (sudo is used to install the programs in /usr/local/bin)"
  ok "launchd (servicios de tu usuario, en ~/Library/LaunchAgents)" "launchd (services of your user, in ~/Library/LaunchAgents)"
else
  command -v systemctl >/dev/null || die "Hace falta systemd" "systemd is required"
  for c in curl ip ss sudo; do command -v "$c" >/dev/null || die "Falta «${c}» (sudo apt install curl iproute2 sudo)" "Missing: ${c} (sudo apt install curl iproute2 sudo)"; done
  sudo -v || die "Tu usuario necesita sudo (en Debian: su -c 'usermod -aG sudo $ME' y vuelve a entrar)" "Your user needs sudo (on Debian: su -c 'usermod -aG sudo $ME' and log in again)"
  ok "systemd"
fi
command -v sqlite3 >/dev/null || python3 -c 'import sqlite3' || die "Falta el módulo sqlite3 de Python" "The Python sqlite3 module is missing"
# El panel necesita el paquete «cryptography» (claves ed25519 y secp256k1 del minado y de la identidad).
# Linux: el de la distribución. macOS: el Python de Homebrew no deja instalar paquetes con pip,
# así que se crea un entorno virtual solo para el panel en panel/.venv (no se sube a git).
PY="$(command -v python3)"
if ! "$PY" -I -c 'import cryptography' 2>/dev/null; then
  if es_mac; then
    VENV="$APP/.venv"
    if ! "$VENV/bin/python3" -I -c 'import cryptography' 2>/dev/null; then
      msg "  Instalando «cryptography» para el panel en $VENV (desde PyPI)…" "  Installing cryptography for the panel in $VENV (from PyPI)…"
      rm -rf "$VENV"
      python3 -m venv "$VENV" || die "No se pudo crear el entorno virtual $VENV" "Could not create the virtual environment $VENV"
      "$VENV/bin/python3" -m pip install -q --disable-pip-version-check --only-binary :all: "cryptography>=42" \
        || die "No se pudo instalar cryptography (¿sin internet?)" "Could not install cryptography (no internet?)"
    fi
    PY="$VENV/bin/python3"
  else
    sudo apt-get install -y python3-cryptography >/dev/null || die "No se pudo instalar python3-cryptography" "Could not install python3-cryptography"
  fi
  "$PY" -I -c 'import cryptography' 2>/dev/null || die "Falta el paquete cryptography de Python" "The Python cryptography package is missing"
fi
ok "cryptography $("$PY" -I -c 'import cryptography; print(cryptography.__version__)')"
# Copia en el NAS (Configuración → Panel → Backups): smbclient (SMB/CIFS) y paramiko (SFTP), en espacio de usuario. Si no
# se pueden instalar, el panel funciona igual y la sección del NAS dice qué falta.
if ! es_mac && command -v apt-get >/dev/null; then
  if ! command -v smbclient >/dev/null || ! "$PY" -I -c 'import paramiko' 2>/dev/null; then
    sudo apt-get install -y --no-install-recommends smbclient python3-paramiko >/dev/null 2>&1 \
      && ok "smbclient + paramiko (copia en el NAS)" "smbclient + paramiko (NAS backups)" \
      || warn "No se pudo instalar smbclient/python3-paramiko: la copia en el NAS no estará disponible" "Could not install smbclient/python3-paramiko: NAS backups will not be available"
  fi
fi

# ¿Ya hay un panel instalado? Se leen sus valores para poder reutilizarlos sin volver a preguntar.
cur_env() {  # valor de una variable del servicio asb-panel (vacío si no está)
  if es_mac; then
    /usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:$1" "$(svc_plist asb-panel)" 2>/dev/null || true
  else
    systemctl show asb-panel -p Environment --value 2>/dev/null | tr ' ' '\n' | sed -n "s/^$1=//p" | head -1
  fi
}
REUSE=0
if svc_exists asb-panel; then
  CUR_SERVICE="$(cur_env ASB_SERVICE)"; CUR_HOME="$(cur_env ASB_HOME)"; CUR_RPC="$(cur_env ASB_RPC_URL)"
  CUR_PORT="$(cur_env PANEL_PORT)"; CUR_TLS="$(cur_env PANEL_TLS_PORT)"; CUR_ALLOW="$(cur_env PANEL_ALLOW)"
  if [ -n "$CUR_SERVICE" ] && [ -n "$CUR_HOME" ] && [ -n "$CUR_RPC" ] && [ -n "$CUR_PORT" ] && [ -n "$CUR_TLS" ] && [ -n "$CUR_ALLOW" ]; then
    say "Configuración existente" "Existing configuration"
    msg "  Servicio del ASB   $CUR_SERVICE" "  ASB service        $CUR_SERVICE"
    msg "  Carpeta del ASB    $CUR_HOME" "  ASB folder         $CUR_HOME"
    msg "  RPC del ASB        $CUR_RPC" "  ASB RPC            $CUR_RPC"
    msg "  Puertos            $CUR_PORT (HTTP) · $CUR_TLS (HTTPS)" "  Ports              $CUR_PORT (HTTP) · $CUR_TLS (HTTPS)"
    msg "  Redes permitidas   $CUR_ALLOW" "  Allowed networks   $CUR_ALLOW"
    msg "  Contraseñas, certificado y datos del panel: se conservan" "  Passwords, certificate and panel data: kept"
    if si "¿Usar la configuración existente? (solo se actualiza el servicio del panel)" "Use the existing configuration? (only the panel service is updated)"; then
      REUSE=1
      ASB_SERVICE="$CUR_SERVICE"; ASB_HOME="$CUR_HOME"; RPC_URL="$CUR_RPC"
      PORT="$CUR_PORT"; TLS_PORT="$CUR_TLS"; ALLOW="$CUR_ALLOW"
    fi
  fi
fi

say "2/6 · ASB"
[ "$REUSE" = 1 ] || ASB_SERVICE="$(ask "Nombre del servicio del ASB" "ASB service name" "asb")"
ASB_RPC_PORT="${ASB_RPC_PORT:-9944}"
ASB_JUST_INSTALLED=0
if ! svc_exists "$ASB_SERVICE"; then
  warn "No hay ningún ASB instalado como servicio «${ASB_SERVICE}»." "There is no ASB installed as service ${ASB_SERVICE}."
  if yes "¿Instalarlo ahora? (descarga la última versión de eigenwallet, verifica su firma y lo configura)" "Install it now? (downloads the latest eigenwallet release, verifies its signature and configures it)"; then
    ASB_HOME="$(ask "Carpeta del ASB" "ASB folder" "$HOME/asb")"; ASB_HOME="${ASB_HOME/#\~/$HOME}"
    ASB_HOME="$ASB_HOME" ASB_HOME_FIXED=1 ASB_SERVICE="$ASB_SERVICE" ASB_RPC_PORT="$ASB_RPC_PORT" PANEL_APP="$APP" \
      "$REPO/scripts/instalar-asb.sh" || die "No se completó la instalación del ASB" "The ASB installation did not complete"
    ASB_JUST_INSTALLED=1
  fi
fi
if [ "$ASB_JUST_INSTALLED" = 0 ] && [ "$REUSE" = 0 ]; then
  ASB_HOME="$(ask "Carpeta del ASB (la que tiene config.toml)" "ASB folder (the one with config.toml)" "$HOME/asb")"; ASB_HOME="${ASB_HOME/#\~/$HOME}"
fi
[ -f "$ASB_HOME/config.toml" ] && ok "config.toml encontrado" "config.toml found" || warn "No encuentro $ASB_HOME/config.toml (el panel funcionará, pero sin datos hasta que exista)" "$ASB_HOME/config.toml not found (the panel will work, but without data until it exists)"
if svc_exists "$ASB_SERVICE"; then
  ok "servicio $ASB_SERVICE encontrado" "service $ASB_SERVICE found"
  SU="$(svc_user "$ASB_SERVICE")"
  [ -z "$SU" ] || [ "$SU" = "$ME" ] || warn "El ASB se ejecuta como «${SU}» y el panel lo hará como «${ME}»: para reiniciar el ASB desde el panel tienen que ser el mismo usuario" "The ASB runs as ${SU} and the panel will run as ${ME}: to restart the ASB from the panel they must be the same user"
else
  warn "No existe el servicio $ASB_SERVICE: el panel no podrá mostrar su estado ni reiniciarlo" "The service $ASB_SERVICE does not exist: the panel will not be able to show its status or restart it"
fi
if [ "$ASB_JUST_INSTALLED" = 1 ]; then
  RPC_URL="http://127.0.0.1:$ASB_RPC_PORT"
  ok "RPC en $RPC_URL con la contraseña recién generada (ya guardada para el panel)" "RPC at $RPC_URL with the newly generated password (already saved for the panel)"
elif [ "$REUSE" = 0 ]; then
  RPC_URL="$(ask "URL del RPC del ASB" "ASB RPC URL" "http://127.0.0.1:$ASB_RPC_PORT")"
fi
if [ "$REUSE" = 1 ] && [ -s "$APP/rpc-password" ]; then
  ok "Se conserva la contraseña de asb-controller" "The asb-controller password is kept"
elif [ "$ASB_JUST_INSTALLED" = 0 ] && { [ ! -s "$APP/rpc-password" ] || yes "Ya hay una contraseña RPC guardada. ¿Cambiarla?" "An RPC password is already saved. Change it?"; }; then
  read -r -s -p "  $(_t 'Contraseña de asb-controller (RPC); vacío para saltar' 'asb-controller (RPC) password; empty to skip'): " RPCPW; echo
  if [ -n "$RPCPW" ]; then
    (umask 077; printf '%s\n' "$RPCPW" > "$APP/rpc-password")
    HDR="$(mktemp)"; (umask 077; printf 'Authorization: Bearer %s\n' "$RPCPW" > "$HDR")  # fuera de la línea de comandos
    code=$(curl -s -o /dev/null -w '%{http_code}' -H @"$HDR" -H 'Content-Type: application/json' \
      -d '{"jsonrpc":"2.0","id":1,"method":"peer_id","params":{}}' "$RPC_URL" || true)
    rm -f "$HDR"
    case "$code" in 200) ok "RPC responde y acepta la contraseña" "The RPC responds and accepts the password" ;; 401) warn "El RPC rechaza la contraseña (401). Puedes repetir la instalación para cambiarla." "The RPC rejects the password (401). You can run the installation again to change it." ;; *) warn "El RPC no responde ahora (código $code). Se guarda igual." "The RPC is not responding right now (code $code). It is saved anyway." ;; esac
  else
    warn "Sin contraseña RPC: el panel solo mostrará el servicio y los logs" "Without an RPC password the panel will only show the service and the logs"
  fi
  unset RPCPW
fi

say "3/6 · Acceso al panel" "3/6 · Panel access"
if [ "$REUSE" = 1 ] && [ -s "$APP/panel-password" ]; then
  ok "Se conserva la contraseña del panel" "The panel password is kept"
elif [ ! -s "$APP/panel-password" ] || yes "Ya hay contraseña del panel. ¿Cambiarla?" "There is already a panel password. Change it?"; then
  while true; do
    read -r -s -p "  $(_t 'Contraseña para entrar al panel (mín. 10 caracteres)' 'Password to log in to the panel (min. 10 characters)'): " P1; echo
    read -r -s -p "  $(_t 'Repítela' 'Repeat it'): " P2; echo
    [ "$P1" = "$P2" ] || { warn "No coinciden" "They do not match"; continue; }
    [ "${#P1}" -ge 10 ] || { warn "Demasiado corta" "Too short"; continue; }
    break
  done
  (umask 077; printf '%s\n' "$P1" > "$APP/panel-password")
  unset P1 P2
  ok "Contraseña del panel guardada" "Panel password saved"
fi
LAN_IP="$(lan_ip)"
if [ "$REUSE" = 1 ]; then
  ok "Puertos $PORT/$TLS_PORT y redes $ALLOW: los de antes" "Ports $PORT/$TLS_PORT and networks $ALLOW: unchanged"
else
  PORT="$(ask "Puerto HTTP (solo redirige a HTTPS)" "HTTP port (only redirects to HTTPS)" "8090")"
  TLS_PORT="$(ask "Puerto HTTPS" "HTTPS port" "8443")"
  case "$LAN_IP" in 192.168.*) NET=192.168.0.0/16 ;; 10.*) NET=10.0.0.0/8 ;; 172.*) NET=172.16.0.0/12 ;; *) NET=192.168.0.0/16 ;; esac
  ALLOW="$(ask "Redes que pueden entrar (separadas por comas)" "Networks allowed in (comma-separated)" "$NET")"
  ALLOW="$ALLOW,127.0.0.0/8,::1/128"
fi
python3 -c 'import ipaddress,sys; [ipaddress.ip_network(n.strip()) for n in sys.argv[1].split(",")]' "$ALLOW" || die "Red no válida: $ALLOW" "Invalid network: $ALLOW"

say "4/6 · Certificado HTTPS" "4/6 · HTTPS certificate"
chmod 700 "$APP/tls"
if [ -f "$APP/tls/server.crt" ] && { [ "$REUSE" = 1 ] || ! yes "Ya hay certificado. ¿Generarlo de nuevo (la autoridad se conserva)?" "There is already a certificate. Generate it again (the authority is kept)?"; }; then
  ok "Se conserva el certificado actual" "The current certificate is kept"
else
  rc=0; PANEL_TLS_PORT="$TLS_PORT" "$APP/tls/generar-certs.sh" ${LAN_IP:+"$LAN_IP"} || rc=$?
  if [ "$rc" = 3 ] && yes "¿Crear una autoridad nueva? (habrá que instalarla otra vez en tus equipos)" "Create a new authority? (it will have to be installed again on your devices)"; then
    PANEL_TLS_PORT="$TLS_PORT" "$APP/tls/generar-certs.sh" --nueva-autoridad ${LAN_IP:+"$LAN_IP"} || die "No se pudo generar el certificado" "Could not generate the certificate"
  elif [ "$rc" != 0 ]; then
    [ -f "$APP/tls/server.crt" ] && warn "Se conserva el certificado anterior (puedes renovarlo en Configuración → Panel)" "The previous certificate is kept (you can renew it in Settings → Panel)" || die "No se pudo generar el certificado" "Could not generate the certificate"
  fi
fi

say "5/6 · Servicio asb-panel" "5/6 · asb-panel service"
mkdir -p "$APP/backups" "$APP/vanity"; chmod 700 "$APP/backups" "$APP/vanity"
UNIT=$(cat <<EOF
[Unit]
Description=Panel web del ASB
Wants=network-online.target
After=network-online.target $ASB_SERVICE.service
StartLimitIntervalSec=0

[Service]
User=$ME
WorkingDirectory=$APP
ExecStart=$PY -I $APP/panel.py
Environment=PANEL_PORT=$PORT
Environment=PANEL_TLS_PORT=$TLS_PORT
Environment=PANEL_ALLOW=$ALLOW
Environment=ASB_HOME=$ASB_HOME
Environment=ASB_SERVICE=$ASB_SERVICE
Environment=ASB_RPC_URL=$RPC_URL
Restart=always
RestartSec=5
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
)
if es_mac; then
  for v in "$APP" "$ASB_HOME" "$RPC_URL" "$ALLOW"; do [[ "$v" != *" "* ]] || die "Las rutas no pueden llevar espacios en macOS: $v" "Paths cannot contain spaces on macOS: $v"; done
  svc_write_plist asb-panel "$APP" 5 \
    "PANEL_PORT=$PORT PANEL_TLS_PORT=$TLS_PORT PANEL_ALLOW=$ALLOW ASB_HOME=$ASB_HOME ASB_SERVICE=$ASB_SERVICE ASB_RPC_URL=$RPC_URL" \
    "$PY" -I "$APP/panel.py"
else
  [[ "$ME" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ && "$ASB_SERVICE" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.@-]*$ ]] \
    || die "Usuario o servicio no válido para configurar la restauración web" "Invalid user or service for setting up the web restore"
  SYSTEMCTL=/usr/bin/systemctl
  [ -x "$SYSTEMCTL" ] || SYSTEMCTL=/bin/systemctl
  [ -x "$SYSTEMCTL" ] || die "No se encontró systemctl en /usr/bin ni /bin" "systemctl was not found in /usr/bin or /bin"
  ASB_UNIT="${ASB_SERVICE%.service}.service"
  RESTORE_RULE="$ME ALL=(root) NOPASSWD: $SYSTEMCTL stop -- $ASB_UNIT, $SYSTEMCTL start -- $ASB_UNIT, $SYSTEMCTL stop -- simplex-bot.service, $SYSTEMCTL start -- simplex-bot.service"
  printf '%s\n' "$RESTORE_RULE" | sudo visudo -c -f - >/dev/null || die "Regla de restauración no válida" "Invalid restore rule"
  printf '%s\n' "$RESTORE_RULE" | sudo install -o root -g root -m 0440 /dev/stdin /etc/sudoers.d/asb-panel-restore
  echo "$UNIT" | sudo tee /etc/systemd/system/asb-panel.service >/dev/null
fi
if ! es_mac && sudo ufw status 2>/dev/null | grep -qE "Status: active|Estado: activo"; then
  for n in ${ALLOW//,/ }; do
    case "$n" in 127.*|::1*) ;; *) sudo ufw allow from "$n" to any port "$PORT" proto tcp >/dev/null
                                   sudo ufw allow from "$n" to any port "$TLS_PORT" proto tcp >/dev/null ;; esac
  done
  ok "Cortafuegos (ufw): puertos $PORT y $TLS_PORT abiertos solo a $ALLOW" "Firewall (ufw): ports $PORT and $TLS_PORT open only to $ALLOW"
fi
svc_start asb-panel
sleep 3
svc_is_active asb-panel && ok "asb-panel en marcha" "asb-panel running" || { svc_logs asb-panel 20; die "asb-panel no arrancó" "asb-panel did not start"; }
if es_mac; then
  warn "Si el cortafuegos de macOS está activado, permite las conexiones entrantes a python3 (Ajustes → Red → Cortafuegos)" "If the macOS firewall is on, allow incoming connections to python3 (System Settings → Network → Firewall)"
fi

say "6/6 · Extras opcionales" "6/6 · Optional extras"
if command -v monero-wallet-cli >/dev/null || [ -x "$HOME/monero-cli/monero-wallet-cli" ] \
   || compgen -G "$HOME/Descargas/monero*/**/monero-wallet-cli" >/dev/null || compgen -G "$HOME/Downloads/monero*/**/monero-wallet-cli" >/dev/null \
   || compgen -G "/opt/monero*/**/monero-wallet-cli" >/dev/null \
   || [ -x /Applications/monero-wallet-gui.app/Contents/MacOS/monero-wallet-cli ]; then
  ok "monero-wallet-cli encontrado" "monero-wallet-cli found"
elif [ "$REUSE" = 0 ] && yes "¿Instalar monero-wallet-cli (oficial de getmonero.org, firma comprobada)? Hace falta para usar las direcciones Monero minadas en el ASB" "Install monero-wallet-cli (official, from getmonero.org, signature checked)? It is needed to use the mined Monero addresses in the ASB"; then
  "$REPO/scripts/instalar-monero-cli.sh" || warn "No se instaló monero-wallet-cli (más tarde: scripts/instalar-monero-cli.sh)" "monero-wallet-cli was not installed (later: scripts/instalar-monero-cli.sh)"
else
  warn "Sin monero-wallet-cli, las direcciones Monero minadas no se podrán usar en el ASB (más tarde: scripts/instalar-monero-cli.sh)" "Without monero-wallet-cli the mined Monero addresses cannot be used in the ASB (later: scripts/instalar-monero-cli.sh)"
fi
if [ "$REUSE" = 1 ]; then
  ok "Minado: sin cambios" "Mining: unchanged"
elif command -v nvcc >/dev/null && command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1; then
  if yes "Hay GPU NVIDIA y CUDA. ¿Compilar el minero GPU (direcciones e identidades personalizadas)?" "There is an NVIDIA GPU and CUDA. Build the GPU miner (custom addresses and identities)?"; then
    "$APP/gpu/build.sh" && ok "Minero GPU listo" "GPU miner ready" || warn "No se pudo compilar el minero GPU (el minado irá por CPU)" "Could not build the GPU miner (mining will use the CPU)"
  fi
else
  ok "Sin GPU NVIDIA/CUDA en este equipo" "No NVIDIA GPU/CUDA on this machine"
fi
if [ "$REUSE" = 0 ] && [ ! -x "$APP/gpu/vanity_gpu" ]; then
  if [ -f "$APP/gpu-remote.json" ]; then
    ok "GPU remota ya enlazada ($("$PY" -I "$APP/gpu_remote.py" probar 2>&1 || true))" "Remote GPU already linked ($("$PY" -I "$APP/gpu_remote.py" probar 2>&1 || true))"
  elif yes "¿Usar la GPU de otra máquina? (servidor asb-gpu-worker: ver docs/gpu.md)" "Use the GPU of another machine? (asb-gpu-worker server: see docs/gpu.md)"; then
    read -r -s -p "  $(_t 'Pega el código de enlace (asbgpu://…; no se muestra)' 'Paste the link code (asbgpu://…; not shown)'): " CODE; echo
    if "$PY" -I "$APP/gpu_remote.py" enlazar "$CODE"; then
      svc_restart asb-panel; ok "GPU remota enlazada" "Remote GPU linked"
    else
      warn "No se pudo enlazar. Más tarde: python3 panel/gpu_remote.py enlazar 'CÓDIGO'" "Could not link it. Later: python3 panel/gpu_remote.py enlazar 'CODE'"
    fi
    unset CODE
  else
    ok "El minado de direcciones usará la CPU" "Address mining will use the CPU"
  fi
fi
if ! es_mac; then
  if [ -e /etc/systemd/system/atomic-market-nym.path ]; then
    sudo "$REPO/scripts/instalar-nym.sh" --lang "$L" "$ME" >/dev/null && ok "NymVPN: ayudante al día (Red → Nym)" "NymVPN: helper up to date (Network → Nym)" || warn "No se pudo actualizar el ayudante de NymVPN" "Could not update the NymVPN helper"
  elif yes "¿Preparar NymVPN (VPN para todo el servidor; se instala y maneja en Red → Nym)?" "Prepare NymVPN (VPN for the whole server; installed and managed in Network → Nym)?"; then
    sudo "$REPO/scripts/instalar-nym.sh" --lang "$L" "$ME" && ok "NymVPN preparado: instálalo desde Red → Nym" "NymVPN prepared: install it from Network → Nym" || warn "No se preparó NymVPN (más tarde: sudo scripts/instalar-nym.sh $ME)" "NymVPN was not prepared (later: sudo scripts/instalar-nym.sh $ME)"
  fi
fi
if svc_exists simplex-bot; then
  ok "Bot de SimpleX ya instalado" "SimpleX bot already installed"
elif [ "$REUSE" = 0 ] && yes "¿Instalar el bot de SimpleX para recibir avisos en el móvil?" "Install the SimpleX bot to receive alerts on your phone?"; then
  "$REPO/scripts/instalar-simplex-bot.sh" && svc_restart asb-panel || warn "No se instaló el bot de SimpleX" "The SimpleX bot was not installed"
fi

say "Listo" "Done"
msg "  Abre:  https://${LAN_IP:-IP-DE-ESTE-EQUIPO}:$TLS_PORT" "  Open:  https://${LAN_IP:-IP-OF-THIS-MACHINE}:$TLS_PORT"
msg "  Para que el navegador no avise, instala la autoridad en tus equipos: http://${LAN_IP:-IP}:$PORT/ca.crt" "  So the browser does not warn, install the authority on your devices: http://${LAN_IP:-IP}:$PORT/ca.crt"
FPR="$("$OPENSSL" x509 -in "$APP/tls/ca.crt" -noout -fingerprint -sha256 | cut -d= -f2)" || true
msg "  (huella: $FPR)" "  (fingerprint: $FPR)"
msg "  Instrucciones: README.md → «Instalar la autoridad en tus equipos»" "  Instructions: README.md (section on installing the authority on your devices)"
echo
msg "  En el panel solo se escribe la contraseña del panel. La de asb-controller (RPC) es interna:" "  In the panel you only type the panel password. The asb-controller (RPC) one is internal:"
msg "  el panel la usa por dentro y no la pide. Para usar asb-controller en la terminal:  cat $APP/rpc-password" "  the panel uses it internally and never asks for it. To use asb-controller in the terminal:  cat $APP/rpc-password"
if es_mac; then
  echo
  [ "$(pmset -g 2>/dev/null | awk '$1=="sleep"{print $2}')" = 0 ] \
    || warn "El Mac se duerme solo: el ASB debe estar siempre encendido. Desactiva el reposo: sudo pmset -a sleep 0 (ver docs/macos.md)" "The Mac goes to sleep by itself: the ASB must always be on. Disable sleep: sudo pmset -a sleep 0 (see docs/macos.md)"
  warn "Los servicios son de tu usuario: funcionan mientras tu sesión esté abierta (activa el inicio de sesión automático si el Mac se reinicia)" "The services belong to your user: they run while your session is open (enable automatic login in case the Mac restarts)"
fi
