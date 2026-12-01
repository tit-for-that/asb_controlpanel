#!/bin/bash
# Crea (o renueva) la autoridad propia del panel y el certificado HTTPS para la IP local del equipo.
#   tls/ca.crt      autoridad: la que instalas en el Mac / móvil (pública)
#   tls/ca.key      su clave privada: no sale de este equipo (600)
#   tls/server.*    certificado y clave del panel
# La autoridad solo puede firmar certificados para la red privada del equipo (192.168.0.0/16, 10.0.0.0/8 o
# 172.16.0.0/12), 127.x.x.x y "localhost" (nameConstraints): aunque alguien robara ca.key, no le serviría
# para suplantar otras webs en tus equipos.
# Uso: tls/generar-certs.sh [IP]   (por defecto, la primera IP privada del equipo). Renovar: volver a ejecutarlo.
set -euo pipefail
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
IP="${1:-$(private_ips | head -1)}"
case "$IP" in
  192.168.*) NET="192.168.0.0/255.255.0.0" ;;
  10.*)      NET="10.0.0.0/255.0.0.0" ;;
  172.1[6-9].*|172.2[0-9].*|172.3[01].*) NET="172.16.0.0/255.240.0.0" ;;
  *) echo "No encuentro una IP privada (192.168.x.x, 10.x.x.x o 172.16-31.x.x). Pásala como argumento."; exit 1 ;;
esac
[[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "IP no válida: $IP"; exit 1; }

if [ -f ca.key ]; then
  # La autoridad existente tiene que cubrir la red de la IP (si cambiaste de 192.168 a 10.x, hay que crear otra).
  if ! openssl x509 -in ca.crt -noout -text | grep -q "IP:${NET%%/*}/${NET##*/}"; then
    echo "La autoridad actual no cubre la red de $IP. Bórrala (rm tls/ca.*) para crear otra y vuelve a instalarla en tus equipos."
    exit 1
  fi
else
  openssl ecparam -name prime256v1 -genkey -noout -out ca.key
  openssl req -x509 -new -key ca.key -sha256 -days 3650 -out ca.crt -subj "/O=Panel ASB/CN=Autoridad local del panel ASB" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "nameConstraints=critical,permitted;IP:$NET,permitted;IP:127.0.0.0/255.0.0.0,permitted;DNS:localhost"
  echo "Autoridad nueva creada."
fi

openssl ecparam -name prime256v1 -genkey -noout -out server.key.new
openssl req -new -key server.key.new -subj "/O=Panel ASB/CN=$IP" -out server.csr
cat > server.ext <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=IP:$IP,IP:127.0.0.1,DNS:localhost
EOF
# 825 días: el máximo que aceptan macOS/iOS para certificados de una autoridad instalada a mano.
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 825 -sha256 -extfile server.ext -out server.crt.new
openssl verify -CAfile ca.crt server.crt.new >/dev/null
mv server.key.new server.key && mv server.crt.new server.crt
rm -f server.csr server.ext
chmod 600 ca.key server.key; chmod 644 ca.crt server.crt

echo "Certificado para https://$IP:${PANEL_TLS_PORT:-8443} (válido hasta $(openssl x509 -in server.crt -noout -enddate | cut -d= -f2))"
echo "Huella SHA-256 de la autoridad (compárala al instalarla):"
openssl x509 -in ca.crt -noout -fingerprint -sha256 | cut -d= -f2
