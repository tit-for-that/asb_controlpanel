#!/bin/bash
# Quita los servicios del panel (asb-panel y, si existe, simplex-bot). No toca el ASB ni borra datos:
# la carpeta panel/ (contraseñas, certificados, claves minadas, copias) y ~/wallets se quedan donde están.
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
. "$(cd "$(dirname "$0")" && pwd)/scripts/lib-sistema.sh"
for s in asb-panel simplex-bot; do
  if es_mac; then
    if svc_exists "$s"; then  # LaunchAgent de tu usuario (org.asb-panel.*): sin sudo
      launchctl bootout "gui/$(id -u)/$(svc_label "$s")" 2>/dev/null || true
      rm -f "$(svc_plist "$s")"
      msg "Quitado el servicio $(svc_label "$s")" "Removed the service $(svc_label "$s")"
    fi
  elif systemctl cat "$s" >/dev/null 2>&1; then
    sudo systemctl disable --now "$s" >/dev/null 2>&1 || true
    sudo rm -f "/etc/systemd/system/$s.service"
    msg "Quitado el servicio $s" "Removed the service $s"
  fi
done
if ! es_mac; then
  sudo rm -f /etc/sudoers.d/asb-panel-restore
  sudo systemctl daemon-reload
fi
DATA="$(cd "$(dirname "$0")" && pwd)/panel"
msg "Hecho. Los datos siguen en $DATA y en ~/wallets: bórralos a mano solo si estás seguro" "Done. The data is still in $DATA and in ~/wallets: delete it by hand only if you are sure"
msg "(ahí están las claves de las direcciones minadas y las copias de identidades anteriores del ASB)." "(that is where the keys of the mined addresses and the copies of earlier ASB identities are)."
