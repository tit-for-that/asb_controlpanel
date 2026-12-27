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
  base="https://github.com/$repo/releases/download/v1.0.98"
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
  setup_hashes='5c065da1dd8e5aaa334532aac6484bea028e3a07d6512f240f7761598e7fbe89  deploy/setup.html
6600b529646d4ba382ba91f7d7ad458e96081bd55824512ce02011a3cba73f61  deploy/firstboot.py
620e10c84f4b4298a5e1a94508b90bc60e437c486cff326dcf81bf25614fe036  panel/service.py
d61e4b7ce4925a2b29f5647daf46c25d19f2c98e0cf7b2a29b1e662b817d73f4  panel/config.html
70d5ea97bfc9bb2fa17f0d12c15539a81de4ed1516cac6ab212b3fe77e670e93  panel/conexiones.py
4daeb91578fa8021f67873ccda4ccb88a181665850ec4cd070c79b9ec9822e18  panel/panel.py
e5cb561fc0149f274b0f66e1c7b8d26ff4fee0c5778d9b2cb0b242bc71a1425c  panel/precios.py
4ca7d9deefb7dda3be70db720679a0b0ed80e610120ca593bccdad5637294291  panel/mercado.html
e4ee04a430b0f16b8d9734f395003964bd819bddabeaea137786e661eb833815  scripts/instalar-asb.sh
22796f32fd208b666026660f8f06864d89140a8507cd8c4f458711603d02eac0  panel/updates.html
868a03f203acf5c006583f658e496b06860429185892d4d973e47966592eeb90  panel/nav.js
3cc7c492ae3671e0cb340db9e70e003adcc5ff9b38a04a81d1ff0e51437a1d90  panel/conexiones.html
1a446d70961b7c1bdeb1332581a22eb7a7904984dcf84cbb79d063bbacf47015  panel/logs.html
03e542657253e7fc7f8a51a99756c3d8f936b679b553f96b147ccc6d90881832  panel/index.html
5960b623a4a9cb794a1616059aee30fd8d84cdc376ccc96f8c903bc5323cb4f5  deploy/VERSION
f832889d33093b60f49621484c9ea2b2556f0ed2622f63dc12177e5275a71e89  deploy/update.py
1b184f475e3b9fef812bee899571cc9197bf693c30105d8000462abddc7c5b34  deploy/atomic-market-update.path
5fbc06fde9ea85020508b76a1a384924bee7bb97401da6001f76448cd3254cf0  deploy/atomic-market-update.service
17ceb3fddb991cdbb81164c8722f576e2571bec4bb08b49432566d4040140521  panel/datos.py
ada58466c9e0866e691d62632935a0c5f51b0ac32bd86a1087c0b53ace4bd300  panel/web_publica.py
e6c7250458b514d3a7069d653b2e97afdcb8e5d0d057d4de6b63dc9f84495af3  panel/red_info.py
cc2751c7c08fb964290b673b9813f0010f2d2125dcdca824ca6921ca0ace6769  deploy/default.toml
168ba5fec640dfb7bdabaef266b5509a7938436e727ae8191d9bed349f030d36  deploy/atomic_xmr-start
5dd7c76e4bcdcdfbed5f1ef0114426b24a0d5629752d418da82d59204402488b  deploy/simplex-start
cb0ae7c0b287a69fd95b6f7873b5f47f25112b8fbc7c54cf25761c5995035c20  deploy/asb-start
d5e1e920d1e7bf85b4d8e409592b20ae0955f6add44eafd780331579ecdb11bb  panel/panel.html
6577d4b97d7493e21140ca3f9314c38b0334a64ae0610c18a9ca2a88181eb346  panel/compra_xmr.py
8539ed81a51dbb610ac05befe11abfbe9ac804f460c2e2bdfb2e147b51b14e15  panel/diag_rendezvous.py
cdf3d607fa6459289cd452e56637af4dcf4c48f2850f514dfad8bfdd82bdce79  panel/compra.html
8014c1da9820665fa70ecacccbc4f7543fbe7e7292a29817b23155f050dfc3a2  bin/atomic_btc-5.1.0.xz
2851b8ea4494e578675b74f3c20a50420fb6ec32b7e0af54ab5efa12b0eb286d  bin/atomic_btc-5.1.0.sha256
2dff63ec92e09d31b34c251f7aeb0db516ad4021de210df9b94cbf07ab7d1d64  panel/style.css
8262a5b852ffe07189a8b6d4cd31bb470574f2104f0b986d0ea8121b028eff78  panel/nym.py
07b307af1a46dd9dd68754ed7fa1af9951eb6078baf849f0c3bcfe851098a8da  scripts/nym-helper.py
3217e233ab91cf74f69b4b5689ead8f0ed300f7229b9a2388d24d1b410b18b4c  scripts/instalar-nym.sh
0c6bf9f389a12c92fc20ca878be7324a3d07a37e9f7afa075033ebcb4969b80b  deploy/start
e85c1598a1ac35c6038e56c7f577bf7e5c9446c275be0cee437310bfd84a8baf  panel/avisos.py
20bb1767c1a91bb0e67e417c4a4c58b2dce37b75202b19ee73e49212dd355022  panel/avisos_textos.py
6edc9053d954762a265da588a50f3efaa1747173be6b9e3a1cbe7268e969b8e0  panel/avisos_panel.py
27ecbf771e95364ff1db3bef009013f8b67e9659bce5e87ffda1d55a96004cd2  panel/avisos-panel.html
7f2799b63c64f0cb349f57aa4894423f60d84a1021b722ea9a8eeb5badef00f9  panel/backup.py
b43f8f2575f60a1cdc15622075c46916b723d128f2fee907611e65d4c409edbe  panel/nas.py
fcb70cb5a4f7fdaa9873fab812eb228d3a760bff256de330e762b6219f4f0dde  panel/restoration.py
d2a6bb6bf06071627105e2308cb289665edab5cc05b3d1d044d294f1008020c3  panel/retiradas.py
a14188f93f363ceb950619e58aa3794f1d758a2af2767752ef0dc6b28a89be91  panel/status_cache.py
1a093978a81195c957b464ba7a05456176bf90637d26834b1288d10e510fcd50  panel/withdrawals.py
f5aa4e54aae3d96c95a86a4b6c270890d606be5b271fcac65a0512cd281bb68e  panel/avisos.html
0b59abee2495dfe4f94c72084606060f6c4aae1b03445b7eeedcb608dcd5b6ac  panel/identity.html
565cd0f8f03fed925f40de06cf28cc7a1ec1dc8b25cac5e76eef19b44ca7aeb5  panel/login.html
02e9cda112dba5ac08c42fe04c3f6f1b738f43d3b7b716e07df6e5530fd8c7f5  panel/node.html
1e60ecd464b53c518948ff901e286b29aac3c0e11f658963ddef3817f6d56e9c  panel/swaps.html
03200f010889012d8ff3bf3327e67bf178b1fb4c46b5fa3e424ba0201b727011  panel/wallets.html
fa81dcbe0a2902bb1512e8315c36281f6dd3e377eeb4f3972536a43186190921  panel/precios.html
707433fb45ef6bb535e14f99dde70b6a4357b083293f6565e287882e640a298e  panel/exportar.py
a5320e91906a709609580dfe159b3096d2ac7c7654a5ba5068092f3eb418a42b  panel/wallet_export.py
fc65aa5ca066ab397e5a4ad6335dc45ae7d6b96cb4eea4c44493304006e8978f  panel/rendezvous.py
0b66020c2afca7a66472cb19116dc3c44588a10b4b6dd16b1d229e9a83632086  panel/ajustes.py
a593966ad9e9a7ceeaea9d9a9b5d814d509dfb3467974ab284792adccd204553  panel/xmr_retiro.py
19ecabb0e56dd6cefdc3cc0ec1460ac024e3927ef49e57b6a17b53dedfdaa8b9  panel/pasos.py
313a063c77327a211bf97de92d6e4df000d4258d6e457b4a69bb605807667f3b  panel/recogida.py
f28bcefdf1823498c1c3b3d7d6a0ef1360786f04bea2940d8f1ab315bebd8ca8  panel/swap_detalle.py
fba7698d26699bc33544889c46216974ed09da88bd2b5c0112751398cde34aac  panel/timeline.js
cd229aa2e30bc4296cd8ed7047a2555eaceeffec2df3c5797935600482636bf3  panel/charts.js
e41b6472758ab79c90c4024d5380f9645a273e552c66891c2b42e9a63d54378d  panel/swap_stats.py
fdaa863bfec113c7a685be8f1835160b1a97f1f2fc1536a3292bba57e226d260  panel/swaps-estadisticas.html
0c29045a345b0fb219f527cd8f3a94734ccc693b6c39222164a22cdf41e2bffb  panel/contabilidad.py
34d97d53f98ae93ed13e45fbabcde93ca1fc3cf13f717122d932e640ca56cfe7  panel/contabilidad.html
131ce4d9c088c1db4d4bf0642ea0fc238ebcf085f3c7a116025e63bd2448562c  panel/rotacion.py
191116970d03f10580a8c409bced0c9860ac075c2d357ed48ea3d83d882d9299  panel/autoprueba.py
2c9bdb224515bb39f02f24832bc408b32f732f8dac159825b61744ff56d906f3  panel/tor_panel.py
fded2dbc2c8442ab7a1402a52e992ed077dc1eabfb92407a4f5088cccc4f7cff  deploy/tor-start
80756f4565c05f73d09326ae0ddeae828a1382ec8741382a831632cc96792f7d  deploy/torrc
f49feedd16117a796684e8903e689714851f2e363a14006eeea21a48ab5d4338  panel/i18n.js
762de0e3358b28ca705315404279baaedd9638ab64bfe28821f4f84ccc6969aa  panel/i18n.py
cf7590869b69bb558e4a1b1865c300064739c9be712f21990903a78a294ff6d9  panel/i18n/es.json
b44c85901717f8024781b89bc32a58e615e4f5d48506b3c1b316d195e1d22db9  panel/i18n/en.json
3d5788c4cc6d542cbf9eed5a5a62f56e0d6834d9659fb5df9dbfe56e4761e953  panel/btc_spend.py
8b3886fd2fdada09d9d8271f17803a9e567ec7625e7702cc448b00ac31c9d707  panel/captcha.py
ef0ee9a058d6b19a2023acc02253a3c2f4bc3ad76f5601464a7137e1d31c2ddf  panel/criptonodo.py
7a87a4aeb1cdc169abfa4b6a5a25aef6155304dfcbaecefb9875d266afeb28e8  panel/nodo-cripto.html
65a809e50dbd0d551e4c758c8d0002dbb8d70427877d39d2ec9731e60078745e  panel/exploradores.py
fd344db8189b7941e2c0fc569e2a793e78dfe280d97f182cde664d4dda1848c7  panel/gpu_remote.py
256e199f7c16c8660a31b7f1dd18424996833b8a7cf7c95750a05bfb4e8ce1cd  panel/simplex_client.py
bd023623c6afe9cb954fa1094d049ae9ba43f46da95499adcc094854930d940f  panel/tls_cert.py
e7015a656918b85115370fedf80d09b16244d0e7131747b121c9c284dfd9613e  panel/vanity_core.py
eb16ca4dfb2f449ca65bd47a2120fde207667f11b0ac756ed31c39192486f186  panel/vanity_worker.py
43018fc69c77ee0f863254eb593b1ed3d97a4a51ee23a452583ed26334ac8e2a  panel/tls/generar-certs.sh
527f3541bacd91d299471898ec79367c20ed1a4a5be277c4045b36a31b4cc864  scripts/restaurar-backup.sh
a64adeea2335242bcc864685f2acaa8eee99eb49bf8c6173cf652b9cdf2ee0e8  scripts/importar-btc-macos.sh
091f43d2ba46e72633363e4f5c13529bd2e5c49ddf90de01ff4c7a8a6871363b  panel/logos.py
ba70feb960cb7ff3500f4007e73f271acebf8fe04b4ca1cb329956ebfc9de019  panel/favicon.svg
ca495c4f86be8e324f06580086147507b696c4b6b6324ffe33daf84db66904eb  panel/icono-atomo-32.png
e43e534fc912f30524b20c6e4e9f79c466f39685396d4bc2fbec83f523263d5c  panel/icono-atomo-180.png
fc3a430cdcd717f83c400c8620647f94cfd151cd333a15869212a42d4d893038  panel/icono-intercambio-32.png
ec4883a596042f381bfaf2e91a26e1b36b12991093ece903d7a1485532eadb7d  panel/icono-intercambio-180.png
e4c383d7d7907abec554c0c46fcdf282c1428d74d05e50aefa260a3b93ac7b49  panel/icono-hexagono-32.png
9634fa38c02e1aad61d95290c7c84b131f18e9585796bfb46a311238d2db5436  panel/icono-hexagono-180.png
60484fb9ec288a3d2ba5ec52e382fa50b0cf443742b4b301074ef9a61f46b0fc  panel/icono-monero-32.png
d7fb5b8f940bb4572ba62951fd215c47f22f9af99f2554ebeec4cf6e71bcb98f  panel/icono-monero-180.png
60484fb9ec288a3d2ba5ec52e382fa50b0cf443742b4b301074ef9a61f46b0fc  panel/icono-ninguno-32.png
d7fb5b8f940bb4572ba62951fd215c47f22f9af99f2554ebeec4cf6e71bcb98f  panel/icono-ninguno-180.png
c7818a7d04d4c7e2c23e1020ae936bc262e56bd737adced03888b8836e973625  panel/origen_updates.py'
  files="deploy/setup.html deploy/firstboot.py panel/service.py panel/config.html panel/conexiones.py panel/panel.py panel/precios.py panel/mercado.html scripts/instalar-asb.sh panel/updates.html panel/nav.js panel/conexiones.html panel/logs.html panel/index.html deploy/VERSION deploy/update.py deploy/atomic-market-update.path deploy/atomic-market-update.service panel/datos.py panel/web_publica.py panel/red_info.py deploy/default.toml deploy/atomic_xmr-start deploy/simplex-start deploy/asb-start panel/panel.html panel/compra_xmr.py panel/diag_rendezvous.py panel/compra.html bin/atomic_btc-5.1.0.xz bin/atomic_btc-5.1.0.sha256 panel/style.css panel/nym.py scripts/nym-helper.py scripts/instalar-nym.sh deploy/start panel/avisos.py panel/avisos_textos.py panel/avisos_panel.py panel/avisos-panel.html panel/backup.py panel/nas.py panel/restoration.py panel/retiradas.py panel/status_cache.py panel/withdrawals.py panel/avisos.html panel/identity.html panel/login.html panel/node.html panel/swaps.html panel/wallets.html panel/precios.html panel/exportar.py panel/wallet_export.py panel/rendezvous.py panel/ajustes.py panel/xmr_retiro.py panel/pasos.py panel/recogida.py panel/swap_detalle.py panel/timeline.js panel/charts.js panel/swap_stats.py panel/swaps-estadisticas.html panel/contabilidad.py panel/contabilidad.html panel/rotacion.py panel/autoprueba.py panel/tor_panel.py deploy/tor-start deploy/torrc panel/i18n.js panel/i18n.py panel/i18n/es.json panel/i18n/en.json panel/btc_spend.py panel/captcha.py panel/criptonodo.py panel/nodo-cripto.html panel/exploradores.py panel/gpu_remote.py panel/simplex_client.py panel/tls_cert.py panel/vanity_core.py panel/vanity_worker.py panel/tls/generar-certs.sh scripts/restaurar-backup.sh scripts/importar-btc-macos.sh panel/logos.py panel/favicon.svg panel/icono-atomo-32.png panel/icono-atomo-180.png panel/icono-intercambio-32.png panel/icono-intercambio-180.png panel/icono-hexagono-32.png panel/icono-hexagono-180.png panel/icono-monero-32.png panel/icono-monero-180.png panel/icono-ninguno-32.png panel/icono-ninguno-180.png panel/origen_updates.py"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  if ! (cd "$target" && printf '%s\n' "$setup_hashes" | sha256sum --check --status); then
    mkdir "$tmp/deploy" "$tmp/panel" "$tmp/panel/i18n" "$tmp/panel/tls" "$tmp/scripts" "$tmp/bin"
    for file in $files; do
      curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.98/$file" -o "$tmp/$file"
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
  for file in service.py config.html conexiones.py nym.py panel.py precios.py mercado.html updates.html nav.js conexiones.html logs.html index.html datos.py web_publica.py red_info.py panel.html compra_xmr.py diag_rendezvous.py compra.html style.css avisos.py avisos_textos.py avisos_panel.py avisos-panel.html backup.py nas.py restoration.py retiradas.py status_cache.py withdrawals.py avisos.html identity.html login.html node.html swaps.html wallets.html precios.html exportar.py wallet_export.py rendezvous.py ajustes.py xmr_retiro.py pasos.py recogida.py swap_detalle.py timeline.js charts.js swap_stats.py swaps-estadisticas.html contabilidad.py contabilidad.html rotacion.py autoprueba.py tor_panel.py i18n.js i18n.py i18n/es.json i18n/en.json btc_spend.py captcha.py criptonodo.py nodo-cripto.html exploradores.py gpu_remote.py simplex_client.py tls_cert.py vanity_core.py vanity_worker.py logos.py favicon.svg icono-atomo-32.png icono-atomo-180.png icono-intercambio-32.png icono-intercambio-180.png icono-hexagono-32.png icono-hexagono-180.png icono-monero-32.png icono-monero-180.png icono-ninguno-32.png icono-ninguno-180.png origen_updates.py; do
    live=/var/lib/atomic-market/panel/$file
    if ! cmp -s "$target/panel/$file" "$live"; then
      runuser -u atomic-market -- install -m 600 "$target/panel/$file" "$live.new"
      runuser -u atomic-market -- mv -f "$live.new" "$live"
      refresh_setup=1
    fi
  done
  asb_hash='aea31cf7cb7097dd88975d513cd62e11b320488752b6206d019bcb98f4479567  atomic_xmr'
  if ! (cd "$target/bin" && printf '%s\n' "$asb_hash" | sha256sum --check --status); then
    curl -fsSL "https://raw.githubusercontent.com/$repo/v1.0.98/bin/atomic_xmr-amd64.xz" -o "$tmp/atomic_xmr.xz"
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
