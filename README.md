# Atomic Market

Panel web para administrar un maker de intercambios BTC ↔ XMR en tu red local. Incluye ASB, el comprador swap y un asistente de configuración en español.

## Instalación

### LXC de Proxmox

En un LXC dedicado **Debian 13 amd64**, con systemd, una IPv4 privada y acceso a Internet, ejecuta como root:

```sh
curl -fsSL https://raw.githubusercontent.com/tit-for-that/asb_controlpanel/main/deploy/install.sh | sh
```

El instalador imprime un enlace HTTPS con la IP del LXC, el puerto 8443 y una clave de alta de un solo uso. Ábrelo completo desde la subred del LXC o desde cualquier dirección 192.168.x.x que tenga ruta hasta él. Este permiso también se aplica al panel tras el alta. El asistente permite definir las dos contraseñas y los límites y margen del maker, o importar un `config.toml` de Mainnet. El enlace de alta deja de funcionar al terminar. El certificado lo emite la autoridad local del panel. La semilla y las carteras se crean durante el arranque de ASB.

### Docker en Linux amd64

```sh
docker run --pull=always -d --name atomic-market --restart unless-stopped --network host -v atomic-market-data:/var/lib/atomic-market ghcr.io/tit-for-that/atomic-market:latest && docker logs -f atomic-market
```

La consola muestra el enlace del asistente. Se puede salir de los logs con Ctrl+C. `docker pull ghcr.io/tit-for-that/atomic-market:latest` solo descarga la imagen. La red de host permite identificar la subred real del cliente. El panel y el asistente se vinculan a la IPv4 privada detectada y filtran la dirección de origen. Reserva los puertos 8443 y 8090 para el panel y evita publicar el panel mediante un proxy o un reenvío de puertos. El RPC de ASB escucha en loopback. Conserva el volumen al sustituir el contenedor.

## Documentación

- [Guía del panel e instalación manual](docs/guia-panel.md)
- [Configuración y copias de seguridad](docs/panel.md)
- [Retiradas](docs/retiradas.md)
- [Preparar una versión](docs/distribucion.md)

Proyecto independiente de eigenwallet. [Licencia del panel](LICENSE).


### Precio de ASB

El panel consulta CoinGecko cada 20 minutos y escribe `coingecko-price.json` junto a `config.toml`. Tanto el archivo como una URL de precios usan este formato:

```json
{"sats_per_xmr": 660000, "observed_at": 1800000000}
```

El primer entero expresa satoshis por un XMR. El segundo es la hora Unix en segundos de la observación original. ASB aplica el margen del maker y admite muestras de hasta una hora por defecto, configurable con `maker.price_ticker_validity_duration_secs`. Si falta un precio válido, deja de emitir cotizaciones nuevas hasta recibirlo.

Para usar un servidor propio, establece `get_price_url = "https://tu-servidor/precio.json"` dentro de `[maker]` y reinicia ASB. ASB consulta esa URL cada 30 segundos. Quita la opción para volver al archivo del panel.

En un LXC instalado con systemd, la página **Updates** compara la versión de Atomic Market con la publicación estable de GitHub. Cuando el paquete está disponible, **Actualizar ahora** lo descarga, comprueba su SHA-256 y reinicia el servicio. En Docker, actualiza la imagen desde el host y conserva el volumen.
