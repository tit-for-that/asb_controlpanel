#!/bin/bash
# Quita los servicios del panel (asb-panel y, si existe, simplex-bot). No toca el ASB ni borra datos:
# la carpeta panel/ (contraseñas, certificados, claves minadas, copias) y ~/wallets se quedan donde están.
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/scripts/lib-sistema.sh"
for s in asb-panel simplex-bot; do
  if es_mac; then
    if svc_exists "$s"; then  # LaunchAgent de tu usuario (org.asb-panel.*): sin sudo
      launchctl bootout "gui/$(id -u)/$(svc_label "$s")" 2>/dev/null || true
      rm -f "$(svc_plist "$s")"
      echo "Quitado el servicio $(svc_label "$s")"
    fi
  elif systemctl cat "$s" >/dev/null 2>&1; then
    sudo systemctl disable --now "$s" >/dev/null 2>&1 || true
    sudo rm -f "/etc/systemd/system/$s.service"
    echo "Quitado el servicio $s"
  fi
done
if ! es_mac; then
  sudo rm -f /etc/sudoers.d/asb-panel-restore
  sudo systemctl daemon-reload
fi
echo "Hecho. Los datos siguen en $(cd "$(dirname "$0")" && pwd)/panel y en ~/wallets: bórralos a mano solo si estás seguro"
echo "(ahí están las claves de las direcciones minadas y las copias de identidades anteriores del ASB)."
