#!/bin/bash
# Instala monero-wallet-cli (paquete oficial «Monero CLI» de getmonero.org) en ~/monero-cli.
# El panel lo usa, sin conexión, para crear los archivos de wallet de las direcciones Monero minadas.
#
# Comprueba la firma GPG de hashes.txt con la clave de binaryFate (huella fijada abajo) y el SHA-256
# del archivo descargado antes de descomprimir nada. No necesita sudo (solo para instalar gpg/bzip2 si faltan).
# Linux (x86_64, aarch64) y macOS (Apple Silicon, Intel).
#
# Uso:  scripts/instalar-monero-cli.sh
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
DEST="${MONERO_CLI_DIR:-$HOME/monero-cli}"
HASHES_URL="https://www.getmonero.org/downloads/hashes.txt"
KEY_URL="https://raw.githubusercontent.com/monero-project/monero/master/utils/gpg_keys/binaryfate.asc"
KEY_FPR="81AC591FE9C4B65C5806AFC3F0AF4D462A0BDF92"  # binaryFate, firma los binarios oficiales de Monero
ok()   { printf '  \033[32m✓\033[0m %s\n' "$(_t "$@")"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$(_t "$@")"; exit 1; }
. "$(cd "$(dirname "$0")" && pwd)/lib-sistema.sh"

[ "$(id -u)" -ne 0 ] || die "No lo ejecutes como root: usa tu usuario normal." "Do not run it as root: use your normal user."
case "$OS-$(uname -m)" in
  Linux-x86_64) ARCH=linux-x64 ;;
  Linux-aarch64) ARCH=linux-armv8 ;;
  Darwin-arm64) ARCH=mac-armv8 ;;
  Darwin-x86_64) ARCH=mac-x64 ;;
  *) die "Sistema no soportado: $OS $(uname -m)" "Unsupported system: $OS $(uname -m)" ;;
esac
if es_mac; then
  for c in curl gpg tar bzip2; do command -v "$c" >/dev/null || die "Falta «${c}» (brew install gnupg)" "Missing: ${c} (brew install gnupg)"; done
else
  for c in curl gpg tar bzip2 sha256sum; do
    command -v "$c" >/dev/null || { sudo apt-get install -y curl gnupg tar bzip2 coreutils >/dev/null && break; }
  done
fi

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
export GNUPGHOME="$TMP/gnupg"; mkdir -m 700 "$GNUPGHOME"

curl -fsSL --max-time 60 "$KEY_URL" -o "$TMP/key.asc" || die "No se pudo descargar la clave de firma" "Could not download the signing key"
gpg --quiet --import "$TMP/key.asc" 2>/dev/null
curl -fsSL --max-time 60 "$HASHES_URL" -o "$TMP/hashes.txt" || die "No se pudo descargar hashes.txt" "Could not download hashes.txt"
# VALIDSIG ... <huella de la clave primaria> al final: no depende del idioma de gpg.
gpg --status-fd 1 --verify "$TMP/hashes.txt" 2>/dev/null | grep -q "^\[GNUPG:\] VALIDSIG .* $KEY_FPR\$" \
  || die "La firma de hashes.txt no es de binaryFate ($KEY_FPR). No se instala nada." "The hashes.txt signature is not from binaryFate ($KEY_FPR). Nothing is installed."
ok "hashes.txt firmado por binaryFate" "hashes.txt signed by binaryFate"

LINE="$(grep -E "^[0-9a-f]{64}  monero-$ARCH-v[0-9.]+\.tar\.bz2\$" "$TMP/hashes.txt" | head -1)"
[ -n "$LINE" ] || die "hashes.txt no trae el paquete monero-$ARCH" "hashes.txt does not list the monero-$ARCH package"
SUM="${LINE%% *}"; FILE="${LINE##* }"; VER="${FILE#monero-$ARCH-}"; VER="${VER%.tar.bz2}"
if [ -x "$DEST/monero-wallet-cli" ] && "$DEST/monero-wallet-cli" --version 2>/dev/null | grep -q "${VER#v}"; then
  ok "monero-wallet-cli $VER ya instalado en $DEST" "monero-wallet-cli $VER already installed in $DEST"; exit 0
fi

msg "  Descargando $FILE (unos 85 MB)…" "  Downloading $FILE (about 85 MB)…"
curl -fL --max-time 900 --progress-bar "https://downloads.getmonero.org/cli/$FILE" -o "$TMP/$FILE" || die "No se pudo descargar $FILE" "Could not download $FILE"
sha256_ok "$SUM" "$TMP/$FILE" || die "El SHA-256 de $FILE no coincide con hashes.txt. No se instala nada." "The SHA-256 of $FILE does not match hashes.txt. Nothing is installed."
ok "SHA-256 correcto" "SHA-256 correct"

mkdir -p "$TMP/x" && tar -xjf "$TMP/$FILE" -C "$TMP/x"
BIN="$(find "$TMP/x" -type f -name monero-wallet-cli | head -1)"
[ -n "$BIN" ] || die "El paquete no contiene monero-wallet-cli" "The package does not contain monero-wallet-cli"
rm -rf "$DEST.new" && mkdir -p "$DEST.new" && cp -a "$(dirname "$BIN")"/. "$DEST.new"/
rm -rf "$DEST" && mv "$DEST.new" "$DEST"
ok "monero-wallet-cli $VER instalado en $DEST" "monero-wallet-cli $VER installed in $DEST"
"$DEST/monero-wallet-cli" --version | head -1
