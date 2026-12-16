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
  base="https://github.com/$repo/releases/download/v1.0.68"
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
3f7aced0f2bf349cb1b1f894251b41424af844ccf50441f5e9b4b96b92457fd2  panel/service.py
bd81052f8e62c0fb1e66fa75e2c3c90b566c4a2e339756a67458e90702c6e3c0  panel/config.html
f630e4175e727b46c3c2210ccae8c9e75fee8553bb1370d28ccb31dd9b9413fb  panel/conexiones.py
dbdc9564c1f5fd2db582b7d3cc554a7c32ffd63fd439abe7c0b6c18f730f5fd3  panel/panel.py
550832720ddb1a5110bc979715a6684df0ed87e2dac336bb8bef0ac8167b80b1  panel/precios.py
9ce1c747d5dabf0cefefa593894b6100f92587958fc949a98ca779eff4abb70d  panel/mercado.html
03958f83657c1e8f07875f43890f7abc1dbc84a7a21ca236c5e65bc35b50adc1  scripts/instalar-asb.sh
52cdbc61fa20c7bb0052352ea263609906c6e82c02422b7d2e1c34bbacea66ae  panel/updates.html
d3d2ddfcee307dbfb349eafdce026d6656b3ce37ea9feced98c27b2da8eaf98a  panel/nav.js
9c239cf24151018c8755a10e1bc41436c45d79bcc2da91cc290327c9b25153f5  panel/conexiones.html
1aa43b184d029f1e72b840a16a34bb996675f9c807e62d7803b841e12ff19865  panel/logs.html
d7ca9af67de309d28bf32b01d8b4eb1c69db3b01eb920705da5591a0d02e0df7  panel/index.html
f29a2c2457f8795f115142f6fc254e2541c8c64925b634d36cf401be0775c7a1  deploy/VERSION
4ff071464cf7b87b6ce81c54eba0a75abba5744e8bd6d6432e1c69d672484139  deploy/update.py
1b184f475e3b9fef812bee899571cc9197bf693c30105d8000462abddc7c5b34  deploy/atomic-market-update.path
5fbc06fde9ea85020508b76a1a384924bee7bb97401da6001f76448cd3254cf0  deploy/atomic-market-update.service
9bc84d9a0a29f8628bbc84512d83730b033a4f56fbfce8133d2a4f325335e0b0  panel/datos.py
2ae2f89b0159b473040dfb9efa096f9a2b6f4ec742c382495319e2533e217b8f  panel/web_publica.py
b1be3834ad1648b54db03402607620e87bcc7de05375a0f0d7070a813d7ce3a3  panel/red_info.py
cc2751c7c08fb964290b673b9813f0010f2d2125dcdca824ca6921ca0ace6769  deploy/default.toml
168ba5fec640dfb7bdabaef266b5509a7938436e727ae8191d9bed349f030d36  deploy/atomic_xmr-start
917a5c208484ab1907721c0ecd1e32c616df05a249b531e143fc32a75220da5f  deploy/simplex-start
cb0ae7c0b287a69fd95b6f7873b5f47f25112b8fbc7c54cf25761c5995035c20  deploy/asb-start
049cb9424ce73841f4d7f7b996643004d7ba9f31fdfe4276a5dbda932b1a9bbe  panel/panel.html
605b8cfda48425d7d0768cfce8c1721455616a66b8be70057b4fde9df13cdc5e  panel/compra_xmr.py
8419cdd181dd4858ec0a342e7ec6458ec720450dd9bcbb19a9fd67e655be47f7  panel/compra.html
200f66da68ed83d6fcb3f995e59b1dc5332eaad953819975e7ff3452e114aa58  bin/atomic_btc-5.1.0.xz
c180f881eab95a89c1117f629e5d2108ae018919916ab7e7cac9f801be8d7e63  bin/atomic_btc-5.1.0.sha256
10775a5c2b9cfa2cbb10035ce1978f775fbadb5c6690b827456bf08b50652f4f  panel/style.css
0f3011ec613a0960b10e61f91d232bbe987d43bd1d2c39cce1b36edc73a58254  panel/nym.py
07b307af1a46dd9dd68754ed7fa1af9951eb6078baf849f0c3bcfe851098a8da  scripts/nym-helper.py
6345afd177c7b510a3d1dd8fe695d4b1250c4a37d85246fb32487169c371dbc0  scripts/instalar-nym.sh
0c6bf9f389a12c92fc20ca878be7324a3d07a37e9f7afa075033ebcb4969b80b  deploy/start
d2f5c4bb073e110434968d5bee7810312db4cf1db192d41ce82bf0bb805771d4  panel/avisos.py
49689198d14abe9002169d4afcdc39c9a08ead2dae0255802e2bc1c46c8bf611  panel/backup.py
b4f85f9d489c64e647e11ada67893000640c963c4b9d61bdf84befa7e6721cc5  panel/restoration.py
37b92ee5b17bee070fd2b8bddef0cb92a89f355570c9cfaf10d9f2fd6fdf105b  panel/retiradas.py
dc29f9789bf6d5bb23ae7cb871b74413c3dcc0edb8e41d694ca886197ca49c6f  panel/status_cache.py
a286a6292cc620924f1419c602538cf60eb1206ed79e7c3aae872f854267523b  panel/withdrawals.py
522234c534477d733491f712beb629c1ddfeec70d68441d73b3fdc4dacc160a0  panel/avisos.html
073830270f27c82a9cfe08bd1fb56ab56c27b062f5fd1606f0a4787f4dc90494  panel/identity.html
51ce9bfc354cbe87f0dad951758cae82652d4f4b4890d306e360952ac6b2eb1d  panel/login.html
8551abf252f2b1afaba12d591c6c35829bf778598a43d31ecfe0bfe5598bd83e  panel/node.html
726370e86ed673b6bb5bda151c46b035f5d6a8766488857ca368d4e9f900f477  panel/swaps.html
7c32de6736ebba836b6a22034de5a0dd9bdd3be79f27096f8eaae5820d232250  panel/wallets.html
0419068f4fa753366491c9dbd2af639604c472aa7bdf2c15e4696eb882060d4c  panel/precios.html
10944c00b97bd0cdeec480eda759b4b5a7371ad9d495f642f2fc05b3b44bff10  panel/exportar.py
466adac88f47078b5d15627a49c02771348e1331882b757fde45b05d9ae7f7eb  panel/wallet_export.py
7dc175b9caa51ca2e53b3b59b533789aba84d12e98882148fda25611751df829  panel/rendezvous.py
478d5f2756a5c8f1faf6c4a42c9cd26c8dfbb9a5658c5b07e7f95b45b6c0d0fa  panel/ajustes.py
bec10b69e69f8200c45775beb3f47b60cc330a12e0585b7da8219a786b7ba312  panel/xmr_retiro.py
dbaa2247d2d6dd11a3dd282baefd8bc8e34c49a4a33117ceac9791d534757f95  panel/pasos.py
a1d6c61ce3ae129d25519298647c1c11ff9e612eaeb065dbfd5b32b2de449fee  panel/timeline.js
f98a498da5bed635dda9d991ea8f4867f30ef137afd2dea63948a1fae7a46260  panel/rotacion.py
035808f1724cd387a788265cf3c082271a0de2b79f602d2d81ccd1731eb9fa82  panel/autoprueba.py
67f0d98b314b01476cea2937091222d1dca4bc5b4b7a37a06845a29c8f2853a8  panel/tor_panel.py
fded2dbc2c8442ab7a1402a52e992ed077dc1eabfb92407a4f5088cccc4f7cff  deploy/tor-start
80756f4565c05f73d09326ae0ddeae828a1382ec8741382a831632cc96792f7d  deploy/torrc'
  files="deploy/setup.html deploy/firstboot.py panel/service.py panel/config.html panel/conexiones.py panel/panel.py panel/precios.py panel/mercado.html scripts/instalar-asb.sh panel/updates.html panel/nav.js panel/conexiones.html panel/logs.html panel/index.html deploy/VERSION deploy/update.py deploy/atomic-market-update.path deploy/atomic-market-update.service panel/datos.py panel/web_publica.py panel/red_info.py deploy/default.toml deploy/atomic_xmr-start deploy/simplex-start deploy/asb-start panel/panel.html panel/compra_xmr.py panel/compra.html bin/atomic_btc-5.1.0.xz bin/atomic_btc-5.1.0.sha256 panel/style.css panel/nym.py scripts/nym-helper.py scripts/instalar-nym.sh deploy/start panel/avisos.py panel/backup.py panel/restoration.py panel/retiradas.py panel/status_cache.py panel/withdrawals.py panel/avisos.html panel/identity.html panel/login.html panel/node.html panel/swaps.html panel/wallets.html panel/precios.html panel/exportar.py panel/wallet_export.py panel/rendezvous.py panel/ajustes.py panel/xmr_retiro.py panel/pasos.py panel/timeline.js panel/rotacion.py panel/autoprueba.py panel/tor_panel.py deploy/tor-start deploy/torrc"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  if ! (cd "$target" && printf '%s\n' "$setup_hashes" | sha256sum --check --status); then
    mkdir "$tmp/deploy" "$tmp/panel" "$tmp/scripts" "$tmp/bin"
    for file in $files; do
      curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.68/$file" -o "$tmp/$file"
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
  for file in service.py config.html conexiones.py nym.py panel.py precios.py mercado.html updates.html nav.js conexiones.html logs.html index.html datos.py web_publica.py red_info.py panel.html compra_xmr.py compra.html style.css avisos.py backup.py restoration.py retiradas.py status_cache.py withdrawals.py avisos.html identity.html login.html node.html swaps.html wallets.html precios.html exportar.py wallet_export.py rendezvous.py ajustes.py xmr_retiro.py pasos.py timeline.js rotacion.py autoprueba.py tor_panel.py; do
    live=/var/lib/atomic-market/panel/$file
    if ! cmp -s "$target/panel/$file" "$live"; then
      runuser -u atomic-market -- install -m 600 "$target/panel/$file" "$live.new"
      runuser -u atomic-market -- mv -f "$live.new" "$live"
      refresh_setup=1
    fi
  done
  asb_hash='826c2f79aebef0bcac40ef6bbf2696f982480cdbd968a12c0d29fbd6305d8318  atomic_xmr'
  if ! (cd "$target/bin" && printf '%s\n' "$asb_hash" | sha256sum --check --status); then
    curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.68/bin/atomic_xmr-amd64.xz" -o "$tmp/atomic_xmr.xz"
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
  # Desde v1.0.47 el bot de avisos de SimpleX es un programa más de Supervisor (deploy/simplex-start).
  if ! grep -qx '\[program:simplex-bot\]' "$target/deploy/supervisord.conf"; then
    printf '%s\n' '[program:simplex-bot]' 'command=/bin/sh /opt/atomic-market/deploy/simplex-start' 'autostart=true' \
      'autorestart=true' 'startsecs=0' 'stopwaitsecs=20' 'stopasgroup=true' 'stdout_logfile_maxbytes=2MB' \
      'stdout_logfile_backups=2' 'redirect_stderr=true' >> "$target/deploy/supervisord.conf"
  fi
  # Desde v1.0.67 el Tor del panel (precios, rendezvous .onion y prueba propia del .onion) es otro programa de Supervisor.
  if ! grep -qx '\[program:tor\]' "$target/deploy/supervisord.conf"; then
    printf '%s\n' '[program:tor]' 'command=/bin/sh /opt/atomic-market/deploy/tor-start' 'autostart=true' \
      'autorestart=true' 'startsecs=0' 'stopwaitsecs=20' 'stopasgroup=true' \
      'stdout_logfile=/var/lib/atomic-market/panel-tor.log' 'stdout_logfile_maxbytes=1MB' \
      'stdout_logfile_backups=1' 'redirect_stderr=true' >> "$target/deploy/supervisord.conf"
  fi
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
# simplex-chat del bot de avisos (Configuración → Avisos; versión y SHA-256 fijados) en /opt/atomic-market-simplex.
# El programa simplex-bot de Supervisor arranca solo en cuanto está. Sin conexión, el panel lo vuelve a pedir.
python3 -I /opt/atomic-market/deploy/update.py simplex || true
# tor de Debian para el Tor del panel (programa tor de Supervisor, SOCKS 127.0.0.1:9052, solo cliente). Apaga el
# servicio tor del sistema si lo deja activado el paquete recién instalado. Sin conexión, el panel lo vuelve a pedir.
python3 -I /opt/atomic-market/deploy/update.py tor || true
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
  # Programa nuevo (v1.0.47): se añade y arranca sin reiniciar el contenedor.
  if grep -qx '\[program:simplex-bot\]' "$conf"; then supervisorctl -c "$conf" update simplex-bot >/dev/null; fi
  if grep -qx '\[program:tor\]' "$conf"; then supervisorctl -c "$conf" update tor >/dev/null; fi
  if [ "$refresh_setup" = 1 ]; then supervisorctl -c "$conf" restart panel >/dev/null; fi
fi
i=0
while [ ! -s /var/lib/atomic-market/panel-url ] || { [ ! -s /var/lib/atomic-market/configured ] && [ ! -s /var/lib/atomic-market/setup-token ]; }; do
  i=$((i+1)); [ "$i" -lt 60 ] || { journalctl -u atomic-market -n 12 --no-pager; exit 1; }; sleep 1
done
url=$(cat /var/lib/atomic-market/panel-url)
if [ -s /var/lib/atomic-market/setup-token ]; then url="$url#$(cat /var/lib/atomic-market/setup-token)"; fi
printf '\nAbre en tu red local: %s\n' "$url"
