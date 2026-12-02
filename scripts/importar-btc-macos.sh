#!/bin/bash
# Importa en Bitcoin Core (Bitcoin-Qt o bitcoind) las direcciones bc1q minadas en el panel ASB.
#
#   ./importar-btc-macos.sh [ruta] [nombre_cartera]
#
# ruta puede ser:
#   - nada: si el script está dentro de un backup descomprimido del panel (asb-backup/), importa
#     TODAS las direcciones BTC minadas del backup (wallets/btc/*/key.json);
#   - un key.json suelto;
#   - una carpeta (el backup, la colección ~/wallets o ~/wallets/btc): todas las que haya dentro.
# nombre_cartera: la cartera de Bitcoin Core donde van (por defecto «vanity»; se crea si no existe).
#
# - Si bitcoind (o Bitcoin-Qt con server=1) está en marcha y hay bitcoin-cli, las importa directamente:
#   crea la cartera si hace falta, importa las claves, comprueba cada dirección y le pone su nombre.
# - Si no, muestra el comando exacto (con los checksums ya calculados) para la consola de Bitcoin-Qt.
# Cada dirección se revisa desde el día en que se minó (info.json): así aparecen los fondos que ya
# hubieran llegado, sin revisar la cadena entera.
#
# Variables opcionales:
#   BITCOIN_CLI=/ruta/bitcoin-cli     si no está en el PATH
#   BITCOIN_CLI_ARGS="-datadir=..."   argumentos extra para bitcoin-cli (datadir, rpcport, testnet…)
#   TIMESTAMP=1764374400              revisar desde esa fecha (segundos Unix) o "now"; por defecto, la de cada dirección
#
# Las claves nunca se pasan en la línea de comandos de bitcoin-cli (van por stdin), así no
# aparecen en la lista de procesos. Compatible con el bash 3.2 que trae macOS.

set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
ARG="${1:-}"
WALLET="${2:-vanity}"

rojo() { printf '\033[31m%s\033[0m\n' "$*"; }
verde() { printf '\033[32m%s\033[0m\n' "$*"; }
negrita() { printf '\033[1m%s\033[0m\n' "$*"; }
fallo() { rojo "Error: $*" >&2; exit 1; }

[[ "$WALLET" =~ ^[A-Za-z0-9_.-]+$ ]] || fallo "nombre de cartera no válido: usa letras, números, _ . -"
[[ "${TIMESTAMP:-}" == "" || "${TIMESTAMP:-}" == now || "${TIMESTAMP:-}" =~ ^[0-9]+$ ]] || fallo "TIMESTAMP debe ser \"now\" o segundos Unix"

# --- Qué key.json importar ------------------------------------------------------------------------
if [ -z "$ARG" ]; then
  if [ -d "$HERE/wallets/btc" ]; then ARG="$HERE"
  elif [ -f key.json ]; then ARG=key.json
  else fallo "dime qué importar: $0 /ruta/key.json  (o la carpeta del backup / de las carteras)"; fi
fi
KEYS=()
if [ -f "$ARG" ]; then
  KEYS=("$ARG")
elif [ -d "$ARG" ]; then
  BASE="$ARG"
  [ -d "$ARG/wallets/btc" ] && BASE="$ARG/wallets/btc"
  [ -d "$ARG/btc" ] && BASE="$ARG/btc"
  while IFS= read -r f; do KEYS+=("$f"); done < <(find "$BASE" -name key.json -not -path "*/.papelera/*" 2>/dev/null | sort)
else
  fallo "no encuentro $ARG"
fi
[ ${#KEYS[@]} -gt 0 ] || fallo "no hay ningún key.json en $ARG"

# --- Leer un campo de un JSON plano ----------------------------------------------------------------
campo() {  # $1 = archivo, $2 = campo
  local v=""
  if command -v plutil >/dev/null 2>&1; then
    v=$(plutil -extract "$2" raw -o - "$1" 2>/dev/null) || v=""
  fi
  if [ -z "$v" ]; then  # respaldo sin plutil (macOS antiguo / Linux)
    v=$(tr -d '\n' < "$1" | sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\"\{0,1\}\([^\",}]*\)\"\{0,1\}.*/\1/p")
  fi
  printf '%s' "$v"
}

# --- Checksum del descriptor (mismo algoritmo que Bitcoin Core, descriptor.cpp) ------------------
INPUT_CHARSET="0123456789()[],'/*abcdefgh@:\$%{}IJKLMNOPQRSTUVWXYZ&+-.;<=>?!^_|~ijklmnopqrstuvwxyzABCDEFGH\`#\"\\ "
CHECKSUM_CHARSET="qpzry9x8gf2tvdw0s3jn54khce6mua7l"
GEN=(0xf5dee51989 0xa9fdca3312 0x1bab10e32d 0x3706b1677a 0x644d626ffd)

polymod() {  # usa/actualiza la variable global c; $1 = valor de 5 bits
  local c0=$(( c >> 35 )) i
  c=$(( ((c & 0x7ffffffff) << 5) ^ $1 ))
  for i in 0 1 2 3 4; do
    if (( (c0 >> i) & 1 )); then c=$(( c ^ GEN[i] )); fi
  done
}

desc_checksum() {
  local s="$1" i ch pre pos cls=0 clscount=0 out="" j
  c=1
  for (( i = 0; i < ${#s}; i++ )); do
    ch="${s:i:1}"
    pre="${INPUT_CHARSET%%"$ch"*}"
    [ "$pre" = "$INPUT_CHARSET" ] && return 1
    pos=${#pre}
    polymod $(( pos & 31 ))
    cls=$(( cls * 3 + (pos >> 5) ))
    clscount=$(( clscount + 1 ))
    if [ $clscount -eq 3 ]; then polymod $cls; cls=0; clscount=0; fi
  done
  [ $clscount -gt 0 ] && polymod $cls
  for j in 1 2 3 4 5 6 7 8; do polymod 0; done
  c=$(( c ^ 1 ))
  for j in 0 1 2 3 4 5 6 7; do
    out="$out${CHECKSUM_CHARSET:$(( (c >> (5 * (7 - j))) & 31 )):1}"
  done
  printf '%s' "$out"
}

# --- Preparar cada clave --------------------------------------------------------------------------
ADDRS=(); LABELS=(); DESCS=(); CKS=(); ENTRIES=""
for kf in "${KEYS[@]}"; do
  a=$(campo "$kf" address); w=$(campo "$kf" wif)
  case "$a" in bc1q*) ;; *) fallo "la dirección de $kf no es bc1q… ($a)";; esac
  case "$w" in K*|L*) ;; *) fallo "la clave WIF de $kf no tiene el formato esperado (K…/L…)";; esac
  [ ${#w} -eq 52 ] || fallo "la clave WIF de $kf debería tener 52 caracteres y tiene ${#w}"
  info="$(dirname "$kf")/info.json"
  label=""; created=""
  if [ -f "$info" ]; then label=$(campo "$info" label); created=$(campo "$info" created); fi
  label=$(printf '%s' "${label:-$WALLET}" | tr -cd 'A-Za-z0-9 _.-' | cut -c1-40); label="${label:-$WALLET}"
  ts="${TIMESTAMP:-}"
  if [ -z "$ts" ]; then
    if [[ "$created" =~ ^[0-9]+$ ]]; then ts=$(( created - 86400 )); else ts=now; fi  # un día antes de minarla, por si acaso
  fi
  if [ "$ts" = now ]; then tsj='"now"'; else tsj="$ts"; fi
  d="wpkh($w)"; ck=$(desc_checksum "$d") || fallo "no pude calcular el checksum de $kf"
  ADDRS+=("$a"); LABELS+=("$label"); DESCS+=("$d"); CKS+=("$ck")
  ENTRIES="$ENTRIES${ENTRIES:+,}{\"desc\":\"$d#$ck\",\"timestamp\":$tsj,\"label\":\"$label\"}"
done
IMPORT_JSON="[$ENTRIES]"
unset w

negrita "Direcciones a importar en la cartera \"$WALLET\":"
for i in "${!ADDRS[@]}"; do echo "  ${ADDRS[$i]}  (${LABELS[$i]})"; done
echo

# --- Buscar bitcoin-cli y ver si el nodo responde -----------------------------------------------
CLI="${BITCOIN_CLI:-}"
if [ -z "$CLI" ]; then
  for p in "$(command -v bitcoin-cli 2>/dev/null)" /opt/homebrew/bin/bitcoin-cli /usr/local/bin/bitcoin-cli \
           "$HOME"/bitcoin-*/bin/bitcoin-cli /Applications/bitcoin-*/bin/bitcoin-cli \
           "/Applications/Bitcoin-Qt.app/Contents/MacOS/bitcoin-cli"; do
    if [ -n "$p" ] && [ -x "$p" ]; then CLI="$p"; break; fi
  done
fi
# shellcheck disable=SC2206
EXTRA=(${BITCOIN_CLI_ARGS:-})

cli() { "$CLI" ${EXTRA[@]+"${EXTRA[@]}"} "$@"; }

NODO=0
if [ -n "$CLI" ] && cli getblockchaininfo >/dev/null 2>&1; then NODO=1; fi

mostrar_comandos() {
  negrita "Comandos para la consola de Bitcoin-Qt (Ventana → Consola)"
  echo "1) Crea antes la cartera: Archivo → Crear cartera → nombre \"$WALLET\", ✅ Cartera en blanco"
  echo "   (✅ Cifrar cartera, recomendado). Luego elígela en el desplegable de arriba de la consola."
  echo
  echo "2) Solo si la cifraste, desbloquéala (cambia la contraseña):"
  echo
  echo "walletpassphrase \"TU_CONTRASEÑA\" 600"
  echo
  echo "3) Importa las claves (ya llevan el checksum correcto; copia la línea entera):"
  echo
  echo "importdescriptors '$IMPORT_JSON'"
  echo
  echo "4) Comprueba cada una (debe salir \"ismine\": true):"
  echo
  for a in "${ADDRS[@]}"; do echo "getaddressinfo \"$a\""; done
  echo
  echo "La revisión de la cadena empieza en la fecha en que se minó cada dirección: puede tardar un rato."
  rojo "Esto muestra tus claves privadas en pantalla: cuando termines, cierra esta ventana o ejecuta 'clear'."
}

if [ $NODO -eq 0 ]; then
  if [ -z "$CLI" ]; then
    echo "(No he encontrado bitcoin-cli: te doy los comandos para pegarlos en Bitcoin-Qt.)"
  else
    echo "(bitcoin-cli está en $CLI, pero el nodo no responde. Si usas Bitcoin-Qt, añade"
    echo " server=1 a ~/Library/Application Support/Bitcoin/bitcoin.conf, reinícialo y vuelve a"
    echo " ejecutar este script para importar directamente. Mientras tanto, a mano:)"
  fi
  echo
  mostrar_comandos
  exit 0
fi

# --- Importación directa ------------------------------------------------------------------------
verde "Nodo Bitcoin en marcha ($CLI)."
printf '¿Importar %d clave(s) directamente en la cartera "%s"? [s/N] ' "${#ADDRS[@]}" "$WALLET"
read -r resp
case "$resp" in s|S|si|SI|sí|Sí) ;; *) echo; mostrar_comandos; exit 0;; esac

# Comprobar con el propio nodo que cada checksum es correcto (la clave va por stdin).
for i in "${!DESCS[@]}"; do
  ck=$(printf '%s\n' "${DESCS[$i]}" | cli -stdin getdescriptorinfo 2>&1 | sed -n 's/.*"checksum"[^"]*"\([a-z0-9]*\)".*/\1/p')
  [ "$ck" = "${CKS[$i]}" ] || fallo "el nodo calcula otro checksum para ${ADDRS[$i]} ($ck frente a ${CKS[$i]}); no importo nada"
done

# Cargar o crear la cartera
if ! cli listwallets | grep -q "\"$WALLET\""; then
  if cli loadwallet "$WALLET" >/dev/null 2>&1; then
    echo "Cartera \"$WALLET\" cargada."
  else
    echo "La cartera \"$WALLET\" no existe: la creo en blanco."
    printf 'Contraseña para cifrarla (Intro = sin cifrar, no recomendado): '
    read -rs pass1; echo
    if [ -n "$pass1" ]; then
      printf 'Repite la contraseña: '; read -rs pass2; echo
      [ "$pass1" = "$pass2" ] || fallo "las contraseñas no coinciden"
      out=$(printf '%s\n%s\n%s\n%s\n' "wallet_name=$WALLET" "blank=true" "passphrase=$pass1" "load_on_startup=true" \
            | cli -named -stdin createwallet 2>&1) || fallo "no pude crear la cartera: $out"
    else
      out=$(cli -named createwallet "wallet_name=$WALLET" blank=true load_on_startup=true 2>&1) \
            || fallo "no pude crear la cartera: $out"
    fi
    unset pass2
    verde "Cartera \"$WALLET\" creada."
  fi
fi

W=(-rpcwallet="$WALLET")

# ¿Ya las tiene todas?
FALTAN=0
for a in "${ADDRS[@]}"; do
  cli "${W[@]}" getaddressinfo "$a" 2>/dev/null | grep -q '"ismine": true' || FALTAN=$((FALTAN + 1))
done
if [ $FALTAN -eq 0 ]; then
  verde "La cartera \"$WALLET\" ya tiene todas estas direcciones: no hace falta importar nada."
  exit 0
fi

INFO=$(cli "${W[@]}" getwalletinfo 2>&1) || fallo "no pude leer la cartera: $INFO"
echo "$INFO" | grep -q '"private_keys_enabled": false' && fallo "la cartera \"$WALLET\" tiene las claves privadas desactivadas (solo vigilar). Usa otro nombre."

CIFRADA=0
if echo "$INFO" | grep -q '"unlocked_until"'; then
  CIFRADA=1
  if [ -z "${pass1:-}" ]; then
    printf 'La cartera está cifrada. Contraseña: '; read -rs pass1; echo
  fi
  out=$(printf '%s\n%s\n' "$pass1" 3600 | cli "${W[@]}" -stdin walletpassphrase 2>&1) || fallo "no se pudo desbloquear: $out"
fi
unset pass1

echo "Importando y revisando la cadena desde la fecha de cada dirección (puede tardar unos minutos)…"
RES=$(printf '%s\n' "$IMPORT_JSON" | cli "${W[@]}" -stdin importdescriptors 2>&1)
[ $CIFRADA -eq 1 ] && cli "${W[@]}" walletlock >/dev/null 2>&1
if [ "$(echo "$RES" | grep -c '"success": true')" -ne ${#ADDRS[@]} ]; then
  rojo "La importación no ha ido bien del todo:"
  echo "$RES" | grep -v -e 'wpkh(' -e '"desc"'
  exit 1
fi

MAL=0
for i in "${!ADDRS[@]}"; do
  if cli "${W[@]}" getaddressinfo "${ADDRS[$i]}" | grep -q '"ismine": true'; then
    cli "${W[@]}" setlabel "${ADDRS[$i]}" "${LABELS[$i]}" >/dev/null 2>&1
    verde "  ✓ ${ADDRS[$i]} (${LABELS[$i]})"
  else
    rojo "  ✗ ${ADDRS[$i]}: no aparece como propia"; MAL=1
  fi
done
[ $MAL -eq 0 ] || fallo "alguna dirección no se importó; revísalo en la consola"
BAL=$(cli "${W[@]}" getbalances 2>/dev/null | tr -d '\n ' | sed -n 's/.*"mine":{"trusted":\([0-9.]*\).*/\1/p')
verde "Hecho: ${#ADDRS[@]} dirección(es) en la cartera \"$WALLET\"${BAL:+ · saldo confirmado $BAL BTC}."
echo "Haz una copia: Archivo → Copia de seguridad de la cartera (o: bitcoin-cli -rpcwallet=$WALLET backupwallet ~/$WALLET-backup.dat)."
