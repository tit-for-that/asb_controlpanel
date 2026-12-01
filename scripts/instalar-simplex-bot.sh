#!/bin/bash
# Instala el bot de SimpleX que usa el panel para los avisos (servicio simplex-bot; en macOS, LaunchAgent org.asb-panel.simplex-bot).
# Descarga simplex-chat (versión fijada) de las releases oficiales de GitHub y comprueba su SHA-256
# antes de usarlo. La API del bot escucha solo en 127.0.0.1:5225; el panel se conecta ahí.
# Uso: scripts/instalar-simplex-bot.sh   (con tu usuario normal; pide sudo para crear el servicio)
set -euo pipefail

VERSION=v7.1.5
# SHA-256 de cada binario de la release (sin arrays asociativos: el bash de macOS es la 3.2).
sha_for() {
  case "$1" in
    ubuntu-22_04-x86_64)  echo 85a7ef602f208206103d8c072adb37b575ecc68b42fe68dad8c97afc3e510bf5 ;;
    ubuntu-24_04-x86_64)  echo c390d77490a8233ef7ddd83c755258df5b2f8b91e80da77847f70a74dc39e26d ;;
    ubuntu-22_04-aarch64) echo 6e1fc12fbfd819e05de872fe29472f6be6553c4ee7ee223e4a1ed8bedf5038a0 ;;
    ubuntu-24_04-aarch64) echo 508ea0c8f98eaa3b44fcc3250e085909d4ba46655f040404cac637f29d238365 ;;
    macos-aarch64)        echo 6fcb69b2769f34ae7dc70ded468a307c7969a1f556fafcc0736df003f47067f0 ;;
    macos-x86-64)         echo 8b8179cc99cc8aed3cf3fe98fbb1775c6f5fdb95d3d1b1ff1d60862faaeb9e84 ;;
  esac
}
. "$(cd "$(dirname "$0")" && pwd)/lib-sistema.sh"
[ "$(id -u)" -ne 0 ] || { echo "Ejecútalo con tu usuario normal, no como root."; exit 1; }
command -v curl >/dev/null || { echo "Falta curl: $(pkg_hint curl)"; exit 1; }
ME="$(id -un)"
DIR="${SIMPLEX_DIR:-$HOME/simplex-bot}"
BIN="$DIR/bin/simplex-chat"
DATA="$DIR/data"

ARCH="$(uname -m)"; [ "$ARCH" = "arm64" ] && ARCH=aarch64
if es_mac; then
  [ "$ARCH" = aarch64 ] && ASSET=macos-aarch64 || ASSET=macos-x86-64
else
  # En un subshell: /etc/os-release define su propia variable VERSION y no debe pisar la de arriba.
  OS_ID="$(. /etc/os-release; echo "${ID:-}")"
  MAJOR="$(. /etc/os-release; echo "${VERSION_ID%%.*}")"
  # Ubuntu 24.04+ y Debian 13+ usan el binario de 24.04; versiones anteriores, el de 22.04.
  case "$OS_ID" in
    debian) [ "${MAJOR:-0}" -ge 13 ] 2>/dev/null && DIST=ubuntu-24_04 || DIST=ubuntu-22_04 ;;
    *)      [ "${MAJOR:-0}" -ge 24 ] 2>/dev/null && DIST=ubuntu-24_04 || DIST=ubuntu-22_04 ;;
  esac
  ASSET="$DIST-$ARCH"
fi
SHA="$(sha_for "$ASSET")"
[ -n "$SHA" ] || { echo "No hay binario de simplex-chat para $ASSET"; exit 1; }

mkdir -p "$DIR/bin" "$DATA"; chmod 700 "$DIR" "$DATA"
if ! sha256_ok "$SHA" "$BIN"; then
  echo "Descargando simplex-chat $VERSION ($ASSET)…"
  curl -fL --proto '=https' -o "$BIN.new" "https://github.com/simplex-chat/simplex-chat/releases/download/$VERSION/simplex-chat-$ASSET"
  sha256_ok "$SHA" "$BIN.new" || { rm -f "$BIN.new"; echo "La huella no coincide: no se instala."; exit 1; }
  chmod 755 "$BIN.new"; mv "$BIN.new" "$BIN"
  if es_mac; then codesign -v "$BIN" 2>/dev/null || codesign --force --sign - "$BIN"; fi
fi
"$BIN" -v | head -1

if es_mac; then
  [[ "$DIR" != *" "* ]] || { echo "La carpeta no puede llevar espacios en macOS: $DIR"; exit 1; }
  svc_write_plist simplex-bot "$DATA" 10 "" "$BIN" -d "$DATA/bot" -p 5225 --create-bot-display-name "ASB Panel" --smp-proxy always
else
sudo tee /etc/systemd/system/simplex-bot.service >/dev/null <<EOF
[Unit]
Description=Bot de SimpleX para los avisos del panel ASB
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
User=$ME
WorkingDirectory=$DATA
ExecStart=$BIN -d $DATA/bot -p 5225 --create-bot-display-name "ASB Panel" --smp-proxy always
StandardInput=null
Restart=always
RestartSec=10
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=$DIR
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
fi
svc_start simplex-bot
sleep 5
if port_open 5225; then
  echo "Bot en marcha en 127.0.0.1:5225. Vincula tu móvil en el panel: página «Avisos»."
else
  echo "El bot aún arranca; mira: $(svc_logs_cmd simplex-bot)"
fi
