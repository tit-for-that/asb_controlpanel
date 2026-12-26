#!/bin/bash
# Crea (o renueva) la autoridad propia del panel y el certificado HTTPS para la IP local del equipo.
#   tls/ca.crt      autoridad: la que instalas en el Mac / móvil (pública)
#   tls/ca.key      su clave privada: no sale de este equipo (600)
#   tls/server.*    certificado y clave del panel
# La autoridad solo puede firmar certificados para la red privada del equipo (192.168.0.0/16, 10.0.0.0/8 o
# 172.16.0.0/12), 127.x.x.x, "localhost" y los nombres que elijas al crearla (nameConstraints): aunque alguien
# robara ca.key, no le serviría para suplantar otras webs en tus equipos.
#
# Uso: tls/generar-certs.sh [--nueva-autoridad] [IP|NOMBRE]...
#   Sin argumentos: la primera IP privada del equipo. Renovar: volver a ejecutarlo (la autoridad se conserva).
#   Varias IPs y nombres (p. ej. 192.168.1.50 asb.casa): el certificado vale para todos.
#   Un nombre (asb.casa) o una red privada que la autoridad actual no permite necesita --nueva-autoridad:
#   crea otra (la anterior queda en ca.*.old) y hay que volver a instalarla en tus equipos.
# Códigos de salida: 0 bien · 1 error · 2 argumentos no válidos · 3 la autoridad actual no permite algún nombre o red.
set -euo pipefail
# --- idioma ---
# Idioma de los mensajes (es/en): --lang en|es (o --lang=en), si no ATOMIC_LANG=en|es, si no español (no mira LC_ALL ni
# LANG: su salida la leen el panel o deploy/update.py y sin ATOMIC_LANG debe seguir igual). Los demás argumentos no cambian.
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
case "$L" in en|es) ;; *) L=es ;; esac   # sin el entorno: lo ejecuta el panel o su actualizador y lee la salida
export ATOMIC_LANG="$L"
_t() { if [ "$L" = en ] && [ $# -ge 2 ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
msg() { _t "$@"; printf '\n'; }
# --- fin idioma ---
cd "$(dirname "$0")"
umask 077

# En macOS: ifconfig y OpenSSL 3 de Homebrew (el openssl del sistema es LibreSSL). Se puede fijar con OPENSSL=…
all_ips() { if [ "$(uname -s)" = Darwin ]; then ifconfig | awk '/inet /{print $2}'; else ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1; fi; }
private_ips() { all_ips | grep -E '^(192\.168\.|10\.|172\.(1[6-9]|2[0-9]|3[01])\.)' | grep -v '^172\.17\.' || true; }
if [ -z "${OPENSSL:-}" ]; then
  OPENSSL=openssl
  for p in /opt/homebrew/opt/openssl@3/bin/openssl /usr/local/opt/openssl@3/bin/openssl; do [ "$(uname -s)" = Darwin ] && [ -x "$p" ] && OPENSSL="$p" && break; done
fi
openssl() { command "$OPENSSL" "$@"; }  # «command»: no se llama a sí misma

NEW_CA=0
ARGS=()
for a in "$@"; do
  case "$a" in
    --nueva-autoridad) NEW_CA=1 ;;
    -*) msg "Opción desconocida: $a" "Unknown option: $a"; exit 2 ;;
    *) ARGS+=("$a") ;;
  esac
done
if [ ${#ARGS[@]} -eq 0 ]; then
  first="$(private_ips | head -1)"
  [ -n "$first" ] || { msg "No encuentro una IP privada (192.168.x.x, 10.x.x.x o 172.16-31.x.x). Pásala como argumento." "No private IP found (192.168.x.x, 10.x.x.x or 172.16-31.x.x). Pass it as an argument."; exit 1; }
  ARGS=("$first")
fi

# Red privada (formato de nameConstraints: dirección/máscara) de una IP; vacío si no es privada.
net_of() {
  case "$1" in
    192.168.*) echo "192.168.0.0/255.255.0.0" ;;
    10.*)      echo "10.0.0.0/255.0.0.0" ;;
    172.1[6-9].*|172.2[0-9].*|172.3[01].*) echo "172.16.0.0/255.240.0.0" ;;
    127.*)     echo "127.0.0.0/255.0.0.0" ;;
    *) echo "" ;;
  esac
}
valid_ip() {
  [[ "$1" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || return 1
  local o; for o in "${BASH_REMATCH[@]:1}"; do [ "$((10#$o))" -le 255 ] || return 1; done
}
# Nombre DNS: letras, números y guiones, al menos dos partes (asb.casa), sin comodines. Se guarda en minúsculas.
valid_name() {
  [ ${#1} -le 253 ] && [[ "$1" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] && [[ ! "$1" =~ ^[0-9.]+$ ]]
}

IPS=() NAMES=() NETS=()
add_net() { local n; for n in "${NETS[@]+"${NETS[@]}"}"; do [ "$n" = "$1" ] && return; done; NETS+=("$1"); }
for a in "${ARGS[@]}"; do
  if valid_ip "$a"; then
    net="$(net_of "$a")"
    [ -n "$net" ] || { msg "$a no es una IP privada (192.168.x.x, 10.x.x.x, 172.16-31.x.x o 127.x.x.x)" "$a is not a private IP (192.168.x.x, 10.x.x.x, 172.16-31.x.x or 127.x.x.x)"; exit 2; }
    case " ${IPS[*]+"${IPS[*]}"} " in *" $a "*) ;; *) IPS+=("$a") ;; esac
    [ "$net" = "127.0.0.0/255.0.0.0" ] || add_net "$net"
  else
    n="$(printf '%s' "$a" | tr 'A-Z' 'a-z')"; n="${n%.}"
    [ "$n" = localhost ] && continue
    valid_name "$n" || { msg "Nombre no válido: $a (usa algo como asb.casa: letras, números, guiones y al menos un punto)" "Invalid name: $a (use something like asb.home: letters, digits, hyphens and at least one dot)"; exit 2; }
    case " ${NAMES[*]+"${NAMES[*]}"} " in *" $n "*) ;; *) NAMES+=("$n") ;; esac
  fi
done
[ ${#IPS[@]} -gt 0 ] || [ ${#NAMES[@]} -gt 0 ] || { msg "Indica al menos una IP o un nombre" "Give at least one IP or name"; exit 2; }

# ¿Permite la autoridad actual todo lo pedido? (redes por IP:red/máscara; nombres por DNS:nombre o un dominio padre)
missing=()
if [ -f ca.key ] && [ -f ca.crt ]; then
  CA_TEXT="$(openssl x509 -in ca.crt -noout -text)"
  CA_DNS="$(printf '%s\n' "$CA_TEXT" | grep -oE 'DNS:[^ ,]+' | cut -d: -f2 || true)"
  for net in "${NETS[@]+"${NETS[@]}"}"; do
    printf '%s\n' "$CA_TEXT" | grep -qF "IP:$net" || missing+=("$(_t red network) ${net%%/*}")
  done
  for n in "${NAMES[@]+"${NAMES[@]}"}"; do
    ok=0
    while IFS= read -r d; do [ -n "$d" ] && { [ "$n" = "$d" ] || [[ "$n" == *".$d" ]]; } && ok=1; done <<< "$CA_DNS"
    [ $ok = 1 ] || missing+=("$n")
  done
fi
if [ ${#missing[@]} -gt 0 ] && [ $NEW_CA = 0 ]; then
  msg "La autoridad actual no permite: ${missing[*]}. Para eso hay que crear otra (--nueva-autoridad) y volver a instalarla en tus equipos." "The current authority does not allow: ${missing[*]}. For that a new one has to be created (--nueva-autoridad) and installed again on your devices."
  exit 3
fi

# Autoridad nueva: se crea aparte y solo sustituye a la actual cuando el certificado del panel ya está firmado y verificado.
CA_CRT=ca.crt CA_KEY=ca.key
if [ $NEW_CA = 1 ] || [ ! -f ca.key ] || [ ! -f ca.crt ]; then
  CA_CRT=ca.crt.new CA_KEY=ca.key.new
  [ ${#NETS[@]} -gt 0 ] || NETS=("$(net_of "$(private_ips | head -1)")")
  NC="nameConstraints=critical"
  for net in "${NETS[@]}"; do [ -n "$net" ] && NC+=",permitted;IP:$net"; done
  NC+=",permitted;IP:127.0.0.0/255.0.0.0,permitted;DNS:localhost"
  for n in "${NAMES[@]+"${NAMES[@]}"}"; do NC+=",permitted;DNS:$n"; done
  openssl ecparam -name prime256v1 -genkey -noout -out "$CA_KEY"
  openssl req -x509 -new -key "$CA_KEY" -sha256 -days 3650 -out "$CA_CRT" -subj "/O=Atomic Market/CN=Autoridad local de Atomic Market" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "$NC"
fi

SAN=""
for ip in "${IPS[@]+"${IPS[@]}"}"; do SAN+="IP:$ip,"; done
case ",$SAN" in *",IP:127.0.0.1,"*) ;; *) SAN+="IP:127.0.0.1," ;; esac
SAN+="DNS:localhost"
for n in "${NAMES[@]+"${NAMES[@]}"}"; do SAN+=",DNS:$n"; done
CN="${IPS[0]:-${NAMES[0]}}"

openssl ecparam -name prime256v1 -genkey -noout -out server.key.new
openssl req -new -key server.key.new -subj "/O=Atomic Market/CN=$CN" -out server.csr
cat > server.ext <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=$SAN
EOF
# 825 días: el máximo que aceptan macOS/iOS para certificados de una autoridad instalada a mano.
openssl x509 -req -in server.csr -CA "$CA_CRT" -CAkey "$CA_KEY" -CAcreateserial -days 825 -sha256 -extfile server.ext -out server.crt.new
openssl verify -CAfile "$CA_CRT" server.crt.new >/dev/null
rm -f server.csr server.ext ca.crt.srl ca.crt.new.srl

# Copia de lo anterior (*.old) y cambio de golpe
if [ "$CA_CRT" = ca.crt.new ]; then
  if [ -f ca.key ]; then mv -f ca.key ca.key.old; mv -f ca.crt ca.crt.old; msg "Autoridad anterior guardada en ca.crt.old / ca.key.old." "Previous authority saved in ca.crt.old / ca.key.old."; fi
  mv ca.key.new ca.key && mv ca.crt.new ca.crt
  msg "Autoridad nueva creada: instálala en tus equipos." "New authority created: install it on your devices."
fi
[ -f server.crt ] && cp -p server.crt server.crt.old && cp -p server.key server.key.old
mv server.key.new server.key && mv server.crt.new server.crt
chmod 600 ca.key server.key; chmod 644 ca.crt server.crt
[ -f ca.key.old ] && chmod 600 ca.key.old; [ -f server.key.old ] && chmod 600 server.key.old
true

for h in "${IPS[@]+"${IPS[@]}"}" "${NAMES[@]+"${NAMES[@]}"}"; do msg "Certificado para https://$h:${PANEL_TLS_PORT:-8443}" "Certificate for https://$h:${PANEL_TLS_PORT:-8443}"; done
END="$(openssl x509 -in server.crt -noout -enddate | cut -d= -f2)" || true
msg "Válido hasta $END" "Valid until $END"
msg "Huella SHA-256 de la autoridad (compárala al instalarla):" "SHA-256 fingerprint of the authority (compare it when installing it):"
openssl x509 -in ca.crt -noout -fingerprint -sha256 | cut -d= -f2
