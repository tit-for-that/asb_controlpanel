#!/bin/sh
set -eu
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
repo=${ATOMIC_REPO:-tit-for-that/asb_controlpanel}
[ "$(id -u)" = 0 ] || { msg 'Ejecuta el instalador como root dentro del LXC.' 'Run the installer as root inside the LXC.' >&2; exit 1; }
[ "$(dpkg --print-architecture)" = amd64 ] && [ -d /run/systemd/system ] || { msg 'Se necesita Linux amd64 con systemd.' 'Linux amd64 with systemd is required.' >&2; exit 1; }
refresh_setup=0
if [ ! -e /etc/systemd/system/atomic-market.service ]; then
  export DEBIAN_FRONTEND=noninteractive
  if [ "$#" -eq 1 ] && { [ ! -f "$1" ] || [ ! -f "$1.sha256" ]; }; then
    msg "Faltan $1 o $1.sha256 en esta carpeta." "$1 or $1.sha256 is missing from this folder." >&2; exit 1
  fi
  msg '[1/4] Instalando los paquetes de Debian…' '[1/4] Installing the Debian packages…'
  apt-get update -qq
  apt-get install -y --no-install-recommends curl ca-certificates openssl iproute2 python3 python3-tomlkit python3-cryptography supervisor xz-utils procps gpg </dev/null
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  base="https://github.com/$repo/releases/download/v1.0.83"
  msg '[2/4] Descargando y comprobando Atomic Market…' '[2/4] Downloading and checking Atomic Market…'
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
      *) [ ! -e "/usr/local/bin/$name" ] && [ ! -L "/usr/local/bin/$name" ] || { msg "Ya existe /usr/local/bin/$name. Usa un LXC dedicado." "/usr/local/bin/$name already exists. Use a dedicated LXC." >&2; exit 1; } ;;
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
  setup_hashes='354c9ee4f9b246cf0c61e6dfa2416b87bde622d44972c64610ea46d0d78b1c76  deploy/setup.html
6600b529646d4ba382ba91f7d7ad458e96081bd55824512ce02011a3cba73f61  deploy/firstboot.py
620e10c84f4b4298a5e1a94508b90bc60e437c486cff326dcf81bf25614fe036  panel/service.py
fa2b8d1c21dcda2ba6a3611b6afa7d2408bea0b0e027c386aaac914a1b4d72aa  panel/config.html
70d5ea97bfc9bb2fa17f0d12c15539a81de4ed1516cac6ab212b3fe77e670e93  panel/conexiones.py
c33f831cdfad7d6d20e14d2a327eafa2bd0951d62964a3ac3d3f2f1508aad2d1  panel/panel.py
69fc075aaf643f941f7b23a29c9acda090a1ba7033074e8daf9e4dcb282668dd  panel/precios.py
a8f2c4fa2cb1c6bbad362288b54f971338c48de61c0f1b2435ad25c4b6c2c0b0  panel/mercado.html
e4ee04a430b0f16b8d9734f395003964bd819bddabeaea137786e661eb833815  scripts/instalar-asb.sh
b68a4c2fc8d90872f0e86289b21392147423e3624724f25c74eaad91f035f9f6  panel/updates.html
f9e7b644bd61b4294975a0a3000a820f41bc0231526dbe427879b4b7f33fb15c  panel/nav.js
c853810b37b80bf5ca4fd6226af4d03fb0534e6478144f5158a1af23381f6028  panel/conexiones.html
a9b4bff1629ad5427617431cfbabc14cb68453b06974928ae88cef3ab63cf17d  panel/logs.html
a6cc4db657169bf9db66f2e8746386ad48af0533c172954d05b66e60bcf5c32d  panel/index.html
530fe3e3f5ab712df12d72e054f1107a8b4be2856435f9e7f1bd3d1f02ac18ec  deploy/VERSION
67c78be927d21f1e4a2d8d13c62499951d001e295533291be4dbf9461c4e3561  deploy/update.py
1b184f475e3b9fef812bee899571cc9197bf693c30105d8000462abddc7c5b34  deploy/atomic-market-update.path
5fbc06fde9ea85020508b76a1a384924bee7bb97401da6001f76448cd3254cf0  deploy/atomic-market-update.service
002686c14d5acb7cd09381f09c17cc64f87ef49a1fcc7ae934e39335df049a56  panel/datos.py
ada58466c9e0866e691d62632935a0c5f51b0ac32bd86a1087c0b53ace4bd300  panel/web_publica.py
e6c7250458b514d3a7069d653b2e97afdcb8e5d0d057d4de6b63dc9f84495af3  panel/red_info.py
cc2751c7c08fb964290b673b9813f0010f2d2125dcdca824ca6921ca0ace6769  deploy/default.toml
168ba5fec640dfb7bdabaef266b5509a7938436e727ae8191d9bed349f030d36  deploy/atomic_xmr-start
5dd7c76e4bcdcdfbed5f1ef0114426b24a0d5629752d418da82d59204402488b  deploy/simplex-start
cb0ae7c0b287a69fd95b6f7873b5f47f25112b8fbc7c54cf25761c5995035c20  deploy/asb-start
80f9402fcf56ce8deebed2b652e5771327524e29a39e9decb302aa967f9f0695  panel/panel.html
9c61eebdf0d1dee6e428b8520fcae3c8c2d2afac717b2e5b1e8e9663661f95cb  panel/compra_xmr.py
7f22f0fdb32b49124982443107ef582b292d2482e82a6b6ff780475a16e40e67  panel/compra.html
200f66da68ed83d6fcb3f995e59b1dc5332eaad953819975e7ff3452e114aa58  bin/atomic_btc-5.1.0.xz
c180f881eab95a89c1117f629e5d2108ae018919916ab7e7cac9f801be8d7e63  bin/atomic_btc-5.1.0.sha256
18d17459ccf3535f796bceded4904342e7bd105026609f1409501cda4f44cab1  panel/style.css
f99d2b786f05e695f7a1111861010d731cf5062c4b58fc0f0b0bbfc7a3242c3a  panel/nym.py
07b307af1a46dd9dd68754ed7fa1af9951eb6078baf849f0c3bcfe851098a8da  scripts/nym-helper.py
3217e233ab91cf74f69b4b5689ead8f0ed300f7229b9a2388d24d1b410b18b4c  scripts/instalar-nym.sh
0c6bf9f389a12c92fc20ca878be7324a3d07a37e9f7afa075033ebcb4969b80b  deploy/start
a30abb81b4d592108469a547715c651564208d98b64bb3a982cb2fbc85daa581  panel/avisos.py
259254404cab229e7aa95b7c4486103247d2ba01b41c7cf6a8b26f1ff5dbb723  panel/avisos_textos.py
6edc9053d954762a265da588a50f3efaa1747173be6b9e3a1cbe7268e969b8e0  panel/avisos_panel.py
712b67aa26a09f8059656137dc24b5d0f752e64cc280d2517c1052b3e13f3611  panel/avisos-panel.html
7f2799b63c64f0cb349f57aa4894423f60d84a1021b722ea9a8eeb5badef00f9  panel/backup.py
b43f8f2575f60a1cdc15622075c46916b723d128f2fee907611e65d4c409edbe  panel/nas.py
fcb70cb5a4f7fdaa9873fab812eb228d3a760bff256de330e762b6219f4f0dde  panel/restoration.py
d2a6bb6bf06071627105e2308cb289665edab5cc05b3d1d044d294f1008020c3  panel/retiradas.py
a14188f93f363ceb950619e58aa3794f1d758a2af2767752ef0dc6b28a89be91  panel/status_cache.py
1a093978a81195c957b464ba7a05456176bf90637d26834b1288d10e510fcd50  panel/withdrawals.py
1584883fd9c611b1a319a9b9bd6b88fe611d7a80e6188724fe323a7ce2041a92  panel/avisos.html
95e684a03dc4894825011e7e0cc0d3b8572baa34e1813e3475cb864f161dd9d4  panel/identity.html
f3b99ec1caba8e02564c652d178f8287dab14bbb6507d0c6271eb57dfbdb2bb9  panel/login.html
7096d16880c8c21a2abf271d553b97b4de21f49d1099010bb6546b5c9d973694  panel/node.html
5525a28bcb55cfe9194d9e7be91ff2048478e1f8588172d4172f3e46519a0dff  panel/swaps.html
c80c0ccb2286c347c99985077e4e4fa8036e4695b404ad581eec487f6cad250e  panel/wallets.html
3c5485667ae4592d02ceef42fcc1ccca3a20e0205a0b762ea0e4940c43bba584  panel/precios.html
707433fb45ef6bb535e14f99dde70b6a4357b083293f6565e287882e640a298e  panel/exportar.py
a5320e91906a709609580dfe159b3096d2ac7c7654a5ba5068092f3eb418a42b  panel/wallet_export.py
4d3d1298f8f6673fa7b48d6a3aba07ad2d52ef71c84d8c1163ee49ef1f29dd3c  panel/rendezvous.py
9254eb1e527a1ff83b5a956ade39c54867a33e09274589de3cae1e33c88584d2  panel/ajustes.py
a593966ad9e9a7ceeaea9d9a9b5d814d509dfb3467974ab284792adccd204553  panel/xmr_retiro.py
19ecabb0e56dd6cefdc3cc0ec1460ac024e3927ef49e57b6a17b53dedfdaa8b9  panel/pasos.py
313a063c77327a211bf97de92d6e4df000d4258d6e457b4a69bb605807667f3b  panel/recogida.py
f28bcefdf1823498c1c3b3d7d6a0ef1360786f04bea2940d8f1ab315bebd8ca8  panel/swap_detalle.py
fba7698d26699bc33544889c46216974ed09da88bd2b5c0112751398cde34aac  panel/timeline.js
cd229aa2e30bc4296cd8ed7047a2555eaceeffec2df3c5797935600482636bf3  panel/charts.js
e41b6472758ab79c90c4024d5380f9645a273e552c66891c2b42e9a63d54378d  panel/swap_stats.py
428cd2b2142c0dc9f9a959274b3f82132d2b9cd287c2d5803395c0c1fb7eaffe  panel/swaps-estadisticas.html
131ce4d9c088c1db4d4bf0642ea0fc238ebcf085f3c7a116025e63bd2448562c  panel/rotacion.py
191116970d03f10580a8c409bced0c9860ac075c2d357ed48ea3d83d882d9299  panel/autoprueba.py
2c9bdb224515bb39f02f24832bc408b32f732f8dac159825b61744ff56d906f3  panel/tor_panel.py
fded2dbc2c8442ab7a1402a52e992ed077dc1eabfb92407a4f5088cccc4f7cff  deploy/tor-start
80756f4565c05f73d09326ae0ddeae828a1382ec8741382a831632cc96792f7d  deploy/torrc
f49feedd16117a796684e8903e689714851f2e363a14006eeea21a48ab5d4338  panel/i18n.js
762de0e3358b28ca705315404279baaedd9638ab64bfe28821f4f84ccc6969aa  panel/i18n.py
01c8ed0f44a3cf2bcf4d8f283c4a721248de48ec71589859a31dbd5069bcf712  panel/i18n/es.json
1ce9c1019c500cab3c510aaa00a83036009818e349f3bbcc61f600cae89f9fca  panel/i18n/en.json
3d5788c4cc6d542cbf9eed5a5a62f56e0d6834d9659fb5df9dbfe56e4761e953  panel/btc_spend.py
8b3886fd2fdada09d9d8271f17803a9e567ec7625e7702cc448b00ac31c9d707  panel/captcha.py
e09f7b5571917e8e24d042ec159025ef3132848a7589db191a0d89ac9d430ff9  panel/criptonodo.py
65a809e50dbd0d551e4c758c8d0002dbb8d70427877d39d2ec9731e60078745e  panel/exploradores.py
fd344db8189b7941e2c0fc569e2a793e78dfe280d97f182cde664d4dda1848c7  panel/gpu_remote.py
256e199f7c16c8660a31b7f1dd18424996833b8a7cf7c95750a05bfb4e8ce1cd  panel/simplex_client.py
bd023623c6afe9cb954fa1094d049ae9ba43f46da95499adcc094854930d940f  panel/tls_cert.py
e7015a656918b85115370fedf80d09b16244d0e7131747b121c9c284dfd9613e  panel/vanity_core.py
eb16ca4dfb2f449ca65bd47a2120fde207667f11b0ac756ed31c39192486f186  panel/vanity_worker.py
43018fc69c77ee0f863254eb593b1ed3d97a4a51ee23a452583ed26334ac8e2a  panel/tls/generar-certs.sh
527f3541bacd91d299471898ec79367c20ed1a4a5be277c4045b36a31b4cc864  scripts/restaurar-backup.sh
a64adeea2335242bcc864685f2acaa8eee99eb49bf8c6173cf652b9cdf2ee0e8  scripts/importar-btc-macos.sh'
  files="deploy/setup.html deploy/firstboot.py panel/service.py panel/config.html panel/conexiones.py panel/panel.py panel/precios.py panel/mercado.html scripts/instalar-asb.sh panel/updates.html panel/nav.js panel/conexiones.html panel/logs.html panel/index.html deploy/VERSION deploy/update.py deploy/atomic-market-update.path deploy/atomic-market-update.service panel/datos.py panel/web_publica.py panel/red_info.py deploy/default.toml deploy/atomic_xmr-start deploy/simplex-start deploy/asb-start panel/panel.html panel/compra_xmr.py panel/compra.html bin/atomic_btc-5.1.0.xz bin/atomic_btc-5.1.0.sha256 panel/style.css panel/nym.py scripts/nym-helper.py scripts/instalar-nym.sh deploy/start panel/avisos.py panel/avisos_textos.py panel/avisos_panel.py panel/avisos-panel.html panel/backup.py panel/nas.py panel/restoration.py panel/retiradas.py panel/status_cache.py panel/withdrawals.py panel/avisos.html panel/identity.html panel/login.html panel/node.html panel/swaps.html panel/wallets.html panel/precios.html panel/exportar.py panel/wallet_export.py panel/rendezvous.py panel/ajustes.py panel/xmr_retiro.py panel/pasos.py panel/recogida.py panel/swap_detalle.py panel/timeline.js panel/charts.js panel/swap_stats.py panel/swaps-estadisticas.html panel/rotacion.py panel/autoprueba.py panel/tor_panel.py deploy/tor-start deploy/torrc panel/i18n.js panel/i18n.py panel/i18n/es.json panel/i18n/en.json panel/btc_spend.py panel/captcha.py panel/criptonodo.py panel/exploradores.py panel/gpu_remote.py panel/simplex_client.py panel/tls_cert.py panel/vanity_core.py panel/vanity_worker.py panel/tls/generar-certs.sh scripts/restaurar-backup.sh scripts/importar-btc-macos.sh"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  if ! (cd "$target" && printf '%s\n' "$setup_hashes" | sha256sum --check --status); then
    mkdir "$tmp/deploy" "$tmp/panel" "$tmp/panel/i18n" "$tmp/panel/tls" "$tmp/scripts" "$tmp/bin"
    for file in $files; do
      curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.83/$file" -o "$tmp/$file"
    done
    (cd "$tmp" && printf '%s\n' "$setup_hashes" | sha256sum --check --status)
    install -d -m 755 "$target/panel/i18n" "$target/panel/tls"
    for file in $files; do
      mode=644
      case "$file" in *.sh) mode=755;; esac
      install -m "$mode" "$tmp/$file" "$target/$file.new"
      mv -f "$target/$file.new" "$target/$file"
    done
    refresh_setup=1
  fi
  runuser -u atomic-market -- install -d -m 700 /var/lib/atomic-market/panel/i18n
  for file in service.py config.html conexiones.py nym.py panel.py precios.py mercado.html updates.html nav.js conexiones.html logs.html index.html datos.py web_publica.py red_info.py panel.html compra_xmr.py compra.html style.css avisos.py avisos_textos.py avisos_panel.py avisos-panel.html backup.py nas.py restoration.py retiradas.py status_cache.py withdrawals.py avisos.html identity.html login.html node.html swaps.html wallets.html precios.html exportar.py wallet_export.py rendezvous.py ajustes.py xmr_retiro.py pasos.py recogida.py swap_detalle.py timeline.js charts.js swap_stats.py swaps-estadisticas.html rotacion.py autoprueba.py tor_panel.py i18n.js i18n.py i18n/es.json i18n/en.json btc_spend.py captcha.py criptonodo.py exploradores.py gpu_remote.py simplex_client.py tls_cert.py vanity_core.py vanity_worker.py; do
    live=/var/lib/atomic-market/panel/$file
    if ! cmp -s "$target/panel/$file" "$live"; then
      runuser -u atomic-market -- install -m 600 "$target/panel/$file" "$live.new"
      runuser -u atomic-market -- mv -f "$live.new" "$live"
      refresh_setup=1
    fi
  done
  asb_hash='826c2f79aebef0bcac40ef6bbf2696f982480cdbd968a12c0d29fbd6305d8318  atomic_xmr'
  if ! (cd "$target/bin" && printf '%s\n' "$asb_hash" | sha256sum --check --status); then
    curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.83/bin/atomic_xmr-amd64.xz" -o "$tmp/atomic_xmr.xz"
    xz -dc "$tmp/atomic_xmr.xz" > "$tmp/atomic_xmr"
    (cd "$tmp" && printf '%s\n' "$asb_hash" | sha256sum --check --status)
    install -m 755 "$tmp/atomic_xmr" "$target/bin/atomic_xmr.new"
    mv -f "$target/bin/atomic_xmr.new" "$target/bin/atomic_xmr"
    msg 'atomic_xmr actualizado. Si ya estaba en marcha, aplica el cambio con Reiniciar atomic_xmr en el panel.' \
      'atomic_xmr updated. If it was already running, apply the change with Restart atomic_xmr in the panel.'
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
msg '[3/4] Instalando los componentes (monero-wallet-cli, SimpleX, Tor…). Son unos cientos de MB: si getmonero.org va lento, puede tardar 10 minutos o más.' \
  '[3/4] Installing the components (monero-wallet-cli, SimpleX, Tor…). A few hundred MB: if getmonero.org is slow, it can take 10 minutes or more.'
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
# smbclient y python3-paramiko de Debian para la copia en el NAS (Configuración → Panel → Backups): clientes SMB y SFTP
# en espacio de usuario (no se monta nada). Sin conexión no es grave: el panel lo vuelve a pedir.
python3 -I /opt/atomic-market/deploy/update.py nas || true
# Under systemd stdout can be a journal socket. Supervisor opens the log by
# pathname, which works for Docker pipes but fails with ENXIO on that socket.
conf=/opt/atomic-market/deploy/supervisord.conf
if grep -qx 'stdout_logfile=/dev/stdout' "$conf"; then
  sed -i 's@^stdout_logfile=/dev/stdout$@stdout_logfile=/var/lib/atomic-market/panel.log@; s/^stdout_logfile_maxbytes=0$/stdout_logfile_maxbytes=2MB/' "$conf"
fi
msg '[4/4] Arrancando el panel…' '[4/4] Starting the panel…'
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
printf '\n'
if [ -s /var/lib/atomic-market/setup-token ]; then
  url="$url#$(cat /var/lib/atomic-market/setup-token)"
  msg 'Listo. Falta crear la contraseña: abre el enlace entero, también lo que va detrás de #.' \
    'Done. The password is still to be created: open the full link, including everything after the #.'
fi
msg "Abre en tu red local: $url" "Open on your local network: $url"
msg 'El navegador avisará del certificado la primera vez: lo emite el propio panel. Elige Avanzado → Continuar.' \
  'The browser will warn about the certificate the first time: the panel issues its own. Choose Advanced → Continue.'
