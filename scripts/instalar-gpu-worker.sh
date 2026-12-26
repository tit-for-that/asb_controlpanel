#!/bin/bash
# Instala el servidor de GPU en red (servicio asb-gpu-worker) en la máquina que tiene la GPU NVIDIA.
# Los paneles de otras máquinas (VM, contenedores, otros PC) le mandan sus minados por la red local.
# No necesita ASB ni panel en esta máquina: solo este repositorio, el driver NVIDIA y CUDA.
#
# Uso:  scripts/instalar-gpu-worker.sh                (con tu usuario normal; pide sudo para el servicio)
#       scripts/instalar-gpu-worker.sh --nueva-clave  (cambia la clave: habrá que volver a enlazar los paneles)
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
REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP="$REPO/panel"
DIR="$APP/gpu-worker"
ME="$(id -un)"
say()  { printf '\n\033[1m%s\033[0m\n' "$(_t "$@")"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$(_t "$@")"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$(_t "$@")"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$(_t "$@")"; exit 1; }
ask()  { local q def a; q="$(_t "$1" "$2")"; def="${3:-}"; read -r -p "  $q${def:+ [$def]}: " a; echo "${a:-$def}"; }

[ "$(id -u)" -ne 0 ] || die "No lo ejecutes como root: usa tu usuario normal (se pedirá sudo cuando haga falta)." "Do not run it as root: use your normal user (sudo will be asked for when needed)."
[ "$(uname -s)" = Linux ] || die "El servidor de GPU necesita Linux con una GPU NVIDIA y CUDA. En un Mac, enlaza el panel con la GPU de otra máquina (docs/gpu.md)." "The GPU server needs Linux with an NVIDIA GPU and CUDA. On a Mac, link the panel to the GPU of another machine (docs/gpu.md)."

say "1/4 · Requisitos" "1/4 · Requirements"
command -v python3 >/dev/null || die "Falta python3" "python3 is missing"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || die "Hace falta Python 3.11 o superior" "Python 3.11 or later is required"
command -v openssl >/dev/null || die "Falta openssl (sudo apt install openssl)" "openssl is missing (sudo apt install openssl)"
command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1 || die "No hay driver NVIDIA funcionando (ver docs/gpu.md)" "No working NVIDIA driver (see docs/gpu.md)"
command -v nvcc >/dev/null || die "Falta CUDA (nvcc). Ver docs/gpu.md" "CUDA (nvcc) is missing. See docs/gpu.md"
ok "GPU: $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"

say "2/4 · Minero GPU" "2/4 · GPU miner"
"$APP/gpu/build.sh" || die "No se pudo compilar o verificar el minero GPU" "Could not build or verify the GPU miner"
ok "Minero GPU compilado y verificado contra Python" "GPU miner built and verified against Python"

say "3/4 · Clave y certificado" "3/4 · Key and certificate"
mkdir -p "$DIR"; chmod 700 "$DIR"
if [ ! -s "$DIR/token" ] || [ "${1:-}" = "--nueva-clave" ]; then
  ( umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$DIR/token" )
  ok "Clave compartida nueva" "New shared key"
else
  ok "Se conserva la clave compartida (para cambiarla: --nueva-clave)" "The shared key is kept (to change it: --nueva-clave)"
fi
if [ ! -s "$DIR/server.crt" ] || [ ! -s "$DIR/server.key" ]; then
  ( umask 077
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 -subj "/CN=asb-gpu-worker" \
      -keyout "$DIR/server.key" -out "$DIR/server.crt" 2>/dev/null )
  ok "Certificado propio (10 años). Los paneles fijan su huella: no hace falta instalar ninguna autoridad" "Own certificate (10 years). The panels pin its fingerprint: no authority needs to be installed"
else
  ok "Se conserva el certificado" "The certificate is kept"
fi

say "4/4 · Servicio asb-gpu-worker" "4/4 · asb-gpu-worker service"
PORT="$(ask "Puerto" "Port" "8445")"
ALLOW="$(ask "Redes que pueden usar la GPU" "Networks allowed to use the GPU" "192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,127.0.0.0/8")"
sudo tee /etc/systemd/system/asb-gpu-worker.service >/dev/null <<EOF
[Unit]
Description=Servidor de GPU en red para Atomic Market
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
User=$ME
WorkingDirectory=$APP
Environment=GPU_WORKER_PORT=$PORT
Environment=GPU_ALLOW=$ALLOW
ExecStart=/usr/bin/python3 -I $APP/gpu_server.py
Restart=always
RestartSec=10
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
if sudo ufw status 2>/dev/null | grep -qE "Status: active|Estado: activo"; then
  for n in ${ALLOW//,/ }; do
    case "$n" in 127.*|::1*) ;; *) sudo ufw allow from "$n" to any port "$PORT" proto tcp >/dev/null ;; esac
  done
  ok "Cortafuegos (ufw): puerto $PORT abierto solo a $ALLOW" "Firewall (ufw): port $PORT open only to $ALLOW"
fi
sudo systemctl daemon-reload
sudo systemctl enable asb-gpu-worker >/dev/null 2>&1
sudo systemctl restart asb-gpu-worker
sleep 2
systemctl is-active --quiet asb-gpu-worker || { journalctl -u asb-gpu-worker -n 20 --no-pager; die "asb-gpu-worker no arrancó" "asb-gpu-worker did not start"; }
ok "asb-gpu-worker en marcha en el puerto $PORT" "asb-gpu-worker running on port $PORT"

LAN_IP="$(ip -4 route get 192.168.255.255 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)"
say "Listo" "Done"
msg "  Código de enlace (pégalo en el instalador del panel de cada máquina que vaya a usar esta GPU," "  Link code (paste it into the panel installer of each machine that will use this GPU,"
msg "  o allí: python3 panel/gpu_remote.py enlazar 'CÓDIGO'):" "  or there: python3 panel/gpu_remote.py enlazar 'CODE'):"
echo
echo "    $(GPU_WORKER_PORT="$PORT" python3 -I "$APP/gpu_server.py" codigo "${LAN_IP:-$(_t IP-DE-ESTE-EQUIPO IP-OF-THIS-MACHINE)}")"
echo
warn "El código lleva la clave: trátalo como una contraseña. Para verlo otra vez:" "The code contains the key: treat it like a password. To see it again:"
echo "      GPU_WORKER_PORT=$PORT python3 -I $APP/gpu_server.py codigo"
