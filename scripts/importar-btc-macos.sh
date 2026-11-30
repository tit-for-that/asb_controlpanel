#!/bin/bash
# Importa en Bitcoin Core una dirección bc1q minada en el panel ASB, a partir de su key.json.
#
#   ./importar-btc-macos.sh [ruta/key.json] [nombre_cartera]
#
# - Si bitcoind (o Bitcoin-Qt con server=1) está en marcha y hay bitcoin-cli, puede importarla
#   directamente: crea la cartera si no existe, importa la clave, la comprueba y le pone etiqueta.
# - Si no, muestra los comandos exactos (con el checksum ya calculado) para la consola de Bitcoin-Qt.
#
# Variables opcionales:
#   BITCOIN_CLI=/ruta/bitcoin-cli     si no está en el PATH
#   BITCOIN_CLI_ARGS="-datadir=..."   argumentos extra para bitcoin-cli (datadir, rpcport, testnet…)
#   TIMESTAMP=1764374400              rescanear desde esa fecha (segundos Unix); por defecto "now"
#
# La clave nunca se pasa en la línea de comandos de bitcoin-cli (se envía por stdin), así no
# aparece en la lista de procesos. Compatible con el bash 3.2 que trae macOS.

set -u

KEY_FILE="${1:-key.json}"
WALLET="${2:-vanity}"
TS="${TIMESTAMP:-now}"

rojo() { printf '\033[31m%s\033[0m\n' "$*"; }
verde() { printf '\033[32m%s\033[0m\n' "$*"; }
negrita() { printf '\033[1m%s\033[0m\n' "$*"; }
fallo() { rojo "Error: $*" >&2; exit 1; }

[ -f "$KEY_FILE" ] || fallo "no encuentro $KEY_FILE (pásame la ruta: $0 /ruta/key.json)"

# --- Leer key.json -------------------------------------------------------------------------------
leer_campo() {  # $1 = campo
  local v=""
  if command -v plutil >/dev/null 2>&1; then
    v=$(plutil -extract "$1" raw -o - "$KEY_FILE" 2>/dev/null) || v=""
  fi
  if [ -z "$v" ]; then  # respaldo sin plutil (macOS antiguo / Linux)
    v=$(tr -d '\n' < "$KEY_FILE" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p")
  fi
  printf '%s' "$v"
}

ADDRESS=$(leer_campo address)
WIF=$(leer_campo wif)

case "$ADDRESS" in bc1q*) ;; *) fallo "la dirección de $KEY_FILE no es bc1q… ($ADDRESS)";; esac
case "$WIF" in K*|L*) ;; *) fallo "la clave WIF de $KEY_FILE no tiene el formato esperado (K…/L…)";; esac
[ ${#WIF} -eq 52 ] || fallo "la clave WIF debería tener 52 caracteres y tiene ${#WIF}"
[[ "$WALLET" =~ ^[A-Za-z0-9_.-]+$ ]] || fallo "nombre de cartera no válido: usa letras, números, _ . -"
[[ "$TS" == now || "$TS" =~ ^[0-9]+$ ]] || fallo "TIMESTAMP debe ser \"now\" o segundos Unix"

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

DESC="wpkh($WIF)"
CHECKSUM=$(desc_checksum "$DESC") || fallo "no pude calcular el checksum"
if [ "$TS" = now ]; then TSJSON='"now"'; else TSJSON="$TS"; fi
IMPORT_JSON="[{\"desc\":\"$DESC#$CHECKSUM\",\"timestamp\":$TSJSON,\"label\":\"$WALLET\"}]"

negrita "Dirección: $ADDRESS"
echo "Cartera:   $WALLET"
echo

# --- Buscar bitcoin-cli y ver si el nodo responde -----------------------------------------------
CLI="${BITCOIN_CLI:-}"
if [ -z "$CLI" ]; then
  for p in "$(command -v bitcoin-cli 2>/dev/null)" /opt/homebrew/bin/bitcoin-cli /usr/local/bin/bitcoin-cli \
           "$HOME"/bitcoin-*/bin/bitcoin-cli /Applications/bitcoin-*/bin/bitcoin-cli; do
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
  echo "walletpassphrase \"TU_CONTRASEÑA\" 300"
  echo
  echo "3) Importa la clave (ya lleva el checksum correcto, cópiala entera):"
  echo
  echo "importdescriptors '$IMPORT_JSON'"
  echo
  echo "4) Comprueba (debe salir \"ismine\": true) y pon la etiqueta (devuelve null, es normal):"
  echo
  echo "getaddressinfo \"$ADDRESS\""
  echo "setlabel \"$ADDRESS\" \"$WALLET\""
  echo
  rojo "Esto muestra tu clave privada en pantalla: cuando termines, cierra esta ventana o ejecuta 'clear'."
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
printf '¿Importar la clave directamente en la cartera "%s"? [s/N] ' "$WALLET"
read -r resp
case "$resp" in s|S|si|SI|sí|Sí) ;; *) echo; mostrar_comandos; exit 0;; esac

# Comprobar con el propio nodo que el checksum es correcto (la clave va por stdin).
CK_NODO=$(printf '%s\n' "$DESC" | cli -stdin getdescriptorinfo 2>&1 | sed -n 's/.*"checksum"[^"]*"\([a-z0-9]*\)".*/\1/p')
[ "$CK_NODO" = "$CHECKSUM" ] || fallo "el nodo calcula otro checksum ($CK_NODO frente a $CHECKSUM); no importo nada"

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

# ¿Ya la tiene?
if cli "${W[@]}" getaddressinfo "$ADDRESS" 2>/dev/null | grep -q '"ismine": true'; then
  verde "La cartera \"$WALLET\" ya tiene esta dirección: no hace falta importar nada."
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
  out=$(printf '%s\n%s\n' "$pass1" 60 | cli "${W[@]}" -stdin walletpassphrase 2>&1) || fallo "no se pudo desbloquear: $out"
fi
unset pass1

RES=$(printf '%s\n' "$IMPORT_JSON" | cli "${W[@]}" -stdin importdescriptors 2>&1)
[ $CIFRADA -eq 1 ] && cli "${W[@]}" walletlock >/dev/null 2>&1
if ! echo "$RES" | grep -q '"success": true'; then
  rojo "La importación ha fallado:"
  echo "$RES" | grep -v "$WIF"
  exit 1
fi

if cli "${W[@]}" getaddressinfo "$ADDRESS" | grep -q '"ismine": true'; then
  cli "${W[@]}" setlabel "$ADDRESS" "$WALLET" >/dev/null 2>&1
  verde "Hecho: $ADDRESS está en la cartera \"$WALLET\" (ismine: true) con la etiqueta \"$WALLET\"."
  echo "Haz una copia: Archivo → Copia de seguridad de la cartera (o: bitcoin-cli -rpcwallet=$WALLET backupwallet ~/$WALLET-backup.dat)."
else
  fallo "importdescriptors dijo success pero la dirección no aparece como propia; revísalo en la consola"
fi
