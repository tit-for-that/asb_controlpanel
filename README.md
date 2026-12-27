# Atomic Market

Panel web para administrar un maker de intercambios BTC ↔ XMR en tu red local. Incluye atomic_xmr (el maker, antes ASB), atomic_btc (la herramienta para comprar XMR con BTC, antes swap-compra) y un asistente de configuración en español.

## Instalación

### LXC de Proxmox

En un LXC dedicado **Debian 13 amd64**, con systemd, una IPv4 privada y acceso a Internet, ejecuta como root:

```sh
curl -fsSL https://raw.githubusercontent.com/tit-for-that/asb_controlpanel/main/deploy/install.sh | sh
```

Si la plantilla indica `curl: command not found`, instala el cliente con `apt-get update && apt-get install -y curl ca-certificates` y repite el comando. Al terminar aparece **Abre en tu red local** con un enlace del tipo `https://IP-DEL-LXC:8443/#TOKEN`. Abre el enlace completo en el navegador. El token autoriza el primer guardado y caduca al completar el alta. El certificado lo emite la autoridad local del panel: el navegador avisa la primera vez. Si pierdes el enlace, vuelve a ejecutar el instalador o abre `https://IP-DEL-LXC:8443/`, que explica cómo sacarlo.

El asistente escucha en la IPv4 privada detectada. Admite la subred del LXC y todo `192.168.0.0/16`, también después del alta. Por ejemplo, un cliente en `192.168.60.x` puede entrar a un LXC en `192.168.1.x` si hay ruta y el cortafuegos permite TCP 8443 entre ambas redes.

### Docker en Linux amd64

```sh
docker run --pull=always -d --name atomic-market --restart unless-stopped --network host -v atomic-market-data:/var/lib/atomic-market ghcr.io/tit-for-that/atomic-market:latest && docker logs -f atomic-market
```

La consola muestra el enlace del asistente. Se puede salir de los logs con Ctrl+C. `docker pull ghcr.io/tit-for-that/atomic-market:latest` solo descarga la imagen. La red de host permite identificar la subred real del cliente. El panel y el asistente se vinculan a la IPv4 privada detectada y filtran la dirección de origen. Reserva los puertos 8443 y 8090 para el panel y evita publicar el panel mediante un proxy o un reenvío de puertos. El RPC de atomic_xmr escucha en loopback. Conserva el volumen al sustituir el contenedor.

## Primera configuración

1. Crea la contraseña del panel. **Generar** pone una de 32 caracteres a la vista y **Copiar** la lleva a tu gestor. La del RPC de atomic_xmr es interna y se genera sola (ver [Una sola contraseña](#una-sola-contraseña)).
2. Si tienes nodos propios, introduce los servidores Electrum de Bitcoin (uno por línea, con `tcp://` o `ssl://` y puerto) y la URL HTTP(S) del daemon Monero. Marca el daemon como de confianza solo si confías en ese nodo. **Probar** comprueba desde el LXC que responden, que son de Mainnet y su altura. Si dejas las direcciones vacías, se usan la lista Electrum incluida y la selección automática de nodos Monero.
3. Define mínimo, máximo y margen del maker. Las opciones avanzadas incluyen confirmaciones BTC/XMR, escucha P2P, rendezvous, servicio onion con Arti, wormholes, dirección BTC de cobro y propina. Las fuentes de precio se eligen después en **Estado → Precios**.
4. Si ya tienes un `config.toml` de Mainnet, elige **Usar mi config.toml de Mainnet** y súbelo en el mismo formulario. El asistente adapta `data.dir` al LXC y comprueba el archivo con el binario de atomic_xmr antes de guardar. El TOML contiene ajustes; las carteras se guardan aparte.

Tras el alta, cambia los parámetros en **Configuración → Editar configuración** (las listas, como rendezvous, `listen` o servidores Electrum, se editan entrada a entrada) o usa **Editar config.toml** para modificar el archivo completo. **Configuración → Backup → Subir un config.toml** muestra las diferencias y conserva una copia del anterior. En esta importación posterior al alta, el archivo debe mantener la carpeta de datos y las redes de la instalación. Los cambios de atomic_xmr se aplican al reiniciar el servicio con **Reiniciar** en la tarjeta principal de **Estado**, que también ofrece **Detener** e **Iniciar**. Con swaps en curso, Reiniciar no actúa y Detener pide una segunda confirmación. Un atomic_xmr detenido a mano no lo vuelve a arrancar nadie: ni el panel, ni el lanzador, ni el actualizador. Con el atomic_xmr apagado (detenido, caído o arrancando), **Estado** solo muestra su tarjeta con el interruptor, los nodos Monero y Electrum (comprobados por el panel) y todas las carteras con su último saldo conocido. El atomic_btc (**Swaps → BTC → XMR**) va con él: al detener el atomic_xmr se para también (búsqueda de makers y compra en marcha) y, mientras esté apagado, no se puede buscar, comprar ni reanudar; el monedero (saldo, recibir, retirar) y el reembolso a mano siguen disponibles. Si hay compras sin terminar, Detener avisa del plazo de reembolso y pide confirmación; al volver a iniciarlo se reanudan solas.

En el LXC, la configuración está en `/var/lib/atomic-market/asb/config.toml` y los datos del maker en `/var/lib/atomic-market/asb/data/`. La página **Logs** muestra el registro de atomic_xmr. Si falla el arranque del propio panel, Supervisor escribe su salida en `/var/lib/atomic-market/panel.log`.

## Precio de atomic_xmr

atomic_xmr no pide precios a nadie: solo lee el archivo `coingecko-price.json` que el panel escribe junto a `config.toml` (el nombre se mantiene aunque el precio venga de otra fuente). Formato:

```json
{"sats_per_xmr": 660000, "observed_at": 1800000000, "source": "coingecko"}
```

El primer entero expresa satoshis por un XMR. El segundo es la hora Unix en segundos de la observación original y `source` dice de qué fuente es. atomic_xmr aplica su comisión (`maker.ask_spread`) y admite muestras de hasta una hora por defecto (`maker.price_ticker_validity_duration_secs`). Si falta un precio válido, deja de emitir cotizaciones nuevas y la portada explica por qué.

Todo se configura en **Estado → Precios**:

- **Nodo-cripto**: con su IP en **Configuración → Nodo-cripto**, todos los precios salen de tu nodo y no se pregunta a nadie más. Eliges qué exchange o swap suyo se usa y en qué orden; si el nodo falla, se sigue con el último precio hasta que caduca y te avisa.
- **Fuentes**: URL propia, CoinGecko, Kraken, Wagyu y ChangeNOW (ninguna pide clave). atomic_xmr usa la primera de la lista con un precio reciente; si falla o se queda vieja, pasa sola a la siguiente. Si una fuente se separa más de un 3 % de la mediana, aparece un aviso.
- **Configuración**: orden y fuentes activas, intervalo de cada una (CoinGecko, como mínimo cada minuto; Kraken, 30 s), comisión en %, cantidades mínima y máxima por swap (`maker.min_buy_btc`, `maker.max_buy_btc`), antigüedad máxima del precio y precio mínimo de venta. Lo que vive en `config.toml` se aplica al reiniciar atomic_xmr.
- **Precio mínimo de venta** (`maker.min_ask_price_btc_per_xmr`, en BTC por XMR; vacío, sin tope): el precio ofrecido, ya con la comisión, nunca baja de ahí. Si el mercado baja más, atomic_xmr ofrece justo al tope, y se ve en **Estado** y en la campana. Lo hace cumplir el propio atomic_xmr, no el panel.
- **URL propia**: el panel la consulta (por defecto cada 15 minutos, de 10 s a 1 día; tras un fallo, a los 30 s). Tiene que devolver `{"sats_per_xmr": …, "observed_at": …}`, como mucho 4 KB y sin redirecciones. Va por Tor si está en marcha, salvo las direcciones de la red local. Las antiguas `maker.get_price_url` y `maker.time_interval_price` de `config.toml` pasan solas a este ajuste y se quitan del archivo.
- La pestaña muestra el precio de mercado que usa atomic_xmr, el que ofrece con la comisión (mercado × (1 + `ask_spread`)) y, si el RPC responde, su cotización en vivo. Las tarjetas de saldo de **Estado** enseñan también el precio de cada fuente activa.

Las consultas a las fuentes van por Tor si está en marcha. El panel reemplaza el archivo de forma atómica, con permisos `0600`. Las claves antiguas de Kraken, Bitfinex, HTX, Hyperliquid y Exolix (`maker.price_ticker_*`) se ignoran y se quitan de un TOML existente.

## Una sola contraseña

Desde **v1.0.38** solo hay una contraseña que escribir: la del panel. Con la sesión abierta se configura, se reinicia atomic_xmr, se activan rendezvous o se instalan actualizaciones. Para lo crítico (mover fondos o cambiar a dónde van, ver o exportar claves, backups, activar retiradas o quitar el login) el panel pide volver a escribirla. La contraseña de `asb-controller` queda interna: el panel la usa para el RPC de atomic_xmr y no la pide ni la enseña. Detalles en [Ajustes del panel](docs/panel.md#una-sola-contraseña).

## Actualizar Atomic Market

En instalaciones LXC anteriores a **v1.0.7**, ejecuta una vez el comando de instalación del principio para incorporar el actualizador. Conserva la configuración y las carteras. Después abre **Configuración → Updates**.

La página compara la versión del paquete Atomic Market con la última publicación estable. El binario incluido (atomic_xmr) sigue identificándose como `asb 5.1.0`. **Comprobar ahora** consulta GitHub en ese momento. Cuando hay un paquete más reciente disponible, aparece **Actualizar ahora**. [Publicaciones oficiales](https://github.com/tit-for-that/asb_controlpanel/releases)

Con el engranaje de esa página se puede elegir un **servidor local** en vez de GitHub: otro equipo de la red que prepara y firma los paquetes con `python3 scripts/servidor-updates.py`. Detalles en [Preparar una versión](docs/distribucion.md#servidor-de-updates-en-la-red-local).

Al pulsar «Instalar y reiniciar» (basta con la sesión del panel), el panel comprueba que atomic_xmr puede confirmar que no hay swaps activos. El actualizador verifica el SHA-256 del paquete, comprueba de nuevo los swaps y reinicia el servicio. Si la comprobación de arranque falla, restaura el paquete anterior. Si atomic_xmr está detenido a mano, el actualizador no lo arranca ni da la actualización por fallida. Tras cada actualización en el LXC, el actualizador también instala o revisa `monero-wallet-cli`/`monero-wallet-rpc` oficiales (firma GPG de binaryFate y SHA-256, en `/opt/atomic-market-monero-cli`) y `simplex-chat` para el bot de avisos (SHA-256 fijado, en `/opt/atomic-market-simplex`). En Docker, la página muestra la versión disponible y la actualización se hace desde el host, recreando el contenedor con el mismo volumen; la imagen ya trae esas herramientas.

## Nombres

Desde **v1.0.24** el panel usa estos nombres:

- **atomic_xmr**: el maker que vende XMR por BTC (antes «ASB»). En el LXC y en Docker el binario es `/opt/atomic-market/bin/atomic_xmr`, con enlaces `/usr/local/bin/atomic_xmr` y, por compatibilidad, `/usr/local/bin/asb`. Al actualizar desde el panel, el propio actualizador rehace esos enlaces poco después del reinicio.
- **atomic_btc**: la herramienta para comprar XMR con BTC (antes «swap-compra»), en **Swaps → BTC → XMR**.

Lo interno no cambia: la configuración y los datos siguen en `/var/lib/atomic-market/asb/`, el programa de Supervisor sigue llamándose `asb` (el lanzador es `deploy/atomic_xmr-start`), y las variables `ASB_*` y las claves de `config.toml` son las de siempre. El paquete trae los binarios comprimidos `bin/atomic_xmr-amd64.xz` y `bin/atomic_btc-5.1.0.xz`, cada uno con su suma SHA-256. En una instalación a mano el maker sigue siendo el `asb` oficial de eigenwallet; el panel lo llama igualmente atomic_xmr.

## atomic_xmr del paquete

El binario incluido es el `asb` 5.1.0 de eigenwallet con cambios propios (sigue diciendo `asb 5.1.0`). Además de leer el precio del archivo del panel:

- Estima las comisiones de Bitcoin solo con Electrum (sin mempool.space) y nunca propone menos de `maker.btc_swap_fee_rate_floor_sat_per_vb` (3 sat/vB por defecto), para que los clientes no rechacen el swap.
- **Estado → Rendezvous** activa o desactiva cada punto de encuentro sin reiniciar (`rendezvous-desactivados.json`, leído cada 10 s) y lista sus direcciones web y .onion. Sin XMR que ofrecer, atomic_xmr no se registra («En pausa: sin XMR para ofrecer») y vuelve solo cuando lo tiene.
- Si Electrum se cae, vuelve a conectar sin reiniciar; si arranca con Electrum caído, espera en lugar de entrar en bucle.
- Su cartera Monero no se queda parada: un vigilante compara cada minuto su altura con la del nodo y despierta el refresco. El RPC añade `monero_wallet_status` y `refresh_monero_wallet`, y **Estado** ofrece **Reescanear cartera del atomic_xmr** cuando su saldo no avanza.
- Con el saldo a 0 o todo el XMR bloqueado (p. ej. el cambio de un envío, unos 10 bloques) no pide la prueba de reserva ni repite avisos en cada cotización: avisa una vez y vuelve a generarla al desbloquearse. **Estado** y **Wallets** desglosan lo bloqueado, lo que está en el mempool y las confirmaciones N/10 de cada entrada.
- La web pública del panel se sirve en el puerto 80 de la misma .onion (`ASB_ONION_HTTP_FORWARD`), con estadísticas de visitas en **Red → Onion website**.
- Usa usuario y contraseña del nodo Monero si van en `monero.daemon_url` (`http://usuario:contraseña@host:puerto`).
- **Responde a todas las peticiones de cotización** (v1.0.52), también varias del mismo taker a la vez, con un límite de 30 s para el cálculo. Antes las repetidas se perdían (`ResponseOmission`) y el maker dejaba de salir en la app. Ver la nota de v1.0.52 en el historial.
- **Propina a la dirección que elijas**: `maker.developer_tip_address` (vacío = la de los desarrolladores de eigenwallet). Tiene que ser una dirección o subdirección Monero de la red del atomic_xmr; si no, no arranca y dice por qué.
- **Margen negativo**: `maker.ask_spread` admite valores negativos hasta −50 % para vender por debajo del precio de mercado (antes un margen negativo hacía fallar todas las cotizaciones).
- **Precio mínimo de venta** (v1.0.89): `maker.min_ask_price_btc_per_xmr` se aplica después del margen, en la cotización y al acordar cada swap. Un atomic_xmr anterior no arranca con esta clave: quítala antes de volver a una versión vieja.

## Herramientas que instala el paquete

- **monero-wallet-cli** se instala solo en el LXC y en la imagen Docker (v1.0.41). Con él, las carteras Monero minadas solo como claves reciben sus archivos y su altura de inicio en segundo plano. **Identidad → Carteras** marca con «✓ OK» las carteras sin avisos.
- **Bot de SimpleX**: en el LXC y en Docker es el programa `simplex-bot` de Supervisor (v1.0.47). **Configuración → Avisos → Avisos SimpleX** ofrece «Instalar e iniciar el bot» sin terminal. **Configuración → Avisos del panel** (v1.0.70) da los mismos avisos en el navegador, con campana, sonido y notificaciones del escritorio ([Avisos del panel](docs/guia-panel.md#avisos-del-panel-campana-y-sonido)). Ver [Avisos por SimpleX](docs/guia-panel.md#avisos-por-simplex).
- **Tor del panel** (v1.0.67): el `tor` de Debian como programa `tor` de Supervisor, solo cliente en `127.0.0.1:9052` (sin relé ni salida, unos 35-60 MB de RAM). Lo usan los precios, las comprobaciones de los rendezvous .onion y la prueba propia del .onion. En el LXC lo instala el actualizador (también al actualizar desde una versión anterior: el panel lo pide solo); con «atomic_xmr fuera de Nym» sale directo como el del atomic_xmr.
- **Wallets → Exportar** descarga las carteras Monero (para monero-wallet-gui/cli, con su altura de inicio) y todas las claves BTC en un `wallet.dat` de Bitcoin Core, cifrado por defecto.

## NymVPN para todo el servidor

**Red → Nym** instala el cliente oficial de NymVPN y conecta todo el servidor en modo dVPN o Mixnet. Por defecto permite la red local y bloquea la salida a internet sin VPN. En un LXC de Proxmox hay que pasar `/dev/net/tun` al contenedor. En el LXC, el ayudante root de Nym se prepara solo al actualizar desde el panel. Por defecto atomic_xmr sale fuera de Nym (Tor directo) y la red local nunca se corta; si el navegador deja de llegar al panel tras conectar, el cambio se deshace solo. **Red** reúne además Conexiones, Logs de conexión, Onion website e Información (IP pública, DNS, red local y test de conexión). Detalles en la [guía del panel](docs/guia-panel.md#nymvpn-red--nym).

## Solución de problemas

### No salgo en la app de eigenwallet

- En la app, activa la conexión a servicios onion (**Connect to onion services**): sin ella no llega a makers que solo escuchan en .onion.
- Comprueba que tienes XMR que ofrecer: con el máximo a 0 o todo el XMR bloqueado (p. ej. tras un swap o un envío, unos 10 bloques), atomic_xmr no se registra en los rendezvous (**Estado → Rendezvous**: «En pausa: sin XMR para ofrecer») y vuelve solo cuando lo tiene.
- `ResponseOmission` en los logs quiere decir que el maker cerró una petición de cotización sin responderla. Antes de v1.0.52 era el fallo de las peticiones repetidas (ver la nota de v1.0.52); con v1.0.52 o posterior no debería aparecer. Si aparece, busca `Quote computation was slow` o `did not finish within 30 s` justo antes.
- Si la app dice `Outgoing connection error to peer` o un timeout, no es la cotización: es el límite de 15 s que tiene la app para abrir la conexión al .onion del maker (Tor tarda en montar el circuito). Mira la ventana **Peers** de la app: «Dialing» o «Disconnected» es la conexión (Tor), «Quote Failed» es la cotización (mira los logs del atomic_xmr). Pulsa refrescar en Peers o reinicia la app; suele bastar. La app no guarda una lista negra: la tabla `peer_addresses` solo baja la prioridad de las direcciones que fallaron, así que no hace falta cambiar el Peer ID del maker.
- Qué buscar en los logs del atomic_xmr (desde v1.0.53): `Quote computation was slow (slowest step: …)` nombra el paso lento y su campo `steps` da el tiempo de cada uno (`bitcoin_health`, `monero_health`, `fee_rate`, `price`, `reserve_proof`, `unlocked_balance`, `reserved_swaps`); `Electrum lento (url)` señala el servidor Electrum que tarda 5 s o más; `Failed to read message0` es el taker que cierra tras ver el precio, no un fallo del maker.

### Fallan todos los servidores Electrum

- Casi siempre es el DNS (a menudo con Nym conectado). En el LXC: `getent hosts google.com`. Si no resuelve, revisa el DNS de **Red → Nym** o del LXC; con Unbound, `serve-expired: yes` evita que un corte breve deje sin resolver nada.
- Los servidores con certificado que falla con `UnknownIssuer` (autofirmado o de una CA que no se reconoce) no funcionan: quítalos de la lista.
- mempool.space no tiene un Electrum público: no sirve como servidor Electrum.
- **Estado → Electrum (BTC)** dice la causa en corto y el texto completo en el globo. Desde v1.0.53 señala además los servidores de `electrum_rpc_urls` que fallan una y otra vez, con el motivo (p. ej. `UnknownIssuer`, DNS, conexión rechazada): quítalos de la lista.

## Historial de la distribución

| Versión | Cambio |
|---|---|
| v1.0.0–v1.0.1 | Instalador web para Proxmox, imagen Docker y publicación desde GitHub Actions, también con lanzamiento manual. |
| v1.0.2 | Corrección del error `ENXIO` que impedía a Supervisor arrancar el panel bajo systemd. |
| v1.0.3 | Generación y visualización de contraseñas y mensajes de validación más precisos. |
| v1.0.4 | Acceso desde las distintas subredes `192.168.x.x` al asistente y al panel. |
| v1.0.5 | Configuración de nodos BTC/XMR y red desde el alta. Corrección del indicador de estado con Supervisor. |
| v1.0.6 | Binario ASB con CoinGecko por archivo local y `maker.get_price_url` opcional. |
| v1.0.7 | Página Updates conectada al repositorio de Atomic Market y actualización desde el navegador en LXC. |
| v1.0.8 | Asistente de alta con el diseño del panel. Nueva sección **Red** con Conexiones y Logs de conexión. |
| v1.0.9 | Página Updates con el diseño del panel. **Red → Onion website** con estadísticas de visitas. Fuera los proveedores de precio retirados. ASB con `maker.time_interval_price` y sin `withdraw_btc` con swaps en curso. |
| v1.0.10 | ASB sin mempool.space: estima las comisiones solo con Electrum. |
| v1.0.11 | La web pública de la .onion funciona también en el paquete LXC/Docker. |
| v1.0.12 | **Red → Onion website** visible siempre; registra visitas aunque la web esté desactivada. |
| v1.0.13 | **Red → Información**: red local, IP pública, DNS vistos desde fuera y test de conexión. |
| v1.0.14 | Sin etiqueta propia; publicada dentro de v1.0.15. «Red» sin desplegable: sus secciones son pestañas. |
| v1.0.15 | **Swaps → BTC → XMR**: direcciones de depósito automáticas, saldos por dirección y búsqueda de makers continua. |
| v1.0.16 | Paginación numerada en BTC → XMR y Onion website. |
| v1.0.17 | BTC → XMR: rendezvous configurables, nodos visibles y estado de cada punto de encuentro. |
| v1.0.18 | Nodo Monero con usuario y contraseña en ASB y en BTC → XMR. |
| v1.0.19 | **Red → Nym**: cliente NymVPN para todo el servidor; el ayudante root se prepara solo al actualizar. |
| v1.0.20 | Sin etiqueta propia; publicada dentro de v1.0.21. Nym sin contraseña de `asb-controller`. |
| v1.0.21 | Nym: ASB fuera de Nym (Tor directo) por defecto. El precio por URL lo consulta el panel, no ASB. |
| v1.0.22 | Nym: la red local nunca se corta, el kill switch se quita de verdad y vuelta atrás automática si se pierde el panel. |
| v1.0.23 | Nym: la red local tampoco se corta cuando Nym reconecta. |
| v1.0.24 | Nombres nuevos: **atomic_xmr** (antes ASB) y **atomic_btc** (antes swap-compra). Migración automática. |
| v1.0.25 | **Estado → Precios**: varias fuentes (URL propia, CoinGecko, Kraken, Wagyu, ChangeNOW) con respaldo automático. atomic_xmr dice por qué no tiene precio. |
| v1.0.26 | La URL de precio propia y la antigüedad máxima se configuran en Estado → Precios. |
| v1.0.27 | Estado → Precios: pestaña Configuración (comisión, mínimo y máximo por swap) y precio ofrecido con la comisión. |
| v1.0.28 | **Wallets → Exportar**: carteras Monero y `wallet.dat` de Bitcoin Core. |
| v1.0.29 | Exportar: altura de inicio de todas las carteras Monero, también la del atomic_xmr. |
| v1.0.30 | atomic_xmr: comisión de red BTC con mínimo (`maker.btc_swap_fee_rate_floor_sat_per_vb`) y estimación del mempool corregida. Aviso claro si un cliente la rechaza. |
| v1.0.31 | Sin etiqueta propia; publicada dentro de v1.0.32. Avisos repetidos agrupados («×N») y aviso fijo de saldo XMR a 0. |
| v1.0.32 | Activar y desactivar cada rendezvous sin reiniciar atomic_xmr, con comprobación periódica de los desactivados. |
| v1.0.33 | Un solo aviso cuando no hay XMR. Botones **Detener** e **Iniciar** de atomic_xmr. |
| v1.0.34 | atomic_xmr no se registra en los rendezvous sin XMR que ofrecer. |
| v1.0.35 | Updates: el resultado de la última actualización no se mezcla con otra pendiente. |
| v1.0.36 | Aviso de saldo XMR a 0 más compacto. |
| v1.0.37 | Las tarjetas de saldo muestran el precio de cada fuente. |
| v1.0.38 | **Una sola contraseña**, la del panel. atomic_xmr reconecta con Electrum sin reiniciar. |
| v1.0.39 | Configuración: listas editables entrada a entrada (rendezvous, `listen`, Electrum…). |
| v1.0.40 | Configuración: cada entrada de lista en una línea. |
| v1.0.41 | `monero-wallet-cli` se instala solo en LXC y Docker. Configuración con la descripción bajo el nombre. |
| v1.0.42 | Las carteras minadas reciben sus archivos al tener `monero-wallet-cli`. |
| v1.0.43 | Carteras: «✓ OK» cuando todo está bien. |
| v1.0.44 | Sin etiqueta propia; publicada dentro de v1.0.45. Saldo XMR con todas las entradas pendientes y confirmaciones N/10 en Movimientos. |
| v1.0.45 | La cartera Monero de atomic_xmr no se queda parada (vigilante y RPC de refresco); botón **Reescanear cartera del atomic_xmr**. |
| v1.0.46 | Botón **Reiniciar** junto a **Detener** en Estado. |
| v1.0.47 | Sin prueba de reserva mientras todo el XMR está bloqueado. Rendezvous con sus direcciones .onion. Bot de SimpleX como programa de Supervisor, instalable desde el panel. |
| v1.0.48 | Dirección de la propina configurable (`maker.developer_tip_address`; vacío = la de los desarrolladores de eigenwallet). Margen, propina y depósito anti-spam se escriben en %. Margen negativo hasta −50 % (vender por debajo del mercado). En Configuración, la ayuda de cada parámetro sale en un globo al pasar por su nombre. |
| v1.0.49 | Estado → **Tu oferta**: cuándo se publicó el precio que usa el atomic_xmr, cada cuánto se actualiza su fuente y cuenta atrás hasta la próxima. **Saldo Bitcoin**: 1 BTC en XMR por fuente (la que usa el atomic_xmr, marcada) y tu oferta con la comisión. |
| v1.0.50 | Los fallos de Electrum (BTC) ya no salen como error de **Tu oferta**: la tarjeta Electrum (BTC) dice la causa en corto (p. ej. «DNS no resuelve», el texto entero en el globo) y tiene en cuenta los errores del propio atomic_xmr; el resumen de Estado nombra a Electrum como motivo y la oferta solo dice «Sin cotización mientras Electrum no responda». Un «timed out» del RPC se lee «el atomic_xmr tarda en responder». |
| v1.0.51 | Red → Nym: botón **Nueva ruta** junto a «Desconectar» (con Nym conectado o conectando), como la nueva identidad de Tor: vuelve a conectar por otra entrada y otra salida elegidas al azar entre los nodos en línea, distintas de las de ahora (dentro del país de los ajustes si hay uno), con el mismo modo, red local, DNS, bloqueo y vuelta atrás automática que «Conectar». Muestra «Cambiando de ruta…» y luego la entrada → salida nuevas; si la ruta elegida no conecta en 60 s, vuelve a la de los ajustes. Queda apuntado en cambios.log. |
| **v1.0.52** | **Importante.** atomic_xmr responde a todas las peticiones de cotización: con varias del mismo taker mientras calculaba la cotización tiraba todas menos la última («ResponseOmission» en los logs) y el maker dejaba de salir en eigenwallet. El cálculo de la cotización tiene un límite de 30 s (si lo pasa, cotización 0 y aviso en el log con el motivo). Ver la nota bajo la tabla. |
| **v1.0.53** | **Importante** (junto con v1.0.52: los dos arreglan que el maker no salga o no cotice en la app). atomic_xmr cotiza sin esperar a Electrum: recalcula la cotización en segundo plano cada 60 s (las peticiones se responden siempre desde la caché), la comprobación de Electrum ya no espera 15 s a un servidor que no contesta (2 s de gracia tras el primero que responde) y un servidor caído se reintenta cada 5 min como mucho (antes 30 s). El log dice cuánto tarda cada paso de la cotización (`steps`) y qué servidor Electrum es lento (`Electrum lento (url)`). Estado → la tarjeta Electrum (BTC) señala los servidores de `electrum_rpc_urls` que fallan una y otra vez y pide quitarlos. Ver la nota bajo la tabla. |
| v1.0.56 | Logs de atomic_btc (Swaps → BTC → XMR): la búsqueda de makers escribía ~350 MB por hora en `compra-xmr/datos/<red>/logs/tracing*.log` y otro tanto en su registro (atomic_btc volcaba en TRACE la lista entera de cotizaciones, ~100 KB, cada segundo). atomic_btc recompilado: la traza solo lleva el número de cotizaciones, la salida de error va en INFO, `tracing-libp2p*.log` en DEBUG y `list-sellers --watch` solo imprime cuando algo cambia (o cada 30 s). El panel limita además esos logs cada 10 min (tracing*.log 24 h, el resto 7 días, 100 MB por archivo, 300 MB en total; registros de órdenes 30 días y 20 MB). Los backups ya no llevan logs (ni carpetas `logs/` ni `*.log`) y al restaurar uno antiguo que los traiga no se escriben. |

> **Importante (v1.0.52).** El `asb` de eigenwallet (código de upstream desde 5.0.6, también en 5.1.0) guardaba las peticiones de cotización que esperaban al cálculo en un mapa con **una sola por taker** (`pending_quote_channels`). Si el mismo taker volvía a pedir mientras se calculaba, la petición anterior se perdía y libp2p la fallaba con `ResponseOmission`; el taker reintentaba y se perdía la siguiente. Pasaba en cada cálculo lento: tras reiniciar, cada vez que caduca la caché de la cotización (2 min) y con Electrum lento. El resultado era que **el maker desaparecía de la app** de eigenwallet sin ningún error visible. Desde v1.0.52 se responden todas las peticiones; el cálculo tiene un límite de 30 s (si lo pasa, responde cotización 0 y deja un WARN con el motivo), avisa con WARN si tarda 10 s o más, y la comprobación de Electrum reintenta 20 s (antes 60 s) para que su error salga antes del límite.
>
> Qué buscar en los logs del atomic_xmr: `Quote computation was slow` (tardó ≥ 10 s; dice cuánto), `Quote computation did not finish within 30 s` (algo se cuelga: Electrum, comisión o cartera Monero). Para ver cada petición y respuesta, el detalle TRACE de `swap::asb::event_loop` ya va a los `tracing*.log` de la carpeta de logs; en la salida de Supervisor se activa con `RUST_LOG=swap::asb::event_loop=trace`.

> **Importante (v1.0.53).** Con v1.0.52 cada cálculo de cotización tardaba ~15,5 s constantes. Era Electrum: la comprobación de salud de Bitcoin pide la altura de la cadena a todos los servidores de `bitcoin.electrum_rpc_urls` y esperaba a que respondieran dos; si uno no contestaba (conexión muerta tras 2 min sin uso, p. ej. por Nym, o un host inalcanzable) esperaba su timeout de 15 s, en cada cotización. Ahora basta uno (los demás tienen 2 s), un servidor que no conecta se reintenta cada 5 min como mucho, y la cotización se recalcula en segundo plano cada 60 s, así que ningún taker espera al cálculo. Si sigue tardando, el WARN `Quote computation was slow (slowest step: …)` nombra el paso y su campo `steps` da el tiempo de cada uno (`bitcoin_health`, `monero_health`, `fee_rate`, `price`, `reserve_proof`, `unlocked_balance`, `reserved_swaps`). Un servidor que tarda 5 s o más deja `Electrum lento (url)`; si falla una y otra vez, la tarjeta Electrum (BTC) de Estado lo dice y conviene quitarlo de la lista. Los cortes `Failed to read message0` del swap setup son del taker, que cierra tras recibir el precio (normalmente lo rechaza frente a su cotización); el log dice ahora a los cuántos ms y qué cantidad se le ofreció.

## Documentación

- [Guía del panel e instalación manual](docs/guia-panel.md)
- [Ajustes del panel, contraseña y copias de seguridad](docs/panel.md)
- [Configuración por pestañas](docs/configuracion.md)
- [Retiradas](docs/retiradas.md)
- [Minado en GPU](docs/gpu.md)
- [macOS](docs/macos.md)
- [Importar una dirección BTC en Bitcoin Core](docs/importar-btc-en-bitcoin-core.md)
- [Preparar una versión](docs/distribucion.md)

Proyecto independiente de eigenwallet. [Licencia del panel](LICENSE).
