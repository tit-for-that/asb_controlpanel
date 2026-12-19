#!/bin/bash
# Instala y configura el ASB de eigenwallet sin el asistente interactivo de la terminal:
#   1. descarga asb y asb-controller de https://github.com/eigenwallet/core/releases
#   2. verifica su firma GPG con las claves del proyecto (incluidas en scripts/eigenwallet-release-keys.asc)
#   3. hace las mismas preguntas que el asistente del ASB y escribe config.toml
#   4. genera la contraseña de asb-controller (RPC) y su verificador rpc-auth
#   5. crea el servicio «asb» (systemd en Linux, LaunchAgent org.asb-panel.asb en macOS), lo arranca y espera a que responda
# Uso: scripts/instalar-asb.sh   (con tu usuario normal; pide sudo para instalar binarios y el servicio)
# Variables opcionales: ASB_VERSION (p. ej. 5.0.6; por defecto la última estable), ASB_HOME (~/asb),
#   PANEL_APP (carpeta panel/: ahí deja rpc-password para el panel), ASB_SERVICE (asb), ASB_RPC_PORT (9944)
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
HERE="$(cd "$(dirname "$0")" && pwd)"
KEYS="$HERE/eigenwallet-release-keys.asc"
# Huellas de las claves principales con las que eigenwallet firma sus releases (utils/gpg_keys en su repositorio).
TRUSTED_FPRS="0518460FEBEC1DA14A155A7B44AE6F0B166AAD5A F3A70F0F9619F35650C6DE3A4B49B809A2BBF47B"
REPO_API="https://api.github.com/repos/eigenwallet/core/releases"
ME="$(id -un)"
ASB_SERVICE="${ASB_SERVICE:-asb}"
ASB_RPC_PORT="${ASB_RPC_PORT:-9944}"
BIN_DIR="${ASB_BIN_DIR:-/usr/local/bin}"

say()  { printf '\n\033[1m%s\033[0m\n' "$(_t "$@")"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$(_t "$@")"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$(_t "$@")"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$(_t "$@")"; exit 1; }
ask()  { local q def a; q="$(_t "$1" "$2")"; def="${3:-}"; read -r -p "  $q${def:+ [$def]}: " a; echo "${a:-$def}"; }
yes()  { local a; read -r -p "  $(_t "$1" "$2") $(_t '[s/N]' '[y/N]'): " a; [[ "$a" =~ ^[sSyY] ]]; }
yesd() { local a; read -r -p "  $(_t "$1" "$2") $(_t '[S/n]' '[Y/n]'): " a; [[ ! "$a" =~ ^[nN] ]]; }
. "$HERE/lib-sistema.sh"

[ "$(id -u)" -ne 0 ] || die "Ejecútalo con tu usuario normal, no como root." "Run it with your normal user, not as root."
for c in curl gpg tar python3 sudo; do command -v "$c" >/dev/null || die "Falta «${c}» ($(pkg_hint curl gnupg python))" "Missing: ${c} ($(pkg_hint curl gnupg python))"; done
case "$(uname -m)" in x86_64) ARCH=x86_64 ;; aarch64|arm64) ARCH=aarch64 ;; *) die "Arquitectura no soportada: $(uname -m)" "Unsupported architecture: $(uname -m)" ;; esac
PLAT=Linux; es_mac && PLAT=Darwin   # nombre del sistema en los archivos de las releases de eigenwallet

if svc_exists "$ASB_SERVICE"; then
  warn "Ya existe el servicio «${ASB_SERVICE}»." "The service ${ASB_SERVICE} already exists."
  yes "¿Seguir de todas formas (solo para actualizar binarios o rehacer la configuración)?" "Continue anyway (only to update the binaries or redo the configuration)?" || exit 0
fi

# ------------------------------------------------------------------------------------------------ 1. descarga
say "ASB · 1/5 · Descarga" "ASB · 1/5 · Download"
VERSION="${ASB_VERSION:-$(curl -fsSL "$REPO_API?per_page=20" | python3 -c '
import json, sys
rels = [r for r in json.load(sys.stdin) if not r["prerelease"] and not r["draft"] and r["tag_name"][:1].isdigit()]
key = lambda t: tuple(int(x) for x in t.split(".") if x.isdigit())
print(max((r["tag_name"] for r in rels), key=key))')}"
[[ "$VERSION" =~ ^[0-9][0-9A-Za-z.\-]*$ ]] || die "Versión no válida: $VERSION" "Invalid version: $VERSION"
ok "Versión $VERSION" "Version $VERSION"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
for t in asb asb-controller; do
  for ext in tar tar.asc; do
    f="${t}_${VERSION}_${PLAT}_${ARCH}.$ext"
    curl -fsSL --proto '=https' -o "$TMP/$f" "https://github.com/eigenwallet/core/releases/download/$VERSION/$f" || die "No se pudo descargar $f" "Could not download $f"
  done
done
ok "Descargados asb y asb-controller" "Downloaded asb and asb-controller"

# ------------------------------------------------------------------------------------------------ 2. firma
say "ASB · 2/5 · Firma GPG" "ASB · 2/5 · GPG signature"
export GNUPGHOME="$TMP/gnupg"; mkdir -m 700 "$GNUPGHOME"
gpg -q --import "$KEYS" 2>/dev/null
for t in asb asb-controller; do
  f="$TMP/${t}_${VERSION}_${PLAT}_${ARCH}.tar"
  # VALIDSIG <huella de la subclave> ... <huella de la clave principal>: se exige una de las principales fijadas.
  primary="$(gpg --status-fd 1 --verify "$f.asc" "$f" 2>/dev/null | awk '$2=="VALIDSIG"{print $NF}')"
  [ -n "$primary" ] && [[ " $TRUSTED_FPRS " == *" $primary "* ]] || die "Firma NO válida para $t: no se instala nada" "INVALID signature for $t: nothing is installed"
  ok "$t: firma válida de eigenwallet (${primary:0:4} … ${primary: -4})" "$t: valid eigenwallet signature (${primary:0:4} … ${primary: -4})"
  tar -xf "$f" -C "$TMP" "$t"
done
unset GNUPGHOME

# ------------------------------------------------------------------------------------------------ 3. configuración
say "ASB · 3/5 · Configuración" "ASB · 3/5 · Configuration"
if yes "¿Red de PRUEBAS (Bitcoin testnet + Monero stagenet, monedas sin valor)? (No = red real, mainnet)" "TEST network (Bitcoin testnet + Monero stagenet, worthless coins)? (No = real network, mainnet)"; then
  NET=testnet; DEF_PORT=9839; warn "Red de pruebas: nada de lo que hagas tiene valor real" "Test network: nothing you do has real value"
else
  NET=mainnet; DEF_PORT=9939; warn "Red REAL (mainnet): el ASB moverá BTC y XMR de verdad" "REAL network (mainnet): the ASB will move real BTC and XMR"
fi
# install.sh del panel ya preguntó la carpeta y la pasa en ASB_HOME (con ASB_HOME_FIXED=1).
[ -n "${ASB_HOME_FIXED:-}" ] || ASB_HOME="$(ask "Carpeta del ASB" "ASB folder" "${ASB_HOME:-$HOME/asb}")"
ASB_HOME="${ASB_HOME:-$HOME/asb}"; ASB_HOME="${ASB_HOME/#\~/$HOME}"
CONFIG="$ASB_HOME/config.toml"
if [ -f "$CONFIG" ] && ! yes "Ya existe $CONFIG. ¿Reemplazarlo (se guarda copia .bak)?" "$CONFIG already exists. Replace it (a .bak copy is kept)?"; then
  KEEP_CONFIG=1
else
  KEEP_CONFIG=0
  LISTEN_PORT="$(ask "Puerto P2P en el que escucha el ASB" "P2P port the ASB listens on" "$DEF_PORT")"
  msg "  Bitcoin: el ASB necesita servidores Electrum." "  Bitcoin: the ASB needs Electrum servers."
  ELECTRUM=""
  if ! yesd "¿Usar los servidores públicos por defecto?" "Use the default public servers?"; then
    ELECTRUM="$(ask "URLs de tus Electrum, separadas por comas (p. ej. tcp://minodo.lan:50001)" "URLs of your Electrum servers, comma-separated (e.g. tcp://mynode.lan:50001)" "")"
  fi
  msg "  Monero: puede usar el «pool» de nodos públicos o tu propio nodo." "  Monero: it can use the pool of public nodes or your own node."
  XMR_URL=""; XMR_TRUSTED=false
  if yes "¿Usar tu propio nodo Monero?" "Use your own Monero node?"; then
    XMR_URL="$(ask "URL del nodo (p. ej. http://usuario:contraseña@minodo.lan:18089)" "Node URL (e.g. http://user:password@mynode.lan:18089)" "")"
    yes "¿Es un nodo tuyo de confianza (trusted_daemon)?" "Is it a node of yours that you trust (trusted_daemon)?" && XMR_TRUSTED=true
  fi
  ONION=true; yesd "¿Crear servicio oculto de Tor (.onion)? Recomendado: no hace falta abrir puertos" "Create a Tor hidden service (.onion)? Recommended: no ports need to be opened" || ONION=false
  MIN_BUY="$(ask "Compra mínima por swap (BTC)" "Minimum purchase per swap (BTC)" "0.002")"
  MAX_BUY="$(ask "Compra máxima por swap (BTC)" "Maximum purchase per swap (BTC)" "0.02")"
  SPREAD="$(ask "Margen sobre el precio de mercado (0.02 = 2 %)" "Spread over the market price (0.02 = 2 %)" "0.02")"
  RDV=true; yesd "¿Anunciarte en los puntos de encuentro (rendezvous) por defecto para que te encuentren?" "Announce yourself at the default rendezvous points so you can be found?" || RDV=false
  msg "  El proyecto se mantiene con donaciones; puedes donar una parte de cada swap (sin transacción extra)." "  The project lives on donations; you can donate a share of each swap (no extra transaction)."
  TIP=0; yes "¿Activar la propina a los desarrolladores?" "Enable the developer tip?" && TIP="$(ask "Porcentaje (0.01 = 1 %)" "Percentage (0.01 = 1 %)" "0.01")"
fi

# ------------------------------------------------------------------------------------------------ 4. instalación
say "ASB · 4/5 · Instalación" "ASB · 4/5 · Installation"
es_mac && sudo mkdir -p "$BIN_DIR"   # en los Mac con Apple Silicon /usr/local/bin puede no existir
sudo install -m 755 "$TMP/asb" "$BIN_DIR/asb"
sudo install -m 755 "$TMP/asb-controller" "$BIN_DIR/asb-controller"
if es_mac; then  # Apple Silicon no ejecuta binarios sin firma de código; si no la traen, firma local (ad hoc)
  for t in asb asb-controller; do codesign -v "$BIN_DIR/$t" 2>/dev/null || sudo codesign --force --sign - "$BIN_DIR/$t"; done
fi
ok "asb y asb-controller en $BIN_DIR ($($BIN_DIR/asb --version 2>/dev/null | head -1))" "asb and asb-controller in $BIN_DIR ($($BIN_DIR/asb --version 2>/dev/null | head -1))"
mkdir -p "$ASB_HOME/data"; chmod 700 "$ASB_HOME" "$ASB_HOME/data"

if [ "$KEEP_CONFIG" = 0 ]; then
  [ -f "$CONFIG" ] && cp -p "$CONFIG" "$CONFIG.bak-$(date +%Y%m%d-%H%M%S)"
  NET="$NET" DATA="$ASB_HOME/data/" LISTEN_PORT="$LISTEN_PORT" ELECTRUM="$ELECTRUM" XMR_URL="$XMR_URL" XMR_TRUSTED="$XMR_TRUSTED" \
  ONION="$ONION" MIN_BUY="$MIN_BUY" MAX_BUY="$MAX_BUY" SPREAD="$SPREAD" RDV="$RDV" TIP="$TIP" \
  python3 - "$CONFIG" <<'PY'
import json, os, sys
from decimal import Decimal, InvalidOperation
e = os.environ
main = e["NET"] == "mainnet"
t = lambda es, en: en if e.get("ATOMIC_LANG") == "en" else es  # noqa: E731  (idioma de los mensajes)
# Valores por defecto del propio ASB (swap-env/src/defaults.rs de eigenwallet).
RENDEZVOUS = [
    "/dns4/discovery.eigenwallet.org/tcp/443/wss/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw",
    "/onion3/3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd:8888/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw",
    "/dns4/rendezvous.atomicworld.fun/tcp/443/wss/p2p/12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD",
    "/onion3/m2iuwp3fvdlqtlqqaz3egrzjl5uehmdhjgmzhznvjoudljl2xzjaomyd:8890/p2p/12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD",
    "/dns4/dht.stealthswap.ninja/tcp/443/wss/p2p/12D3KooWGjcxdpsEWspGGwkQJ9BRJQjtBQFsLk36zJxrXSBPQWov",
    "/onion3/m6rboz5lv4wxldgybgox4pr4s6xci3h2exi5nogxaox762xji2gokuad:8891/p2p/12D3KooWGjcxdpsEWspGGwkQJ9BRJQjtBQFsLk36zJxrXSBPQWov",
    "/dns4/discovery2.eigenwallet.org/tcp/443/wss/p2p/12D3KooWA6cnqJpVnreBVnoro8midDL9Lpzmg8oJPoAGi7YYaamE",
    "/onion3/av2jauifny7dgpvzhsnhra3cwivf6ofaefxvwhhuh5y7hsolabehhaad:8888/p2p/12D3KooWA6cnqJpVnreBVnoro8midDL9Lpzmg8oJPoAGi7YYaamE",
]
ELECTRUM_MAIN = ["tcp://electrum.eigenwallet.org:22293", "ssl://electrum.blockstream.info:50002", "ssl://bitcoin.stackwallet.com:50002",
                 "tcp://bitcoin.lu.ke:50001", "ssl://btc-electrum.cakewallet.com:50002", "tcp://bitcoin.aranguren.org:50001",
                 "ssl://bitcoin.mullvad.net:5010", "tcp://electrs.cakewallet.com:50001", "ssl://blockstream.info:700",
                 "ssl://electrum.diynodes.com:50022", "ssl://electrum.acinq.co:50002"]
ELECTRUM_TEST = ["ssl://blackie.c3-soft.com:57006", "ssl://electrum.blockstream.info:60002", "ssl://blockstream.info:993",
                 "tcp://testnet.aranguren.org:51001"]

def num(v):  # siempre con punto decimal: el ASB lee estos campos como números reales
    t = format(v, "f")
    return t if "." in t else t + ".0"


def dec(name, lo, hi):
    try:
        v = Decimal(e[name].replace(",", "."))
    except InvalidOperation:
        sys.exit(t(f"Valor no válido para {name}: {e[name]}", f"Invalid value for {name}: {e[name]}"))
    if not lo <= v <= hi:
        sys.exit(t(f"{name} fuera de rango ({lo}–{hi}): {v}", f"{name} out of range ({lo}–{hi}): {v}"))
    return v

min_buy, max_buy = dec("MIN_BUY", Decimal("0.0001"), Decimal("100")), dec("MAX_BUY", Decimal("0.0001"), Decimal("100"))
if min_buy > max_buy:
    sys.exit(t("La compra mínima no puede ser mayor que la máxima", "The minimum purchase cannot be larger than the maximum"))
spread, tip = dec("SPREAD", Decimal(0), Decimal(1)), dec("TIP", Decimal(0), Decimal(1))
port = int(e["LISTEN_PORT"])
assert 1 <= port <= 65535, t("Puerto no válido", "Invalid port")
electrum = [u.strip() for u in e["ELECTRUM"].split(",") if u.strip()] or (ELECTRUM_MAIN if main else ELECTRUM_TEST)
for u in electrum:
    if not u.startswith(("tcp://", "ssl://")):
        sys.exit(t(f"URL de Electrum no válida (tcp:// o ssl://): {u}", f"Invalid Electrum URL (tcp:// or ssl://): {u}"))
xmr = e["XMR_URL"].strip()
if xmr and not xmr.startswith(("http://", "https://")):
    sys.exit(t("La URL del nodo Monero debe empezar por http:// o https://", "The Monero node URL must start with http:// or https://"))
q = json.dumps  # cadenas y listas TOML compatibles con JSON (comillas dobles y escapes básicos)
lines = [
    "[data]", f"dir = {q(e['DATA'])}", "",
    "[network]", f"listen = {q(['/ip4/0.0.0.0/tcp/%d' % port])}",
    f"rendezvous_point = {q(RENDEZVOUS if e['RDV'] == 'true' else [])}", "external_addresses = []", "",
    "[bitcoin]", f"electrum_rpc_urls = {q(electrum)}", "target_block = 1",
    f"network = {q('Mainnet' if main else 'Testnet')}", "",
    "[monero]", *( [f"daemon_url = {q(xmr)}"] if xmr else [] ),
    f"network = {q('Mainnet' if main else 'Stagenet')}", f"trusted_daemon = {e['XMR_TRUSTED'] if xmr else 'false'}", "",
    "[tor]", f"register_hidden_service = {e['ONION']}", "hidden_service_num_intro_points = 5", "",
    "[maker]", f"min_buy_btc = {num(min_buy)}", f"max_buy_btc = {num(max_buy)}", f"ask_spread = {num(spread)}",
    f"developer_tip = {num(tip)}", "",
]
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write("\n".join(lines))
PY
  ok "config.toml escrito ($NET)" "config.toml written ($NET)"
else
  ok "Se conserva el config.toml actual" "The current config.toml is kept"
  grep -qE '^network *= *"(Testnet|Stagenet)"' "$CONFIG" && NET=testnet || NET=mainnet
fi
NETFLAG=""; [ "$NET" = testnet ] && NETFLAG="--testnet"
$BIN_DIR/asb $NETFLAG --config "$CONFIG" config >/dev/null 2>"$TMP/config.err" || { cat "$TMP/config.err"; die "El ASB rechaza la configuración" "The ASB rejects the configuration"; }
ok "El ASB acepta la configuración" "The ASB accepts the configuration"
# Contraseña de asb-controller: aleatoria y fuerte (las reglas del ASB: ≥16, mayúscula, minúscula, número y símbolo).
AUTH="$ASB_HOME/rpc-auth"
PWFILE="${PANEL_APP:+$PANEL_APP/rpc-password}"; PWFILE="${PWFILE:-$ASB_HOME/rpc-password}"
if [ -s "$AUTH" ] && [ -s "$PWFILE" ] && ! yes "Ya hay contraseña de asb-controller. ¿Generar otra?" "There is already an asb-controller password. Generate a new one?"; then
  ok "Se conserva la contraseña de asb-controller" "The asb-controller password is kept"
else
  python3 - "$AUTH" "$PWFILE" <<'PY'
import hashlib, hmac, os, secrets, string, sys
alphabet = string.ascii_letters + string.digits + "!#%+-.:=?@^_~"
while True:
    pw = "".join(secrets.choice(alphabet) for _ in range(28))
    if all(any(c in s for c in pw) for s in (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!#%+-.:=?@^_~")):
        break
salt = secrets.token_hex(16)  # igual que swap-env/src/rpc_auth.rs: HMAC-SHA256 con la sal (texto hex) como clave
verifier = f"{salt}:{hmac.new(salt.encode(), pw.encode(), hashlib.sha256).hexdigest()}"
for path, data in ((sys.argv[1], verifier), (sys.argv[2], pw)):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data + "\n")
PY
  ok "Contraseña de asb-controller generada y guardada en $PWFILE (solo tu usuario puede leerla)" "asb-controller password generated and saved in $PWFILE (only your user can read it)"
fi

# ------------------------------------------------------------------------------------------------ 5. servicio
say "ASB · 5/5 · Servicio «${ASB_SERVICE}»" "ASB · 5/5 · Service ${ASB_SERVICE}"
if es_mac; then
  for v in "$ASB_HOME" "$BIN_DIR"; do [[ "$v" != *" "* ]] || die "Las rutas no pueden llevar espacios en macOS: $v" "Paths cannot contain spaces on macOS: $v"; done
  # shellcheck disable=SC2086
  svc_write_plist "$ASB_SERVICE" "$ASB_HOME" 10 "" \
    "$BIN_DIR/asb" $NETFLAG --config "$CONFIG" start --rpc-bind-host 127.0.0.1 --rpc-bind-port "$ASB_RPC_PORT" --rpc-auth-file "$AUTH"
else
sudo tee "/etc/systemd/system/$ASB_SERVICE.service" >/dev/null <<EOF
[Unit]
Description=eigenwallet ASB ($NET)
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
User=$ME
WorkingDirectory=$ASB_HOME
ExecStart=$BIN_DIR/asb $NETFLAG --config $CONFIG start --rpc-bind-host 127.0.0.1 --rpc-bind-port $ASB_RPC_PORT --rpc-auth-file $AUTH
Restart=always
RestartSec=10
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
fi
svc_start "$ASB_SERVICE"
msg "  Arrancando (la primera vez crea la seed, las wallets y la .onion; puede tardar unos minutos)…" "  Starting (the first time it creates the seed, the wallets and the .onion; it can take a few minutes)…"
HDR="$TMP/hdr"; (umask 077; printf 'Authorization: Bearer %s\n' "$(cat "$PWFILE")" > "$HDR")
PEER=""
for i in $(seq 1 90); do
  PEER="$(curl -s -H @"$HDR" -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"peer_id","params":{}}' \
    "http://127.0.0.1:$ASB_RPC_PORT" 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["peer_id"])' 2>/dev/null || true)"
  [ -n "$PEER" ] && break
  svc_is_active "$ASB_SERVICE" || { svc_logs "$ASB_SERVICE" 30; die "El ASB se ha parado" "The ASB has stopped"; }
  sleep 4
done
if [ -n "$PEER" ]; then
  ok "ASB en marcha. Peer ID: $PEER" "ASB running. Peer ID: $PEER"
else
  warn "El ASB sigue arrancando (el RPC aún no responde). Mira: $(svc_logs_cmd "$ASB_SERVICE")" "The ASB is still starting (the RPC does not respond yet). See: $(svc_logs_cmd "$ASB_SERVICE")"
fi
echo
msg "  IMPORTANTE: la seed del ASB está en $ASB_HOME/data/seed.pem. Haz copia de seguridad de $ASB_HOME/data en un sitio seguro." "  IMPORTANT: the ASB seed is in $ASB_HOME/data/seed.pem. Back up $ASB_HOME/data somewhere safe."
