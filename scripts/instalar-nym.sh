#!/bin/sh
# Prepara NymVPN (Red → Nym) para que el panel lo pueda instalar y manejar sin ser root.
# Ejecútalo como root con el usuario del panel:   sudo scripts/instalar-nym.sh USUARIO [--instalar]
#   - Copia el ayudante root (nym-helper.py) a una ruta de root si la carpeta del panel no lo es.
#   - Crea /var/lib/atomic-market-nym, donde solo ese usuario puede dejar peticiones.
#   - Instala atomic-market-nym.path/.service (ejecutan las peticiones) y atomic-market-nym-lockdown.service
#     (vuelve a poner el bloqueo sin VPN al arrancar, antes de que haya red).
#   - Instala atomic-market-nym-asb.path/.service: «asb fuera de Nym» (el panel y asb-start lo piden en asb-request).
#   - Instala atomic-market-nym-asb-watch.timer: repasa «asb fuera de Nym» cada 20 s.
#   - Crea confirm: el panel confirma ahí los cambios de Nym; sin confirmación, el ayudante los deshace solo.
#   - Con --instalar, además descarga e instala ya nym-vpnd/nym-vpnc (si no, se hace desde el panel).
# Se puede repetir: deja todo como debe estar.
set -eu
# --- idioma ---
# Idioma de los mensajes (es/en): --lang en|es (o --lang=en), si no ATOMIC_LANG=en|es, si no español (no mira LC_ALL ni
# LANG: su salida la leen el panel o deploy/update.py y sin ATOMIC_LANG debe seguir igual). Los demás argumentos no cambian.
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
case "$L" in en|es) ;; *) L=es ;; esac   # sin el entorno: lo ejecuta el panel o su actualizador y lee la salida
export ATOMIC_LANG="$L"
_t() { if [ "$L" = en ] && [ $# -ge 2 ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
msg() { _t "$@"; printf '\n'; }
# --- fin idioma ---
[ "$(id -u)" = 0 ] || { msg 'Ejecútalo como root (sudo).' 'Run it as root (sudo).' >&2; exit 1; }
user=${1:-}
[ -n "$user" ] && id "$user" >/dev/null 2>&1 || { msg 'Uso: instalar-nym.sh USUARIO_DEL_PANEL [--instalar]' 'Usage: instalar-nym.sh PANEL_USER [--instalar] [--lang en|es]' >&2; exit 1; }
[ -d /run/systemd/system ] || { msg 'Hace falta systemd.' 'systemd is required.' >&2; exit 1; }
group=$(id -gn "$user")
src="$(cd "$(dirname "$0")" && pwd)/nym-helper.py"
case "$src" in
  /opt/atomic-market/*) helper=$src ;;  # paquete del LXC: la carpeta es de root
  *) install -d -m 755 -o root -g root /usr/local/lib/atomic-market-nym
     install -m 644 -o root -g root "$src" /usr/local/lib/atomic-market-nym/nym-helper.py
     helper=/usr/local/lib/atomic-market-nym/nym-helper.py ;;
esac
state=/var/lib/atomic-market-nym
install -d -m 750 -o root -g "$group" "$state"
[ -f "$state/request" ] || install -m 660 -o root -g "$group" /dev/null "$state/request"
chown root:"$group" "$state/request"; chmod 660 "$state/request"
[ -f "$state/asb-request" ] || install -m 660 -o root -g "$group" /dev/null "$state/asb-request"
chown root:"$group" "$state/asb-request"; chmod 660 "$state/asb-request"
# confirm: el panel escribe aquí el token de un cambio cuando el navegador le sigue llegando (si no, se deshace solo).
[ -f "$state/confirm" ] || install -m 660 -o root -g "$group" /dev/null "$state/confirm"
chown root:"$group" "$state/confirm"; chmod 660 "$state/confirm"
printf '%s\n' "$user" > "$state/user"; chmod 644 "$state/user"
cat > /etc/systemd/system/atomic-market-nym.path <<'EOF'
[Unit]
Description=Peticiones de NymVPN desde Atomic Market

[Path]
PathChanged=/var/lib/atomic-market-nym/request

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/atomic-market-nym.service <<EOF
[Unit]
Description=Instalar NymVPN o cambiar su bloqueo desde Atomic Market
StartLimitIntervalSec=0

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I $helper request
TimeoutStartSec=15min
UMask=0022
EOF
cat > /etc/systemd/system/atomic-market-nym-asb.path <<'EOF'
[Unit]
Description=asb fuera de Nym (Atomic Market)

[Path]
PathChanged=/var/lib/atomic-market-nym/asb-request

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/atomic-market-nym-asb.service <<EOF
[Unit]
Description=Sacar el asb de Nym (Tor directo) o volver a meterlo
# Sin límite de arranques: con el límite, unos cuantos reinicios seguidos del atomic_xmr dejaban la unidad .path
# en «failed» y ya nadie atendía las peticiones.
StartLimitIntervalSec=0

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I $helper asb
TimeoutStartSec=2min
UMask=0022
EOF
# Vigilancia de «asb fuera de Nym» cada 20 s (no depende del panel ni de la unidad .path): el atomic_xmr en su cgroup
# y la tabla atomic_market_asb según el túnel dividido de nym-vpnd.
cat > /etc/systemd/system/atomic-market-nym-asb-watch.service <<EOF
[Unit]
Description=Vigilar «asb fuera de Nym» (Atomic Market)
StartLimitIntervalSec=0

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I $helper watch
TimeoutStartSec=2min
UMask=0022
EOF
cat > /etc/systemd/system/atomic-market-nym-asb-watch.timer <<'EOF'
[Unit]
Description=Vigilar «asb fuera de Nym» cada 20 s (Atomic Market)

[Timer]
OnBootSec=30s
OnUnitActiveSec=20s
AccuracySec=5s

[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/atomic-market-nym-lockdown.service <<EOF
[Unit]
Description=Bloqueo sin VPN de Atomic Market (NymVPN)
DefaultDependencies=no
Before=network-pre.target nym-vpnd.service
Wants=network-pre.target
After=local-fs.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 -I $helper boot

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now atomic-market-nym.path >/dev/null 2>&1
systemctl enable --now atomic-market-nym-asb.path >/dev/null 2>&1
# Una unidad .path que llegó al límite de arranques se queda en «failed» hasta que se reinicia.
systemctl reset-failed atomic-market-nym.path atomic-market-nym-asb.path atomic-market-nym.service \
  atomic-market-nym-asb.service >/dev/null 2>&1 || true
systemctl restart atomic-market-nym.path atomic-market-nym-asb.path >/dev/null 2>&1 || true
systemctl enable --now atomic-market-nym-asb-watch.timer >/dev/null 2>&1
systemctl enable atomic-market-nym-lockdown.service >/dev/null 2>&1
if [ "${2:-}" = --instalar ]; then
  python3 -I "$helper" install
fi
msg "NymVPN preparado para el panel (usuario $user). Instálalo o actualízalo en Red → Nym." "NymVPN prepared for the panel (user $user). Install or update it in Network → Nym."
