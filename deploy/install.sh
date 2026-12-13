#!/bin/sh
set -eu
repo=${ATOMIC_REPO:-tit-for-that/asb_controlpanel}
[ "$(id -u)" = 0 ] || { echo 'Ejecuta el instalador como root dentro del LXC.' >&2; exit 1; }
[ "$(dpkg --print-architecture)" = amd64 ] && [ -d /run/systemd/system ] || { echo 'Se necesita Linux amd64 con systemd.' >&2; exit 1; }
refresh_setup=0
if [ ! -e /etc/systemd/system/atomic-market.service ]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y --no-install-recommends curl ca-certificates openssl iproute2 python3 python3-tomlkit python3-cryptography supervisor xz-utils procps gpg </dev/null
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  base="https://github.com/$repo/releases/download/v1.0.46"
  if [ "$#" -eq 1 ]; then
    cp "$1" "$tmp/atomic-market-amd64.tar.gz"
    cp "$1.sha256" "$tmp/atomic-market-amd64.tar.gz.sha256"
  else
    (cd "$tmp" && curl -fsSLO "$base/atomic-market-amd64.tar.gz" && curl -fsSLO "$base/atomic-market-amd64.tar.gz.sha256")
  fi
  (cd "$tmp" && sha256sum -c atomic-market-amd64.tar.gz.sha256 && tar -xzf atomic-market-amd64.tar.gz)
  "$tmp/package/bin/atomic_xmr" --version
  for name in atomic_xmr asb; do
    case "$(readlink "/usr/local/bin/$name" 2>/dev/null)" in /opt/atomic-market/bin/atomic_xmr|/opt/atomic-market/bin/asb) ;;
      *) [ ! -e "/usr/local/bin/$name" ] && [ ! -L "/usr/local/bin/$name" ] || { echo "Ya existe /usr/local/bin/$name. Usa un LXC dedicado." >&2; exit 1; } ;;
    esac
  done
  install -d /opt/atomic-market
  cp -R "$tmp/package/." /opt/atomic-market/
  id atomic-market >/dev/null 2>&1 || useradd --system --home-dir /var/lib/atomic-market --shell /usr/sbin/nologin atomic-market
  install -d -m 700 -o atomic-market /var/lib/atomic-market
  install -m 644 /opt/atomic-market/deploy/atomic-market.service /etc/systemd/system/
  systemctl daemon-reload
else
  # El proceso del panel también usa firstboot.py después del alta.
  target=/opt/atomic-market
  setup_hashes='fb73680699053025c43c38f10260b62456e7c0f6513c45458aadc9cd5f23c285  deploy/setup.html
89bd069932909ebf9d10a4f64a3646cd23461db513e2207acfacc962e7ffb0ab  deploy/firstboot.py
fce4f9054e032f78e077e8d0c69fa60077acbbe189e75070e2eebe0aeb4e15d0  panel/service.py
ae651d9bdd5bfee2657ab8925fcd70184e1d46c8525775da54b7407f0d80e2ef  panel/config.html
f630e4175e727b46c3c2210ccae8c9e75fee8553bb1370d28ccb31dd9b9413fb  panel/conexiones.py
1ae8294d7ab7f417d18f9e3b0631f8445467e6b9568562d3d9f3e44b8e60bbfb  panel/panel.py
44e96dd24fa2e758ab9d60d00cc8148f304470bdb20b48b882b9910d3c2fc4b1  panel/precios.py
9ce1c747d5dabf0cefefa593894b6100f92587958fc949a98ca779eff4abb70d  panel/mercado.html
03958f83657c1e8f07875f43890f7abc1dbc84a7a21ca236c5e65bc35b50adc1  scripts/instalar-asb.sh
52cdbc61fa20c7bb0052352ea263609906c6e82c02422b7d2e1c34bbacea66ae  panel/updates.html
f93711c3be2f09b1f3c7101d2a0c6aecd00465df63ccd26e965b8f877d85ba38  panel/nav.js
5937f21c5252a19bbdee976fef27782be14c5478c33832694d6a9cac0de471c5  panel/conexiones.html
344fa9050c0a93cc528a8dab961f95216c532fb0662fd1ec15604665640df8e2  panel/logs.html
5412040e7713b9a504986dae57e03b646d605c8eaa8ec936eca855b53a01e4df  panel/index.html
b804a970627fe6a5eae4889520609c8836809b92a00ca2a029a272166545ff16  deploy/VERSION
ddd4293d9b0b75423545e89837cf067ff485b8544f2143850f940a3fc4bffba3  deploy/update.py
1b184f475e3b9fef812bee899571cc9197bf693c30105d8000462abddc7c5b34  deploy/atomic-market-update.path
5fbc06fde9ea85020508b76a1a384924bee7bb97401da6001f76448cd3254cf0  deploy/atomic-market-update.service
814881452bbb94ad2e5038e80f4d7477450963254912aa95470510336bba112e  panel/datos.py
37bb66122d0f011a5e5aeda13cbad5bc62bb0f4dbc10c956924534b7d239dc19  panel/web_publica.py
b1be3834ad1648b54db03402607620e87bcc7de05375a0f0d7070a813d7ce3a3  panel/red_info.py
cc2751c7c08fb964290b673b9813f0010f2d2125dcdca824ca6921ca0ace6769  deploy/default.toml
ba7b241bce6e8c725bcda2018bb7d3df57783f797a1d665cfa09ec022810a633  deploy/atomic_xmr-start
cb0ae7c0b287a69fd95b6f7873b5f47f25112b8fbc7c54cf25761c5995035c20  deploy/asb-start
32c68e6197aa4824e88a5bf2a4030379bba78ed1e83df623a09a89dbd1b83a43  panel/panel.html
d1d2f4794ae4e646a626a85af5431dd36a9249ecc62866f5ea20e274e6cb35b2  panel/compra_xmr.py
b2c1ecd72305a57aaabe1755cf770108b1c07d953cb691a5cf2389c017520d45  panel/compra.html
b5f8920ea8329d6ce1200793fb63c9847b44bbd66dbbcaad981a9f35b7f48866  bin/atomic_btc-5.1.0.xz
c603cf672b361be97af9db870f40e0348b6404c3aa921d5346f1dd6ae5932319  bin/atomic_btc-5.1.0.sha256
406d3dda3eb0715b2ad51ee4315b3a72aae1fa0068efc3c219f33e25b3c456bd  panel/style.css
f74dc8d422858271160c2aff9156c6e08923305f0c82f776c386d58bc8ef330b  panel/nym.py
5813e980351b03e660ab2694bbd2213e260f7c255649eb016d781a41e462c848  scripts/nym-helper.py
8d2a1c3b7a67a6b7ccf485760edb4bfcf84ca04909acc11293038dccdc95f768  scripts/instalar-nym.sh
0c6bf9f389a12c92fc20ca878be7324a3d07a37e9f7afa075033ebcb4969b80b  deploy/start
b2c21a02a93850faee1c443a29ee83266e99e3a1db7a426c9fbe3fb994333a58  panel/avisos.py
3a4c98992ade7b19b93869232034ea1cb67d37edc4219516ffc8e04b6fa9027d  panel/backup.py
b4f85f9d489c64e647e11ada67893000640c963c4b9d61bdf84befa7e6721cc5  panel/restoration.py
37b92ee5b17bee070fd2b8bddef0cb92a89f355570c9cfaf10d9f2fd6fdf105b  panel/retiradas.py
dc29f9789bf6d5bb23ae7cb871b74413c3dcc0edb8e41d694ca886197ca49c6f  panel/status_cache.py
a286a6292cc620924f1419c602538cf60eb1206ed79e7c3aae872f854267523b  panel/withdrawals.py
73f39e485302b503dc3c9f425debac14146faa290d293f972f492363a4e59340  panel/avisos.html
ec15cf52238d2b2015f398564ded6887faec1ead20d87b885a0cc2bc15d3299f  panel/identity.html
51ce9bfc354cbe87f0dad951758cae82652d4f4b4890d306e360952ac6b2eb1d  panel/login.html
8551abf252f2b1afaba12d591c6c35829bf778598a43d31ecfe0bfe5598bd83e  panel/node.html
ecd6603c782697b9725d67a1bd352f14e36649cd83a353d6440af6889b430632  panel/swaps.html
9e521bd4679d1cf6e40ac5b46fbbc6ab8bfce62f0be3b6f9ddd88602d2abd7a9  panel/wallets.html
17ef8a59f9feb66ca3e45e1a561fc558be271e2292190423bab7fed726c1ad86  panel/precios.html
10944c00b97bd0cdeec480eda759b4b5a7371ad9d495f642f2fc05b3b44bff10  panel/exportar.py
466adac88f47078b5d15627a49c02771348e1331882b757fde45b05d9ae7f7eb  panel/wallet_export.py
41076e3dda213f4318639f0e16e4a09dac7f136831e80b16b1cb0cc4bebcb845  panel/rendezvous.py
478d5f2756a5c8f1faf6c4a42c9cd26c8dfbb9a5658c5b07e7f95b45b6c0d0fa  panel/ajustes.py
bec10b69e69f8200c45775beb3f47b60cc330a12e0585b7da8219a786b7ba312  panel/xmr_retiro.py'
  files="deploy/setup.html deploy/firstboot.py panel/service.py panel/config.html panel/conexiones.py panel/panel.py panel/precios.py panel/mercado.html scripts/instalar-asb.sh panel/updates.html panel/nav.js panel/conexiones.html panel/logs.html panel/index.html deploy/VERSION deploy/update.py deploy/atomic-market-update.path deploy/atomic-market-update.service panel/datos.py panel/web_publica.py panel/red_info.py deploy/default.toml deploy/atomic_xmr-start deploy/asb-start panel/panel.html panel/compra_xmr.py panel/compra.html bin/atomic_btc-5.1.0.xz bin/atomic_btc-5.1.0.sha256 panel/style.css panel/nym.py scripts/nym-helper.py scripts/instalar-nym.sh deploy/start panel/avisos.py panel/backup.py panel/restoration.py panel/retiradas.py panel/status_cache.py panel/withdrawals.py panel/avisos.html panel/identity.html panel/login.html panel/node.html panel/swaps.html panel/wallets.html panel/precios.html panel/exportar.py panel/wallet_export.py panel/rendezvous.py panel/ajustes.py panel/xmr_retiro.py"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  if ! (cd "$target" && printf '%s\n' "$setup_hashes" | sha256sum --check --status); then
    mkdir "$tmp/deploy" "$tmp/panel" "$tmp/scripts" "$tmp/bin"
    for file in $files; do
      curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.46/$file" -o "$tmp/$file"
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
  for file in service.py config.html conexiones.py nym.py panel.py precios.py mercado.html updates.html nav.js conexiones.html logs.html index.html datos.py web_publica.py red_info.py panel.html compra_xmr.py compra.html style.css avisos.py backup.py restoration.py retiradas.py status_cache.py withdrawals.py avisos.html identity.html login.html node.html swaps.html wallets.html precios.html exportar.py wallet_export.py rendezvous.py ajustes.py xmr_retiro.py; do
    live=/var/lib/atomic-market/panel/$file
    if ! cmp -s "$target/panel/$file" "$live"; then
      runuser -u atomic-market -- install -m 600 "$target/panel/$file" "$live.new"
      runuser -u atomic-market -- mv -f "$live.new" "$live"
      refresh_setup=1
    fi
  done
  asb_hash='33e7ded97920770817ef77149a74379f086d0f4185e12b855b3a79a0734f7391  atomic_xmr'
  if ! (cd "$target/bin" && printf '%s\n' "$asb_hash" | sha256sum --check --status); then
    curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.46/bin/atomic_xmr-amd64.xz" -o "$tmp/atomic_xmr.xz"
    xz -dc "$tmp/atomic_xmr.xz" > "$tmp/atomic_xmr"
    (cd "$tmp" && printf '%s\n' "$asb_hash" | sha256sum --check --status)
    install -m 755 "$tmp/atomic_xmr" "$target/bin/atomic_xmr.new"
    mv -f "$target/bin/atomic_xmr.new" "$target/bin/atomic_xmr"
    echo 'atomic_xmr actualizado. Si ya estaba en marcha, aplica el cambio con Reiniciar atomic_xmr en el panel.'
  fi
  printf '%s\n' "$asb_hash" > "$target/bin/atomic_xmr.sha256"
  # Hasta v1.0.23 el maker era bin/asb y lo lanzaba deploy/asb-start (que ahora solo pasa a atomic_xmr-start). El
  # proceso en marcha sigue con el binario viejo (ya abierto) hasta que se reinicie desde el panel.
  rm -f "$target/bin/asb" "$target/bin/asb.sha256" "$target/bin"/swap-compra-*
  sed -i 's@^command=/bin/sh /opt/atomic-market/deploy/asb-start$@command=/bin/sh /opt/atomic-market/deploy/atomic_xmr-start@' "$target/deploy/supervisord.conf"
fi
# Enlaces del maker (atomic_xmr; asb es el nombre de antes, se mantiene por compatibilidad).
for name in atomic_xmr asb; do
  case "$(readlink "/usr/local/bin/$name" 2>/dev/null)" in
    /opt/atomic-market/bin/atomic_xmr) ;;
    /opt/atomic-market/bin/asb|'') [ -e "/usr/local/bin/$name" ] && [ ! -L "/usr/local/bin/$name" ] || ln -sfn /opt/atomic-market/bin/atomic_xmr "/usr/local/bin/$name" ;;
  esac
done
# El usuario del panel solo puede escribir la versión solicitada en este archivo.
state=/var/lib/atomic-market-updater
install -d -m 755 "$state"
if [ ! -f "$state/request" ]; then
  install -m 660 -o root -g "$(id -gn atomic-market)" /dev/null "$state/request"
fi
install -m 644 /opt/atomic-market/deploy/atomic-market-update.path /opt/atomic-market/deploy/atomic-market-update.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now atomic-market-update.path
# Red → Nym: ayudante root para instalar NymVPN y su bloqueo sin VPN desde el panel.
sh /opt/atomic-market/scripts/instalar-nym.sh atomic-market >/dev/null
# monero-wallet-cli y monero-wallet-rpc (paquete oficial de getmonero.org, firma de binaryFate y SHA-256
# comprobados) en /opt/atomic-market-monero-cli, para las wallets Monero minadas. Sin conexión no es grave: el
# panel lo vuelve a pedir al arrancar y ofrece el botón «Instalar monero-wallet-cli».
python3 -I /opt/atomic-market/deploy/update.py monero-cli || true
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
