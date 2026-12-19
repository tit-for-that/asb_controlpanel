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
  base="https://github.com/$repo/releases/download/v1.0.76"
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
bb0c3152543488414e923635f545fac39cfd64ed814c7e3f96029eda9f03e191  panel/config.html
f630e4175e727b46c3c2210ccae8c9e75fee8553bb1370d28ccb31dd9b9413fb  panel/conexiones.py
49a5fe195d03c208f08d5b92e244177b879cab87e1ab785481f08b1994b962dc  panel/panel.py
550832720ddb1a5110bc979715a6684df0ed87e2dac336bb8bef0ac8167b80b1  panel/precios.py
9ce1c747d5dabf0cefefa593894b6100f92587958fc949a98ca779eff4abb70d  panel/mercado.html
03958f83657c1e8f07875f43890f7abc1dbc84a7a21ca236c5e65bc35b50adc1  scripts/instalar-asb.sh
899610ff4c58777f923f287e730e2b68792a8cda199f316a0915b687bb8e171c  panel/updates.html
f9e7b644bd61b4294975a0a3000a820f41bc0231526dbe427879b4b7f33fb15c  panel/nav.js
9c239cf24151018c8755a10e1bc41436c45d79bcc2da91cc290327c9b25153f5  panel/conexiones.html
1aa43b184d029f1e72b840a16a34bb996675f9c807e62d7803b841e12ff19865  panel/logs.html
56e905e669223df6b26de17a185c11c92395b6d112d29553d7cce97c071223ad  panel/index.html
0ec1875359919f338f500a077a3f762f204bc322142ee61617ec734f8cf81e76  deploy/VERSION
e693cb9a19046316c6e85d332f859d40cc91cb13025fc90d36ac5110e03c22b1  deploy/update.py
1b184f475e3b9fef812bee899571cc9197bf693c30105d8000462abddc7c5b34  deploy/atomic-market-update.path
5fbc06fde9ea85020508b76a1a384924bee7bb97401da6001f76448cd3254cf0  deploy/atomic-market-update.service
002686c14d5acb7cd09381f09c17cc64f87ef49a1fcc7ae934e39335df049a56  panel/datos.py
ada58466c9e0866e691d62632935a0c5f51b0ac32bd86a1087c0b53ace4bd300  panel/web_publica.py
b1be3834ad1648b54db03402607620e87bcc7de05375a0f0d7070a813d7ce3a3  panel/red_info.py
cc2751c7c08fb964290b673b9813f0010f2d2125dcdca824ca6921ca0ace6769  deploy/default.toml
168ba5fec640dfb7bdabaef266b5509a7938436e727ae8191d9bed349f030d36  deploy/atomic_xmr-start
917a5c208484ab1907721c0ecd1e32c616df05a249b531e143fc32a75220da5f  deploy/simplex-start
cb0ae7c0b287a69fd95b6f7873b5f47f25112b8fbc7c54cf25761c5995035c20  deploy/asb-start
a651d1389c76f0812704609ce1997ea591146ad4294eeca4843cc2496efa9d84  panel/panel.html
c216e08d86d6b9e17470f62147b68e0383dd87b818b768bf39f642eb9de23525  panel/compra_xmr.py
a44f89ba60c76e852048b7735689c830cb848a0bbee582faa631681b9ddf7cb2  panel/compra.html
200f66da68ed83d6fcb3f995e59b1dc5332eaad953819975e7ff3452e114aa58  bin/atomic_btc-5.1.0.xz
c180f881eab95a89c1117f629e5d2108ae018919916ab7e7cac9f801be8d7e63  bin/atomic_btc-5.1.0.sha256
18d17459ccf3535f796bceded4904342e7bd105026609f1409501cda4f44cab1  panel/style.css
398444decf5672e2044e044ee25c9300c7f129d7053ed24b810a37386366cfdd  panel/nym.py
07b307af1a46dd9dd68754ed7fa1af9951eb6078baf849f0c3bcfe851098a8da  scripts/nym-helper.py
6345afd177c7b510a3d1dd8fe695d4b1250c4a37d85246fb32487169c371dbc0  scripts/instalar-nym.sh
0c6bf9f389a12c92fc20ca878be7324a3d07a37e9f7afa075033ebcb4969b80b  deploy/start
a3efef4cb69d3655975abd65adde5bbe8184eb80e41de386fd920c999eb3df28  panel/avisos.py
edaf98c7c2fff2c889f8fe3f363a64e3de5fb5f19f6a57e9eca21bcd0326e042  panel/avisos_textos.py
7d34df7d138f08b5c0bcad18ca6350e1a5b5e34c61299ae4aae1f8e0887ce773  panel/avisos_panel.py
ce9ad9024f30aa086889477707fc87b766748440bd9a5d34893202f2d8d8c071  panel/avisos-panel.html
0b6bcd941886a5e105de9ae3ad57669accaad7392e4d5dbeb3f6406c6f7e730e  panel/backup.py
fcb70cb5a4f7fdaa9873fab812eb228d3a760bff256de330e762b6219f4f0dde  panel/restoration.py
37b92ee5b17bee070fd2b8bddef0cb92a89f355570c9cfaf10d9f2fd6fdf105b  panel/retiradas.py
a14188f93f363ceb950619e58aa3794f1d758a2af2767752ef0dc6b28a89be91  panel/status_cache.py
6a2bf2612a06e1b780e28bf4282cd5af5a83c7088f05c98590efa92438b96036  panel/withdrawals.py
32b50ac3381a899890c21a106413c382b71522befaaf1d371225af78b189e741  panel/avisos.html
073830270f27c82a9cfe08bd1fb56ab56c27b062f5fd1606f0a4787f4dc90494  panel/identity.html
ecd21039402ec4089b5b7b5e878de36e432ff3ddbe6638c685ffd6ec3faf93bb  panel/login.html
8551abf252f2b1afaba12d591c6c35829bf778598a43d31ecfe0bfe5598bd83e  panel/node.html
c94d891d36bd3a67f1aeb711cde06a904e8590bc36e03885fd9b1db7ec7a3925  panel/swaps.html
7c32de6736ebba836b6a22034de5a0dd9bdd3be79f27096f8eaae5820d232250  panel/wallets.html
0419068f4fa753366491c9dbd2af639604c472aa7bdf2c15e4696eb882060d4c  panel/precios.html
10944c00b97bd0cdeec480eda759b4b5a7371ad9d495f642f2fc05b3b44bff10  panel/exportar.py
466adac88f47078b5d15627a49c02771348e1331882b757fde45b05d9ae7f7eb  panel/wallet_export.py
530fd59b0a026aff61868e14717d27e35498c1161a1f4fb5dc100013c7fd618e  panel/rendezvous.py
8adb9a1b1fc9318995ae5befef26ea35e7fda142adfdd4716004de425f8a8fc7  panel/ajustes.py
bec10b69e69f8200c45775beb3f47b60cc330a12e0585b7da8219a786b7ba312  panel/xmr_retiro.py
19ecabb0e56dd6cefdc3cc0ec1460ac024e3927ef49e57b6a17b53dedfdaa8b9  panel/pasos.py
313a063c77327a211bf97de92d6e4df000d4258d6e457b4a69bb605807667f3b  panel/recogida.py
f28bcefdf1823498c1c3b3d7d6a0ef1360786f04bea2940d8f1ab315bebd8ca8  panel/swap_detalle.py
fba7698d26699bc33544889c46216974ed09da88bd2b5c0112751398cde34aac  panel/timeline.js
cd229aa2e30bc4296cd8ed7047a2555eaceeffec2df3c5797935600482636bf3  panel/charts.js
e41b6472758ab79c90c4024d5380f9645a273e552c66891c2b42e9a63d54378d  panel/swap_stats.py
b091201cbeb98f03543db529a4f1d4af329aaf851416f24600c73c0aa4098f0a  panel/swaps-estadisticas.html
f98a498da5bed635dda9d991ea8f4867f30ef137afd2dea63948a1fae7a46260  panel/rotacion.py
5b0a9ebdd9f3a440bbaf74d270369c15b3e526b2e9e4750a9461c23e7da930ab  panel/autoprueba.py
7d2c18b6820685dbc4e2316132359236a5646054be7cb2e34bf3805bba2a6f95  panel/tor_panel.py
fded2dbc2c8442ab7a1402a52e992ed077dc1eabfb92407a4f5088cccc4f7cff  deploy/tor-start
80756f4565c05f73d09326ae0ddeae828a1382ec8741382a831632cc96792f7d  deploy/torrc
d1ff66508fa1814c906788dc65e98246aeb84d7b84f5645cd7729c2e8b2f3f69  panel/i18n.js
7d116822c2b5be6d9683484562d9969ce0d3cbe7fa9e05e16e4fa74453d50dc3  panel/i18n.py
5cc79d083d2b163d00be6998d9df0375114e80aece0ab7515521aaf95699d494  panel/i18n/es.json
a5b6b5a61202bac3858921fda034925abe29a43a798a49c98d19b89dd897e290  panel/i18n/en.json
911760c4cf1cb5cadd8d7f55cc6387b0182eb8944e78256ef5276e3dcc9c6072  panel/btc_spend.py
8b3886fd2fdada09d9d8271f17803a9e567ec7625e7702cc448b00ac31c9d707  panel/captcha.py
65a809e50dbd0d551e4c758c8d0002dbb8d70427877d39d2ec9731e60078745e  panel/exploradores.py
fd344db8189b7941e2c0fc569e2a793e78dfe280d97f182cde664d4dda1848c7  panel/gpu_remote.py
66febd30fd039baca88077d6cb909c396f2fe788fef58d138ae689cd8c8ff8ec  panel/simplex_client.py
ecb236e4e0faddb9362f25d0f7e0e9419b6c06ae5fd8e5ed8f19bd64a380ac8a  panel/tls_cert.py
e7015a656918b85115370fedf80d09b16244d0e7131747b121c9c284dfd9613e  panel/vanity_core.py
5f88662dc7eae4ded4ad1d446ea6303ca651639510e4f267eee0b62a6fb4d748  panel/vanity_worker.py'
  files="deploy/setup.html deploy/firstboot.py panel/service.py panel/config.html panel/conexiones.py panel/panel.py panel/precios.py panel/mercado.html scripts/instalar-asb.sh panel/updates.html panel/nav.js panel/conexiones.html panel/logs.html panel/index.html deploy/VERSION deploy/update.py deploy/atomic-market-update.path deploy/atomic-market-update.service panel/datos.py panel/web_publica.py panel/red_info.py deploy/default.toml deploy/atomic_xmr-start deploy/simplex-start deploy/asb-start panel/panel.html panel/compra_xmr.py panel/compra.html bin/atomic_btc-5.1.0.xz bin/atomic_btc-5.1.0.sha256 panel/style.css panel/nym.py scripts/nym-helper.py scripts/instalar-nym.sh deploy/start panel/avisos.py panel/avisos_textos.py panel/avisos_panel.py panel/avisos-panel.html panel/backup.py panel/restoration.py panel/retiradas.py panel/status_cache.py panel/withdrawals.py panel/avisos.html panel/identity.html panel/login.html panel/node.html panel/swaps.html panel/wallets.html panel/precios.html panel/exportar.py panel/wallet_export.py panel/rendezvous.py panel/ajustes.py panel/xmr_retiro.py panel/pasos.py panel/recogida.py panel/swap_detalle.py panel/timeline.js panel/charts.js panel/swap_stats.py panel/swaps-estadisticas.html panel/rotacion.py panel/autoprueba.py panel/tor_panel.py deploy/tor-start deploy/torrc panel/i18n.js panel/i18n.py panel/i18n/es.json panel/i18n/en.json panel/btc_spend.py panel/captcha.py panel/exploradores.py panel/gpu_remote.py panel/simplex_client.py panel/tls_cert.py panel/vanity_core.py panel/vanity_worker.py"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  if ! (cd "$target" && printf '%s\n' "$setup_hashes" | sha256sum --check --status); then
    mkdir "$tmp/deploy" "$tmp/panel" "$tmp/panel/i18n" "$tmp/scripts" "$tmp/bin"
    for file in $files; do
      curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.76/$file" -o "$tmp/$file"
    done
    (cd "$tmp" && printf '%s\n' "$setup_hashes" | sha256sum --check --status)
    install -d -m 755 "$target/panel/i18n"
    for file in $files; do
      mode=644
      case "$file" in scripts/*.sh) mode=755;; esac
      install -m "$mode" "$tmp/$file" "$target/$file.new"
      mv -f "$target/$file.new" "$target/$file"
    done
    refresh_setup=1
  fi
  runuser -u atomic-market -- install -d -m 700 /var/lib/atomic-market/panel/i18n
  for file in service.py config.html conexiones.py nym.py panel.py precios.py mercado.html updates.html nav.js conexiones.html logs.html index.html datos.py web_publica.py red_info.py panel.html compra_xmr.py compra.html style.css avisos.py avisos_textos.py avisos_panel.py avisos-panel.html backup.py restoration.py retiradas.py status_cache.py withdrawals.py avisos.html identity.html login.html node.html swaps.html wallets.html precios.html exportar.py wallet_export.py rendezvous.py ajustes.py xmr_retiro.py pasos.py recogida.py swap_detalle.py timeline.js charts.js swap_stats.py swaps-estadisticas.html rotacion.py autoprueba.py tor_panel.py i18n.js i18n.py i18n/es.json i18n/en.json btc_spend.py captcha.py exploradores.py gpu_remote.py simplex_client.py tls_cert.py vanity_core.py vanity_worker.py; do
    live=/var/lib/atomic-market/panel/$file
    if ! cmp -s "$target/panel/$file" "$live"; then
      runuser -u atomic-market -- install -m 600 "$target/panel/$file" "$live.new"
      runuser -u atomic-market -- mv -f "$live.new" "$live"
      refresh_setup=1
    fi
  done
  asb_hash='826c2f79aebef0bcac40ef6bbf2696f982480cdbd968a12c0d29fbd6305d8318  atomic_xmr'
  if ! (cd "$target/bin" && printf '%s\n' "$asb_hash" | sha256sum --check --status); then
    curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.76/bin/atomic_xmr-amd64.xz" -o "$tmp/atomic_xmr.xz"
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
