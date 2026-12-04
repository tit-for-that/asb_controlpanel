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
  base="https://github.com/$repo/releases/download/v1.0.16"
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
  setup_hashes='7aa9872dad6b6684a27585e0898b8303c0b0a0f7159d2d3895bfea93bf6a0eb3  deploy/setup.html
48bbbf984937d8d9b682389a9ceec52bf23f71268b40fd611ebb744f975d5f4c  deploy/firstboot.py
333ba49e46843af0945947441fdda1c0c163f636cd67e331777e73d1f53e8355  panel/service.py
d1026cbcd58a89669bf4705332accc6204c4e34700280fb3034afc2ecc05b5b5  panel/config.html
f630e4175e727b46c3c2210ccae8c9e75fee8553bb1370d28ccb31dd9b9413fb  panel/conexiones.py
c725ec2d234cb54802c1891564ca93f7eed28d5d434d66986ab3e2ad4b091a49  panel/panel.py
fd6e86abcf09173d2e5a5b45a9bf80103f8f2b26e6a196dd1102ae2eba4c00a7  panel/precios.py
0b250d358b8b68900a81dd269ae23cca1344ae3b8537a9af06a900d5985315a9  panel/mercado.html
03958f83657c1e8f07875f43890f7abc1dbc84a7a21ca236c5e65bc35b50adc1  scripts/instalar-asb.sh
e669bd321d0fce85b51c6266f73ccfaedd2f3cf89aa5f653afed727a65e49853  panel/updates.html
ae1b030cf53b2f309951c3f1a3ccb63d95e75c681aee34a051dc9e2c6fbc09cb  panel/nav.js
3c3363f4ea80b497ad9f636663bb088e689ab81dae8a701492e3b15e83f1f234  panel/conexiones.html
3822ab446a5f7534ebb00303dd43c50bb469a6aa6540a1196cdccb5ab0abcb36  panel/logs.html
02c6bbfb6d395bcf0495a53c19afe1988deff4ccd74ee08663fbf5a808e50d12  panel/index.html
5db631f1b724516ba1fcb3a4da12e444422ffab1585140d816cf4d04cc902762  deploy/VERSION
8379f31a758f44a4d02cc7e140fc068c6dde7c5e9e8baf87265d04568cb8bbdd  deploy/update.py
1b184f475e3b9fef812bee899571cc9197bf693c30105d8000462abddc7c5b34  deploy/atomic-market-update.path
5fbc06fde9ea85020508b76a1a384924bee7bb97401da6001f76448cd3254cf0  deploy/atomic-market-update.service
814881452bbb94ad2e5038e80f4d7477450963254912aa95470510336bba112e  panel/datos.py
37bb66122d0f011a5e5aeda13cbad5bc62bb0f4dbc10c956924534b7d239dc19  panel/web_publica.py
b1be3834ad1648b54db03402607620e87bcc7de05375a0f0d7070a813d7ce3a3  panel/red_info.py
cc2751c7c08fb964290b673b9813f0010f2d2125dcdca824ca6921ca0ace6769  deploy/default.toml
ef8e46069cd55d6e079f43de142deee8fd68092259a9b354013af1963566f51c  deploy/asb-start
c0451957c2b005a7f820248bfac7867613bf24f3522892d9fd2d7add277f645c  panel/panel.html
fe13ecd5687b85b5e2c8328367640aa38f3e76d3d1edb1c4d1af606a277042c5  panel/compra_xmr.py
d255965a49b58c3dd4b7223dfc558b85724d306a9f9d8a43da764132f6d6a730  panel/compra.html
3a899f3785f3eff4985a50437d7a5e5541a858f77b22d6b11564a33ce851f417  bin/swap-compra-5.1.0.xz
5d5df4a2b0cb5efb4e9777e5aa4c18273c8d43fa6fec1972988a0f21d11ff871  bin/swap-compra-5.1.0.sha256
a3cf055b867b50b741770b6a17519bce3c97c7aa1c48f320c11431162043a478  panel/style.css'
  files="deploy/setup.html deploy/firstboot.py panel/service.py panel/config.html panel/conexiones.py panel/panel.py panel/precios.py panel/mercado.html scripts/instalar-asb.sh panel/updates.html panel/nav.js panel/conexiones.html panel/logs.html panel/index.html deploy/VERSION deploy/update.py deploy/atomic-market-update.path deploy/atomic-market-update.service panel/datos.py panel/web_publica.py panel/red_info.py deploy/default.toml deploy/asb-start panel/panel.html panel/compra_xmr.py panel/compra.html bin/swap-compra-5.1.0.xz bin/swap-compra-5.1.0.sha256 panel/style.css"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  if ! (cd "$target" && printf '%s\n' "$setup_hashes" | sha256sum --check --status); then
    mkdir "$tmp/deploy" "$tmp/panel" "$tmp/scripts" "$tmp/bin"
    for file in $files; do
      curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.16/$file" -o "$tmp/$file"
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
  for file in service.py config.html conexiones.py panel.py precios.py mercado.html updates.html nav.js conexiones.html logs.html index.html datos.py web_publica.py red_info.py panel.html compra_xmr.py compra.html style.css; do
    live=/var/lib/atomic-market/panel/$file
    if ! cmp -s "$target/panel/$file" "$live"; then
      runuser -u atomic-market -- install -m 600 "$target/panel/$file" "$live.new"
      runuser -u atomic-market -- mv -f "$live.new" "$live"
      refresh_setup=1
    fi
  done
  asb_hash='9f4f04f34c1cb0e416b4fce0a0bcd007c4b41253a1b8c959b68c440042135e2e  asb'
  if ! (cd "$target/bin" && printf '%s\n' "$asb_hash" | sha256sum --check --status); then
    curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.16/bin/asb-amd64.xz" -o "$tmp/asb.xz"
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
