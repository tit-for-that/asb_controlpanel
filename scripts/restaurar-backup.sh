#!/bin/bash
# Restaura un backup descargado desde el panel (Configuración → Panel → Backups).
#
# Uso:  scripts/restaurar-backup.sh atomicmarket-backup-….tar.bz2
#       (o una copia cifrada del NAS, atomicmarket-backup-….tar.bz2.enc: pide la contraseña de las copias)
#
# En un equipo con el panel y el ASB ya instalados (install.sh). Hace esto:
#   1. comprueba el archivo (suma sha256 de cada pieza) y enseña de dónde es;
#   2. para el panel, el ASB y el bot de SimpleX;
#   3. mueve lo que hubiera a ~/restaurar-anterior-FECHA/ (no borra nada) y pone el backup en su sitio;
#   4. vuelve a arrancar los servicios.
# Si el backup viene de otro equipo o de otra carpeta, ajusta la carpeta de datos en config.toml.
# Variables opcionales: PANEL_APP, ASB_HOME, ASB_SERVICE, WALLETS_DIR, SIMPLEX_DIR.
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
. "$REPO/scripts/lib-sistema.sh"

say()  { printf '\n\033[1m%s\033[0m\n' "$(_t "$@")"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$(_t "$@")"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$(_t "$@")"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$(_t "$@")"; exit 1; }

[ "$(id -u)" -ne 0 ] || die "Ejecútalo con tu usuario normal, no como root." "Run it with your normal user, not as root."
[ $# -eq 1 ] && [ -f "$1" ] || die "Uso: $0 atomicmarket-backup-….tar.bz2 (o asb-backup-… de versiones anteriores)" "Usage: $0 atomicmarket-backup-….tar.bz2 (or asb-backup-… from earlier versions)"
FILE="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
ASB_SERVICE="${ASB_SERVICE:-asb}"

# Dónde está cada cosa en ESTE equipo: lo que diga el servicio del panel o los valores por defecto.
env_of_panel() {  # valor de una variable de entorno del servicio del panel
  if es_mac; then
    /usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:$1" "$(svc_plist asb-panel)" 2>/dev/null || true
  else
    systemctl show asb-panel -p Environment --value 2>/dev/null | tr ' ' '\n' | sed -n "s/^$1=//p" | head -1
  fi
}
if [ -z "${PANEL_APP:-}" ]; then
  if es_mac; then PANEL_APP="$(/usr/libexec/PlistBuddy -c 'Print :WorkingDirectory' "$(svc_plist asb-panel)" 2>/dev/null || true)"
  else PANEL_APP="$(systemctl show asb-panel -p WorkingDirectory --value 2>/dev/null || true)"; fi
  PANEL_APP="${PANEL_APP:-$REPO/panel}"
fi
ASB_HOME="${ASB_HOME:-$(env_of_panel ASB_HOME)}"; ASB_HOME="${ASB_HOME:-$HOME/asb}"
WALLETS_DIR="${WALLETS_DIR:-$(env_of_panel WALLETS_DIR)}"; WALLETS_DIR="${WALLETS_DIR:-$HOME/wallets}"
SIMPLEX_DIR="${SIMPLEX_DIR:-$HOME/simplex-bot}"
AUTH=""
if es_mac; then
  AUTH="$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments' "$(svc_plist "$ASB_SERVICE")" 2>/dev/null | awk 'f{print $1; exit} /--rpc-auth-file/{f=1}' || true)"
else
  AUTH="$(systemctl show "$ASB_SERVICE" -p ExecStart --value 2>/dev/null | grep -o -- '--rpc-auth-file [^ ;]*' | cut -d' ' -f2 || true)"
fi
AUTH="${AUTH:-$ASB_HOME/rpc-auth}"
CONFIG="${ASB_CONFIG_FILE:-$(env_of_panel ASB_CONFIG_FILE)}"; CONFIG="${CONFIG:-$ASB_HOME/config.toml}"
PY=python3; [ -x "$PANEL_APP/.venv/bin/python" ] && PY="$PANEL_APP/.venv/bin/python"
[ -f "$PANEL_APP/backup.py" ] || PANEL_APP_CODE="$REPO/panel"
CODE="${PANEL_APP_CODE:-$PANEL_APP}"

# Copia cifrada (copia en el NAS, .tar.bz2.enc): se descifra antes con la contraseña de las copias en una carpeta
# privada de tu usuario, que se borra al terminar.
if "$PY" -I "$CODE/backup.py" cifrado "$FILE"; then
  say "Copia cifrada (del NAS)" "Encrypted backup (from the NAS)"
  DEC="$(mktemp -d "$HOME/.restaurar-descifrado.XXXXXX")"; chmod 700 "$DEC"
  trap 'rm -rf "$DEC"' EXIT
  "$PY" -I "$CODE/backup.py" descifrar "$FILE" "$DEC/backup.tar.bz2" || die "No se pudo descifrar" "Could not decrypt it"
  ok "Descifrada" "Decrypted"
  FILE="$DEC/backup.tar.bz2"
fi
say "Backup" "Backup"
"$PY" -I "$CODE/backup.py" ver "$FILE" || die "No se puede leer el backup" "The backup cannot be read"
if [ "$L" = en ]; then cat <<EOF

  It will be restored on this machine:
    ASB            $ASB_HOME   (config: $CONFIG · RPC verifier: $AUTH)
    Panel          $PANEL_APP
    Wallets        $WALLETS_DIR
    SimpleX        $SIMPLEX_DIR
  Whatever is there now is moved to ~/restaurar-anterior-FECHA/ (nothing is deleted).
EOF
else cat <<EOF

  Se va a restaurar en este equipo:
    ASB            $ASB_HOME   (config: $CONFIG · verificador RPC: $AUTH)
    Panel          $PANEL_APP
    Carteras       $WALLETS_DIR
    SimpleX        $SIMPLEX_DIR
  Lo que haya ahora se mueve a ~/restaurar-anterior-FECHA/ (no se borra nada).
EOF
fi
read -r -p "  $(_t '¿Seguir? Escribe «restaurar»' 'Continue? Type “restaurar”'): " R
[ "$R" = "restaurar" ] || die "Cancelado" "Cancelled"

say "Parando servicios" "Stopping services"
STOPPED=""
for s in asb-panel "$ASB_SERVICE" simplex-bot; do
  svc_exists "$s" || continue
  if es_mac; then launchctl bootout "gui/$(id -u)/$(svc_label "$s")" 2>/dev/null || true
  else sudo systemctl stop "$s"; fi
  STOPPED="$STOPPED $s"; ok "$s parado" "$s stopped"
done
[ -n "$STOPPED" ] || warn "No hay servicios instalados: restauro los archivos y luego ejecuta install.sh" "No services installed: the files are restored, then run install.sh"

say "Restaurando" "Restoring"
PREV="$HOME/restaurar-anterior-$(date +%Y%m%d-%H%M%S)"
if "$PY" -I "$CODE/backup.py" restaurar "$FILE" --asb-home "$ASB_HOME" --auth-file "$AUTH" --config "$CONFIG" --panel "$PANEL_APP" \
     --wallets "$WALLETS_DIR" --simplex "$SIMPLEX_DIR" --anterior "$PREV"; then
  ok "Lo anterior está en $PREV" "The previous files are in $PREV"
else
  RC=$?
  if [ "$RC" -eq 2 ]; then
    die "No se pudo revertir la restauración. Los servicios siguen parados. Revisa las copias indicadas arriba." "The restore could not be reverted. The services are still stopped. Check the copies listed above."
  fi
  warn "La restauración no terminó. Se han revertido los cambios." "The restore did not finish. The changes have been reverted."
  for s in $STOPPED; do svc_start "$s" || true; done
  die "No se ha completado" "It did not complete"
fi

say "Arrancando servicios" "Starting services"
for s in simplex-bot "$ASB_SERVICE" asb-panel; do
  case " $STOPPED " in *" $s "*) svc_start "$s" && ok "$s en marcha" "$s running" || warn "$s no arrancó: $(svc_logs_cmd "$s")" "$s did not start: $(svc_logs_cmd "$s")" ;; esac
done
if [ "$L" = en ]; then cat <<EOF

  Done. Check in the panel that the ASB starts, that the wallets have their balance and that the .onion is the usual one.
  If the backup came from another machine, stop the ASB on the original one: both at once with the same keys
  would clash (same Peer ID and same .onion).
EOF
else cat <<EOF

  Listo. Comprueba en el panel que el ASB arranca, que las wallets tienen su saldo y que el .onion es el de siempre.
  Si el backup venía de otro equipo, para el ASB del equipo original: los dos a la vez con las mismas claves
  se pisarían (mismo Peer ID y mismo .onion).
EOF
fi
