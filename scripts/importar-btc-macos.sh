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
ARG="${1:-}"
WALLET="${2:-vanity}"

rojo() { printf '\033[31m%s\033[0m\n' "$(_t "$@")"; }
verde() { printf '\033[32m%s\033[0m\n' "$(_t "$@")"; }
negrita() { printf '\033[1m%s\033[0m\n' "$(_t "$@")"; }
fallo() { rojo "Error: $(_t "$@")" >&2; exit 1; }

[[ "$WALLET" =~ ^[A-Za-z0-9_.-]+$ ]] || fallo "nombre de cartera no válido: usa letras, números, _ . -" "invalid wallet name: use letters, digits, _ . -"
[[ "${TIMESTAMP:-}" == "" || "${TIMESTAMP:-}" == now || "${TIMESTAMP:-}" =~ ^[0-9]+$ ]] || fallo "TIMESTAMP debe ser \"now\" o segundos Unix" "TIMESTAMP must be \"now\" or Unix seconds"

# --- Qué key.json importar ------------------------------------------------------------------------
if [ -z "$ARG" ]; then
  if [ -d "$HERE/wallets/btc" ]; then ARG="$HERE"
  elif [ -f key.json ]; then ARG=key.json
  else fallo "dime qué importar: $0 /ruta/key.json  (o la carpeta del backup / de las carteras)" "tell me what to import: $0 /path/key.json  (or the backup / wallets folder)"; fi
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
  fallo "no encuentro $ARG" "$ARG not found"
fi
[ ${#KEYS[@]} -gt 0 ] || fallo "no hay ningún key.json en $ARG" "there is no key.json in $ARG"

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
  case "$a" in bc1q*) ;; *) fallo "la dirección de $kf no es bc1q… ($a)" "the address in $kf is not bc1q… ($a)";; esac
  case "$w" in K*|L*) ;; *) fallo "la clave WIF de $kf no tiene el formato esperado (K…/L…)" "the WIF key in $kf does not have the expected format (K…/L…)";; esac
  [ ${#w} -eq 52 ] || fallo "la clave WIF de $kf debería tener 52 caracteres y tiene ${#w}" "the WIF key in $kf should have 52 characters and has ${#w}"
  info="$(dirname "$kf")/info.json"
  label=""; created=""
  if [ -f "$info" ]; then label=$(campo "$info" label); created=$(campo "$info" created); fi
  label=$(printf '%s' "${label:-$WALLET}" | tr -cd 'A-Za-z0-9 _.-' | cut -c1-40); label="${label:-$WALLET}"
  ts="${TIMESTAMP:-}"
  if [ -z "$ts" ]; then
    if [[ "$created" =~ ^[0-9]+$ ]]; then ts=$(( created - 86400 )); else ts=now; fi  # un día antes de minarla, por si acaso
  fi
  if [ "$ts" = now ]; then tsj='"now"'; else tsj="$ts"; fi
  d="wpkh($w)"; ck=$(desc_checksum "$d") || fallo "no pude calcular el checksum de $kf" "could not compute the checksum of $kf"
  ADDRS+=("$a"); LABELS+=("$label"); DESCS+=("$d"); CKS+=("$ck")
  ENTRIES="$ENTRIES${ENTRIES:+,}{\"desc\":\"$d#$ck\",\"timestamp\":$tsj,\"label\":\"$label\"}"
done
IMPORT_JSON="[$ENTRIES]"
unset w

negrita "Direcciones a importar en la cartera \"$WALLET\":" "Addresses to import into the wallet \"$WALLET\":"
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
  negrita "Comandos para la consola de Bitcoin-Qt (Ventana → Consola)" "Commands for the Bitcoin-Qt console (Window → Console)"
  msg "1) Crea antes la cartera: Archivo → Crear cartera → nombre \"$WALLET\", ✅ Cartera en blanco" "1) First create the wallet: File → Create wallet → name \"$WALLET\", ✅ Blank wallet"
  msg "   (✅ Cifrar cartera, recomendado). Luego elígela en el desplegable de arriba de la consola." "   (✅ Encrypt wallet, recommended). Then pick it in the drop-down at the top of the console."
  echo
  msg "2) Solo si la cifraste, desbloquéala (cambia la contraseña):" "2) Only if you encrypted it, unlock it (change the passphrase):"
  echo
  msg "walletpassphrase \"TU_CONTRASEÑA\" 600" "walletpassphrase \"YOUR_PASSPHRASE\" 600"
  echo
  msg "3) Importa las claves (ya llevan el checksum correcto; copia la línea entera):" "3) Import the keys (they already carry the right checksum; copy the whole line):"
  echo
  echo "importdescriptors '$IMPORT_JSON'"
  echo
  msg "4) Comprueba cada una (debe salir \"ismine\": true):" "4) Check each one (it must say \"ismine\": true):"
  echo
  for a in "${ADDRS[@]}"; do echo "getaddressinfo \"$a\""; done
  echo
  msg "La revisión de la cadena empieza en la fecha en que se minó cada dirección: puede tardar un rato." "The chain rescan starts at the date each address was mined: it can take a while."
  rojo "Esto muestra tus claves privadas en pantalla: cuando termines, cierra esta ventana o ejecuta 'clear'." "This shows your private keys on screen: when you are done, close this window or run 'clear'."
}

if [ $NODO -eq 0 ]; then
  if [ -z "$CLI" ]; then
    msg "(No he encontrado bitcoin-cli: te doy los comandos para pegarlos en Bitcoin-Qt.)" "(bitcoin-cli not found: here are the commands to paste into Bitcoin-Qt.)"
  else
    msg "(bitcoin-cli está en $CLI, pero el nodo no responde. Si usas Bitcoin-Qt, añade" "(bitcoin-cli is at $CLI, but the node does not respond. If you use Bitcoin-Qt, add"
    msg " server=1 a ~/Library/Application Support/Bitcoin/bitcoin.conf, reinícialo y vuelve a" " server=1 to ~/Library/Application Support/Bitcoin/bitcoin.conf, restart it and run"
    msg " ejecutar este script para importar directamente. Mientras tanto, a mano:)" " this script again to import directly. Meanwhile, by hand:)"
  fi
  echo
  mostrar_comandos
  exit 0
fi

# --- Importación directa ------------------------------------------------------------------------
verde "Nodo Bitcoin en marcha ($CLI)." "Bitcoin node running ($CLI)."
printf "$(_t '¿Importar %d clave(s) directamente en la cartera "%s"? [s/N] ' 'Import %d key(s) directly into the wallet "%s"? [y/N] ')" "${#ADDRS[@]}" "$WALLET"
read -r resp
case "$resp" in s|S|si|SI|sí|Sí|y|Y|yes|YES|Yes) ;; *) echo; mostrar_comandos; exit 0;; esac

# Comprobar con el propio nodo que cada checksum es correcto (la clave va por stdin).
for i in "${!DESCS[@]}"; do
  ck=$(printf '%s\n' "${DESCS[$i]}" | cli -stdin getdescriptorinfo 2>&1 | sed -n 's/.*"checksum"[^"]*"\([a-z0-9]*\)".*/\1/p')
  [ "$ck" = "${CKS[$i]}" ] || fallo "el nodo calcula otro checksum para ${ADDRS[$i]} ($ck frente a ${CKS[$i]}); no importo nada" "the node computes a different checksum for ${ADDRS[$i]} ($ck instead of ${CKS[$i]}); nothing is imported"
done

# Cargar o crear la cartera
if ! cli listwallets | grep -q "\"$WALLET\""; then
  if cli loadwallet "$WALLET" >/dev/null 2>&1; then
    msg "Cartera \"$WALLET\" cargada." "Wallet \"$WALLET\" loaded."
  else
    msg "La cartera \"$WALLET\" no existe: la creo en blanco." "The wallet \"$WALLET\" does not exist: creating it blank."
    _t 'Contraseña para cifrarla (Intro = sin cifrar, no recomendado): ' 'Passphrase to encrypt it (Enter = unencrypted, not recommended): '
    read -rs pass1; echo
    if [ -n "$pass1" ]; then
      _t 'Repite la contraseña: ' 'Repeat the passphrase: '; read -rs pass2; echo
      [ "$pass1" = "$pass2" ] || fallo "las contraseñas no coinciden" "the passphrases do not match"
      out=$(printf '%s\n%s\n%s\n%s\n' "wallet_name=$WALLET" "blank=true" "passphrase=$pass1" "load_on_startup=true" \
            | cli -named -stdin createwallet 2>&1) || fallo "no pude crear la cartera: $out" "could not create the wallet: $out"
    else
      out=$(cli -named createwallet "wallet_name=$WALLET" blank=true load_on_startup=true 2>&1) \
            || fallo "no pude crear la cartera: $out" "could not create the wallet: $out"
    fi
    unset pass2
    verde "Cartera \"$WALLET\" creada." "Wallet \"$WALLET\" created."
  fi
fi

W=(-rpcwallet="$WALLET")

# ¿Ya las tiene todas?
FALTAN=0
for a in "${ADDRS[@]}"; do
  cli "${W[@]}" getaddressinfo "$a" 2>/dev/null | grep -q '"ismine": true' || FALTAN=$((FALTAN + 1))
done
if [ $FALTAN -eq 0 ]; then
  verde "La cartera \"$WALLET\" ya tiene todas estas direcciones: no hace falta importar nada." "The wallet \"$WALLET\" already has all these addresses: nothing to import."
  exit 0
fi

INFO=$(cli "${W[@]}" getwalletinfo 2>&1) || fallo "no pude leer la cartera: $INFO" "could not read the wallet: $INFO"
echo "$INFO" | grep -q '"private_keys_enabled": false' && fallo "la cartera \"$WALLET\" tiene las claves privadas desactivadas (solo vigilar). Usa otro nombre." "the wallet \"$WALLET\" has private keys disabled (watch-only). Use another name."

CIFRADA=0
if echo "$INFO" | grep -q '"unlocked_until"'; then
  CIFRADA=1
  if [ -z "${pass1:-}" ]; then
    _t 'La cartera está cifrada. Contraseña: ' 'The wallet is encrypted. Passphrase: '; read -rs pass1; echo
  fi
  out=$(printf '%s\n%s\n' "$pass1" 3600 | cli "${W[@]}" -stdin walletpassphrase 2>&1) || fallo "no se pudo desbloquear: $out" "could not unlock it: $out"
fi
unset pass1

msg "Importando y revisando la cadena desde la fecha de cada dirección (puede tardar unos minutos)…" "Importing and rescanning the chain from the date of each address (it can take a few minutes)…"
RES=$(printf '%s\n' "$IMPORT_JSON" | cli "${W[@]}" -stdin importdescriptors 2>&1)
[ $CIFRADA -eq 1 ] && cli "${W[@]}" walletlock >/dev/null 2>&1
if [ "$(echo "$RES" | grep -c '"success": true')" -ne ${#ADDRS[@]} ]; then
  rojo "La importación no ha ido bien del todo:" "The import did not go entirely well:"
  echo "$RES" | grep -v -e 'wpkh(' -e '"desc"'
  exit 1
fi

MAL=0
for i in "${!ADDRS[@]}"; do
  if cli "${W[@]}" getaddressinfo "${ADDRS[$i]}" | grep -q '"ismine": true'; then
    cli "${W[@]}" setlabel "${ADDRS[$i]}" "${LABELS[$i]}" >/dev/null 2>&1
    verde "  ✓ ${ADDRS[$i]} (${LABELS[$i]})"
  else
    rojo "  ✗ ${ADDRS[$i]}: no aparece como propia" "  ✗ ${ADDRS[$i]}: does not show as ours"; MAL=1
  fi
done
[ $MAL -eq 0 ] || fallo "alguna dirección no se importó; revísalo en la consola" "some address was not imported; check it in the console"
BAL=$(cli "${W[@]}" getbalances 2>/dev/null | tr -d '\n ' | sed -n 's/.*"mine":{"trusted":\([0-9.]*\).*/\1/p')
verde "Hecho: ${#ADDRS[@]} dirección(es) en la cartera \"$WALLET\"${BAL:+ · saldo confirmado $BAL BTC}." "Done: ${#ADDRS[@]} address(es) in the wallet \"$WALLET\"${BAL:+ · confirmed balance $BAL BTC}."
msg "Haz una copia: Archivo → Copia de seguridad de la cartera (o: bitcoin-cli -rpcwallet=$WALLET backupwallet ~/$WALLET-backup.dat)." "Make a backup: File → Backup wallet (or: bitcoin-cli -rpcwallet=$WALLET backupwallet ~/$WALLET-backup.dat)."
