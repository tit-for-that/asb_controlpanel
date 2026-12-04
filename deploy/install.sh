#!/bin/sh
set -eu
repo=${ATOMIC_REPO:-tit-for-that/asb_controlpanel}
[ "$(id -u)" = 0 ] || { echo 'Ejecuta el instalador como root dentro del LXC.' >&2; exit 1; }
[ "$(dpkg --print-architecture)" = amd64 ] && [ -d /run/systemd/system ] || { echo 'Se necesita Linux amd64 con systemd.' >&2; exit 1; }
refresh_setup=0
if [ ! -e /etc/systemd/system/atomic-market.service ]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y --no-install-recommends curl ca-certificates openssl iproute2 python3 python3-tomlkit python3-cryptography supervisor xz-utils procps </dev/null
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  base="https://github.com/$repo/releases/download/v1.0.9"
  if [ "$#" -eq 1 ]; then
    cp "$1" "$tmp/atomic-market-amd64.tar.gz"
    cp "$1.sha256" "$tmp/atomic-market-amd64.tar.gz.sha256"
  else
    (cd "$tmp" && curl -fsSLO "$base/atomic-market-amd64.tar.gz" && curl -fsSLO "$base/atomic-market-amd64.tar.gz.sha256")
  fi
  (cd "$tmp" && sha256sum -c atomic-market-amd64.tar.gz.sha256 && tar -xzf atomic-market-amd64.tar.gz)
  "$tmp/package/bin/asb" --version
  [ ! -e /usr/local/bin/asb ] || [ "$(readlink /usr/local/bin/asb)" = /opt/atomic-market/bin/asb ] || { echo 'Ya existe /usr/local/bin/asb. Usa un LXC dedicado.' >&2; exit 1; }
  install -d /opt/atomic-market
  cp -R "$tmp/package/." /opt/atomic-market/
  [ -L /usr/local/bin/asb ] || ln -s /opt/atomic-market/bin/asb /usr/local/bin/asb
  id atomic-market >/dev/null 2>&1 || useradd --system --home-dir /var/lib/atomic-market --shell /usr/sbin/nologin atomic-market
  install -d -m 700 -o atomic-market /var/lib/atomic-market
  install -m 644 /opt/atomic-market/deploy/atomic-market.service /etc/systemd/system/
  systemctl daemon-reload
else
  # El proceso del panel también usa firstboot.py después del alta.
  target=/opt/atomic-market
  setup_hashes='ac7adc720571c76d2e11f37e20de6414ecc53b2ecfa5d2738d681ffbebc35805  deploy/setup.html
5a4977fed9245ba877eee8e8e05e0f17c1dd6e337b5f476db133ea2968da360c  deploy/firstboot.py
333ba49e46843af0945947441fdda1c0c163f636cd67e331777e73d1f53e8355  panel/service.py
f54d603c41a223302502aa7e5259e4f2ef26026ca627aaf9373c99d279e8d13c  panel/config.html
f630e4175e727b46c3c2210ccae8c9e75fee8553bb1370d28ccb31dd9b9413fb  panel/conexiones.py
60ac8eef0dbbbc9cce9d66a010cda466f9661b3b88f5cbccb9a5431af4d31c86  panel/panel.py
fd6e86abcf09173d2e5a5b45a9bf80103f8f2b26e6a196dd1102ae2eba4c00a7  panel/precios.py
0b250d358b8b68900a81dd269ae23cca1344ae3b8537a9af06a900d5985315a9  panel/mercado.html
3b833f31e54ad6844e9976c60763a6401e1f90372bb2309ba3adbd9228352872  scripts/instalar-asb.sh
e669bd321d0fce85b51c6266f73ccfaedd2f3cf89aa5f653afed727a65e49853  panel/updates.html
8cd3a84cc958a3acc48b5e6811b58722b40ea27a56b1cec369a1658a4c7c6b4a  panel/nav.js
30d0136caa91a9609cd7749684244db5d55796c3d95adda31db10d3e4b0ffd98  panel/conexiones.html
3822ab446a5f7534ebb00303dd43c50bb469a6aa6540a1196cdccb5ab0abcb36  panel/logs.html
02c6bbfb6d395bcf0495a53c19afe1988deff4ccd74ee08663fbf5a808e50d12  panel/index.html
f2960de761c79b9fce084fa9f7cd4947d56c0fe3f0065025d3a0e292dfa83e06  deploy/VERSION
8379f31a758f44a4d02cc7e140fc068c6dde7c5e9e8baf87265d04568cb8bbdd  deploy/update.py
1b184f475e3b9fef812bee899571cc9197bf693c30105d8000462abddc7c5b34  deploy/atomic-market-update.path
5fbc06fde9ea85020508b76a1a384924bee7bb97401da6001f76448cd3254cf0  deploy/atomic-market-update.service
ef24d3a492b06fd990134b9ca25b71c903a44dd0efb8e3a7750bbf1e2fcd121e  panel/datos.py
37bb66122d0f011a5e5aeda13cbad5bc62bb0f4dbc10c956924534b7d239dc19  panel/web_publica.py'
  files="deploy/setup.html deploy/firstboot.py panel/service.py panel/config.html panel/conexiones.py panel/panel.py panel/precios.py panel/mercado.html scripts/instalar-asb.sh panel/updates.html panel/nav.js panel/conexiones.html panel/logs.html panel/index.html deploy/VERSION deploy/update.py deploy/atomic-market-update.path deploy/atomic-market-update.service panel/datos.py panel/web_publica.py"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  if ! (cd "$target" && printf '%s\n' "$setup_hashes" | sha256sum --check --status); then
    mkdir "$tmp/deploy" "$tmp/panel" "$tmp/scripts"
    for file in $files; do
      curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.9/$file" -o "$tmp/$file"
    done
    (cd "$tmp" && printf '%s\n' "$setup_hashes" | sha256sum --check --status)
    for file in $files; do
      mode=644
      case "$file" in scripts/*.sh) mode=755;; esac
      install -m "$mode" "$tmp/$file" "$target/$file.new"
      mv -f "$target/$file.new" "$target/$file"
    done
    refresh_setup=1
  fi
  for file in service.py config.html conexiones.py panel.py precios.py mercado.html updates.html nav.js conexiones.html logs.html index.html datos.py web_publica.py; do
    live=/var/lib/atomic-market/panel/$file
    if ! cmp -s "$target/panel/$file" "$live"; then
      runuser -u atomic-market -- install -m 600 "$target/panel/$file" "$live.new"
      runuser -u atomic-market -- mv -f "$live.new" "$live"
      refresh_setup=1
    fi
  done
  asb_hash='35ef94a6359bfedb749aa79be1b06f4f038bf84ccdb9190a41483e28a7f23266  asb'
  if ! (cd "$target/bin" && printf '%s\n' "$asb_hash" | sha256sum --check --status); then
    curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.9/bin/asb-amd64.xz" -o "$tmp/asb.xz"
    xz -dc "$tmp/asb.xz" > "$tmp/asb"
    (cd "$tmp" && printf '%s\n' "$asb_hash" | sha256sum --check --status)
    install -m 755 "$tmp/asb" "$target/bin/asb.new"
    mv -f "$target/bin/asb.new" "$target/bin/asb"
    echo 'ASB actualizado. Si ya estaba en marcha, aplica el cambio con Reiniciar ASB en el panel.'
  fi
  printf '%s\n' "$asb_hash" > "$target/bin/asb.sha256"
fi
# El usuario del panel solo puede escribir la versión solicitada en este archivo.
state=/var/lib/atomic-market-updater
install -d -m 755 "$state"
if [ ! -f "$state/request" ]; then
  install -m 660 -o root -g "$(id -gn atomic-market)" /dev/null "$state/request"
fi
install -m 644 /opt/atomic-market/deploy/atomic-market-update.path /opt/atomic-market/deploy/atomic-market-update.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now atomic-market-update.path
# Under systemd stdout can be a journal socket. Supervisor opens the log by
# pathname, which works for Docker pipes but fails with ENXIO on that socket.
conf=/opt/atomic-market/deploy/supervisord.conf
if grep -qx 'stdout_logfile=/dev/stdout' "$conf"; then
  sed -i 's@^stdout_logfile=/dev/stdout$@stdout_logfile=/var/lib/atomic-market/panel.log@; s/^stdout_logfile_maxbytes=0$/stdout_logfile_maxbytes=2MB/' "$conf"
fi
systemctl enable --now atomic-market.service
if [ -S /var/lib/atomic-market/supervisor.sock ]; then
  supervisorctl -c "$conf" reread >/dev/null
  supervisorctl -c "$conf" update panel >/dev/null
  if [ "$refresh_setup" = 1 ]; then supervisorctl -c "$conf" restart panel >/dev/null; fi
fi
i=0
while [ ! -s /var/lib/atomic-market/panel-url ] || { [ ! -s /var/lib/atomic-market/configured ] && [ ! -s /var/lib/atomic-market/setup-token ]; }; do
  i=$((i+1)); [ "$i" -lt 60 ] || { journalctl -u atomic-market -n 12 --no-pager; exit 1; }; sleep 1
done
url=$(cat /var/lib/atomic-market/panel-url)
if [ -s /var/lib/atomic-market/setup-token ]; then url="$url#$(cat /var/lib/atomic-market/setup-token)"; fi
printf '\nAbre en tu red local: %s\n' "$url"
