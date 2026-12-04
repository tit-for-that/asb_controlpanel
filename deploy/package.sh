#!/bin/sh
# Construye desde el árbol de fuentes del panel, sin incluir datos de ejecución.
set -eu
cd "$(dirname "$0")/.."
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
p="$out/package"
mkdir -p "$p/panel/tls" "$p/bin" "$p/deploy" "$p/scripts"
cp panel/*.py panel/*.html panel/*.css panel/*.js panel/*.svg "$p/panel/"
cp -R panel/lib "$p/panel/"
cp panel/tls/generar-certs.sh "$p/panel/tls/"
cp scripts/*.sh scripts/*.py "$p/scripts/"
cp deploy/VERSION deploy/update.py deploy/atomic-market-update.service deploy/atomic-market-update.path deploy/start deploy/asb-start deploy/firstboot.py deploy/setup.html deploy/default.toml deploy/atomic-market.service deploy/supervisord.conf "$p/deploy/"
xz -dc bin/asb-amd64.xz > "$p/bin/asb"
chmod 755 "$p/bin/asb"
cp bin/asb.sha256 bin/swap-compra-*.xz bin/swap-compra-*.sha256 "$p/bin/"
(cd "$p/bin" && sha256sum -c asb.sha256)
mkdir -p dist
tar -czf dist/atomic-market-amd64.tar.gz -C "$out" package
(cd dist && sha256sum atomic-market-amd64.tar.gz > atomic-market-amd64.tar.gz.sha256)
