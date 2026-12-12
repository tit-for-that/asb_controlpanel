# Atomic Market

Panel web para administrar un maker de intercambios BTC ↔ XMR en tu red local. Incluye atomic_xmr (el maker, antes ASB), atomic_btc (la herramienta para comprar XMR con BTC, antes swap-compra) y un asistente de configuración en español.

## Instalación

### LXC de Proxmox

En un LXC dedicado **Debian 13 amd64**, con systemd, una IPv4 privada y acceso a Internet, ejecuta como root:

```sh
curl -fsSL https://raw.githubusercontent.com/tit-for-that/asb_controlpanel/main/deploy/install.sh | sh
```

Si la plantilla indica `curl: command not found`, instala el cliente con `apt-get update && apt-get install -y curl ca-certificates` y repite el comando. Al terminar aparece **Abre en tu red local** con un enlace del tipo `https://IP-DEL-LXC:8443/#TOKEN`. Abre el enlace completo en el navegador. El token autoriza el primer guardado y caduca al completar el alta. El certificado lo emite la autoridad local del panel.

El asistente escucha en la IPv4 privada detectada. Admite la subred del LXC y todo `192.168.0.0/16`, también después del alta. Por ejemplo, un cliente en `192.168.60.x` puede entrar a un LXC en `192.168.1.x` si hay ruta y el cortafuegos permite TCP 8443 entre ambas redes.

### Docker en Linux amd64

```sh
docker run --pull=always -d --name atomic-market --restart unless-stopped --network host -v atomic-market-data:/var/lib/atomic-market ghcr.io/tit-for-that/atomic-market:latest && docker logs -f atomic-market
```

La consola muestra el enlace del asistente. Se puede salir de los logs con Ctrl+C. `docker pull ghcr.io/tit-for-that/atomic-market:latest` solo descarga la imagen. La red de host permite identificar la subred real del cliente. El panel y el asistente se vinculan a la IPv4 privada detectada y filtran la dirección de origen. Reserva los puertos 8443 y 8090 para el panel y evita publicar el panel mediante un proxy o un reenvío de puertos. El RPC de atomic_xmr escucha en loopback. Conserva el volumen al sustituir el contenedor.

## Primera configuración

1. Genera dos contraseñas distintas en el asistente, una para entrar al panel y otra para autorizar operaciones de atomic_xmr. El generador del navegador crea claves de 32 caracteres. El icono del ojo permite revisarlas antes de guardarlas en tu gestor.
2. Introduce los servidores Electrum de Bitcoin (uno por línea, con `tcp://` o `ssl://` y puerto) y la URL HTTP(S) del daemon Monero. Marca el daemon como de confianza solo si confías en ese nodo. Si dejas las direcciones vacías, se usan la lista Electrum incluida y la selección automática de nodos Monero.
3. Define mínimo, máximo y margen del maker. Las opciones avanzadas incluyen confirmaciones BTC/XMR, estimación de comisiones, escucha P2P, rendezvous, servicio onion con Arti, wormholes, dirección BTC de cobro, propina y URL de precio alternativa.
4. Si ya tienes un `config.toml` de Mainnet, puedes subirlo en el mismo formulario. El asistente adapta `data.dir` al LXC y comprueba el archivo con el binario de atomic_xmr antes de guardar. El TOML contiene ajustes; las carteras se guardan aparte.

Tras el alta, cambia los parámetros en **Configuración → Editar configuración** o usa **Editar config.toml** para modificar el archivo completo. **Configuración → Backup → Subir un config.toml** muestra las diferencias y conserva una copia del anterior. En esta importación posterior al alta, el archivo debe mantener la carpeta de datos y las redes de la instalación. Los cambios de atomic_xmr se aplican al reiniciar el servicio desde el panel.

En el LXC, la configuración está en `/var/lib/atomic-market/asb/config.toml` y los datos del maker en `/var/lib/atomic-market/asb/data/`. La página **Logs** muestra el registro de atomic_xmr. Si falla el arranque del propio panel, Supervisor escribe su salida en `/var/lib/atomic-market/panel.log`.

## Precio de atomic_xmr

El panel consulta CoinGecko cada 20 minutos y escribe `coingecko-price.json` junto a `config.toml`. atomic_xmr no pide precios a nadie: solo lee ese archivo. Formato:

```json
{"sats_per_xmr": 660000, "observed_at": 1800000000, "source": "coingecko"}
```

El primer entero expresa satoshis por un XMR. El segundo es la hora Unix en segundos de la observación original. atomic_xmr aplica el margen del maker y admite muestras de hasta una hora por defecto, configurable con `maker.price_ticker_validity_duration_secs`. Si falta un precio válido, deja de emitir cotizaciones nuevas hasta recibirlo.

Para usar un servidor propio, pon su URL en **Estado → Precios → Configuración**, en «URL propia»: el panel la consulta (por defecto cada 15 minutos, de 10 s a 1 día; tras un fallo, a los 30 s) y escribe lo que devuelve en el mismo archivo, con `source` indicando el servidor. La URL tiene que devolver `{"sats_per_xmr": …, "observed_at": …}` (como mucho 4 KB, sin redirecciones). Va por Tor si está en marcha, salvo las direcciones de la red local. Vacía, no se usa (queda CoinGecko y las demás fuentes). En la misma pestaña se cambian la fuente y el orden de respaldo, cada cuánto se pide cada fuente (CoinGecko, como mínimo cada minuto), la comisión (`maker.ask_spread`, en %), las cantidades mínima y máxima por swap (`maker.min_buy_btc`, `maker.max_buy_btc`) y la antigüedad máxima del precio (`maker.price_ticker_validity_duration_secs`); las de `config.toml` se aplican al reiniciar el atomic_xmr. La pestaña «Precios» enseña el precio de mercado que usa el atomic_xmr, el que ofrece con la comisión (mercado × (1 + `ask_spread`)) y, si el RPC responde, su cotización en vivo. Las antiguas `maker.get_price_url` y `maker.time_interval_price` de `config.toml` pasan solas a ese ajuste y después se quitan del archivo.

El panel reemplaza el archivo de precio de forma atómica y lo crea con permisos `0600`. atomic_xmr conserva el instante de la observación original al evaluar su caducidad. Las claves antiguas de Kraken, Bitfinex, HTX, Hyperliquid y Exolix se ignoran al leer un TOML existente.

## Actualizar Atomic Market

En instalaciones LXC anteriores a **v1.0.7**, ejecuta una vez el comando de instalación del principio para incorporar el actualizador. Conserva la configuración y las carteras. Después abre **Configuración → Updates**.

La página compara la versión del paquete Atomic Market con la última publicación estable. El binario incluido (atomic_xmr) sigue identificándose como `asb 5.1.0`. **Comprobar ahora** consulta GitHub en ese momento. Cuando hay un paquete más reciente disponible, aparece **Actualizar ahora**. [Publicaciones oficiales](https://github.com/tit-for-that/asb_controlpanel/releases)

Al pulsar «Instalar y reiniciar» (basta con la sesión del panel), el panel comprueba que atomic_xmr puede confirmar que no hay swaps activos. El actualizador verifica el SHA-256 del paquete, comprueba de nuevo los swaps y reinicia el servicio. Si la comprobación de arranque falla, restaura el paquete anterior. En Docker, la página muestra la versión disponible y la actualización se hace desde el host, recreando el contenedor con el mismo volumen.

## Nombres

Desde **v1.0.24** el panel usa estos nombres:

- **atomic_xmr**: el maker que vende XMR por BTC (antes «ASB»). En el LXC y en Docker el binario es `/opt/atomic-market/bin/atomic_xmr`, con enlaces `/usr/local/bin/atomic_xmr` y, por compatibilidad, `/usr/local/bin/asb`. Al actualizar desde el panel, el propio actualizador rehace esos enlaces poco después del reinicio.
- **atomic_btc**: la herramienta para comprar XMR con BTC (antes «swap-compra»), en **Swaps → BTC → XMR**.

Lo interno no cambia: la configuración y los datos siguen en `/var/lib/atomic-market/asb/`, el programa de Supervisor sigue llamándose `asb`, y las variables `ASB_*`, las claves de `config.toml` y la contraseña de `asb-controller` (la herramienta oficial de eigenwallet para el RPC) son las de siempre. En una instalación a mano el maker sigue siendo el `asb` oficial de eigenwallet; el panel lo llama igualmente atomic_xmr.

## NymVPN para todo el servidor

**Red → Nym** instala el cliente oficial de NymVPN y conecta todo el servidor en modo dVPN o Mixnet. Por defecto permite la red local y bloquea la salida a internet sin VPN. En un LXC de Proxmox hay que pasar `/dev/net/tun` al contenedor. En el LXC, el ayudante root de Nym se prepara solo al actualizar desde el panel. Detalles en la [guía del panel](docs/guia-panel.md#nymvpn-red--nym).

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

## Documentación

- [Guía del panel e instalación manual](docs/guia-panel.md)
- [Configuración y copias de seguridad](docs/panel.md)
- [Retiradas](docs/retiradas.md)
- [Preparar una versión](docs/distribucion.md)

Proyecto independiente de eigenwallet. [Licencia del panel](LICENSE).
