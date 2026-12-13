#!/bin/bash
# Restaura un backup descargado desde el panel (Configuración → Panel → Backups).
#
# Uso:  scripts/restaurar-backup.sh atomicmarket-backup-….tar.bz2
#
# En un equipo con el panel y el ASB ya instalados (install.sh). Hace esto:
#   1. comprueba el archivo (suma sha256 de cada pieza) y enseña de dónde es;
#   2. para el panel, el ASB y el bot de SimpleX;
#   3. mueve lo que hubiera a ~/restaurar-anterior-FECHA/ (no borra nada) y pone el backup en su sitio;
#   4. vuelve a arrancar los servicios.
# Si el backup viene de otro equipo o de otra carpeta, ajusta la carpeta de datos en config.toml.
# Variables opcionales: PANEL_APP, ASB_HOME, ASB_SERVICE, WALLETS_DIR, SIMPLEX_DIR.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
. "$REPO/scripts/lib-sistema.sh"

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$*"; exit 1; }

[ "$(id -u)" -ne 0 ] || die "Ejecútalo con tu usuario normal, no como root."
[ $# -eq 1 ] && [ -f "$1" ] || die "Uso: $0 atomicmarket-backup-….tar.bz2 (o asb-backup-… de versiones anteriores)"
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

say "Backup"
"$PY" -I "$CODE/backup.py" ver "$FILE" || die "No se puede leer el backup"
cat <<EOF

  Se va a restaurar en este equipo:
    ASB            $ASB_HOME   (config: $CONFIG · verificador RPC: $AUTH)
    Panel          $PANEL_APP
    Carteras       $WALLETS_DIR
    SimpleX        $SIMPLEX_DIR
  Lo que haya ahora se mueve a ~/restaurar-anterior-FECHA/ (no se borra nada).
EOF
read -r -p "  ¿Seguir? Escribe «restaurar»: " R
[ "$R" = "restaurar" ] || die "Cancelado"

say "Parando servicios"
STOPPED=""
for s in asb-panel "$ASB_SERVICE" simplex-bot; do
  svc_exists "$s" || continue
  if es_mac; then launchctl bootout "gui/$(id -u)/$(svc_label "$s")" 2>/dev/null || true
  else sudo systemctl stop "$s"; fi
  STOPPED="$STOPPED $s"; ok "$s parado"
done
[ -n "$STOPPED" ] || warn "No hay servicios instalados: restauro los archivos y luego ejecuta install.sh"

say "Restaurando"
PREV="$HOME/restaurar-anterior-$(date +%Y%m%d-%H%M%S)"
if "$PY" -I "$CODE/backup.py" restaurar "$FILE" --asb-home "$ASB_HOME" --auth-file "$AUTH" --config "$CONFIG" --panel "$PANEL_APP" \
     --wallets "$WALLETS_DIR" --simplex "$SIMPLEX_DIR" --anterior "$PREV"; then
  ok "Lo anterior está en $PREV"
else
  RC=$?
  if [ "$RC" -eq 2 ]; then
    die "No se pudo revertir la restauración. Los servicios siguen parados. Revisa las copias indicadas arriba."
  fi
  warn "La restauración no terminó. Se han revertido los cambios."
  for s in $STOPPED; do svc_start "$s" || true; done
  die "No se ha completado"
fi

say "Arrancando servicios"
for s in simplex-bot "$ASB_SERVICE" asb-panel; do
  case " $STOPPED " in *" $s "*) svc_start "$s" && ok "$s en marcha" || warn "$s no arrancó: $(svc_logs_cmd "$s")" ;; esac
done
cat <<EOF

  Listo. Comprueba en el panel que el ASB arranca, que las wallets tienen su saldo y que el .onion es el de siempre.
  Si el backup venía de otro equipo, para el ASB del equipo original: los dos a la vez con las mismas claves
  se pisarían (mismo Peer ID y mismo .onion).
EOF
