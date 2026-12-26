# Publicar una versión de Atomic Market

La distribución para Debian amd64 incluye el panel, los binarios atomic_xmr y atomic_btc, el asistente web y las unidades de systemd del actualizador. El paquete y su suma se publican en GitHub Releases. La imagen se publica en GHCR con la etiqueta de versión y con `latest`.

1. Actualiza `deploy/VERSION` con el tag previsto, por ejemplo `v1.0.7`. Ajusta en `deploy/install.sh` el tag de descarga, la lista de archivos que se actualizan en instalaciones existentes y sus sumas. Si cambia atomic_xmr, actualiza el binario comprimido y la suma del binario descomprimido en `bin/` y en el instalador.
2. Desde la raíz del repositorio del panel, ejecuta `python3 -m unittest discover -s tests` y `sh deploy/package.sh`. El paquete y su archivo `.sha256` quedan en `dist/`. Para probar una instalación nueva desde esos archivos, copia ambos junto con el instalador al LXC y ejecuta como root `sh install.sh ./atomic-market-amd64.tar.gz`.
3. Publica el commit y el tag correspondiente. GitHub Actions comprueba que el tag coincide con `deploy/VERSION`, construye el paquete y la imagen, ejecuta el binario y prueba por HTTPS el alta manual y la importación de TOML antes de distribuirlos.
4. Comprueba que la publicación estable incluye `atomic-market-amd64.tar.gz` y que la API de GitHub informa de su digest SHA-256. El botón del panel para LXC se habilita cuando la publicación supera la versión instalada y ese digest está disponible.

El panel consulta la última publicación estable de `tit-for-that/asb_controlpanel`. El servicio de actualización vuelve a validar la publicación y su digest de forma independiente. Al mantener un fork, revisa tanto el repositorio configurado en el panel como el del servicio, además de las rutas de instalación y los nombres de imagen. [Workflow de distribución](../.github/workflows/distribute.yml)

## Servidor de updates en la red local

Un equipo propio puede dar las actualizaciones a los demás paneles sin pasar por GitHub. En el panel se elige en **Configuración → Updates → engranaje → Servidor local**; guardar pide la contraseña del panel. Hace falta tener instalada la v1.0.84 o posterior, así que esa primera vez se actualiza desde GitHub o con el instalador.

En el equipo servidor, desde la raíz del repositorio:

```bash
python3 scripts/servidor-updates.py
```

Prepara el paquete de `deploy/VERSION`, lo firma y lo sirve por HTTP en la IP de la red local, puerto 8000. Al arrancar escribe la dirección que hay que poner en el panel. Mientras está en marcha, cuando un commit de main sube `deploy/VERSION` prepara y ofrece esa versión sola, sin reiniciarlo (con cambios sin guardar en git espera; con `--sin-compilar` no lo hace). Se para con Ctrl+C. Opciones: `--sin-compilar` (sirve lo último preparado), `--puerto`, `--ip`, `--notas ARCHIVO` y `--solo-preparar`. Los archivos quedan en `~/.local/share/atomic-market/servidor-updates`.

Los paneles solo instalan una versión mayor que la que tienen: para repartir un cambio hay que subir antes `deploy/VERSION`.

**Firma.** El paquete va por HTTP en la red local, así que la seguridad está en la firma. `latest.json` lleva la versión y el SHA-256 y el tamaño de cada archivo, y `latest.json.sig` es su firma Ed25519. El actualizador, que corre como root, la comprueba con la clave pública de `panel/origen_updates.py` de su propia copia en `/opt`, y después el SHA-256 del paquete. Un equipo que se haga pasar por el servidor no puede instalar nada.

La clave privada está en `~/.config/atomic-market/updates-ed25519.pem` del equipo servidor (600) y no se sube nunca al repositorio. Quien la tenga puede instalar código en los paneles que usen un servidor local. Conviene guardar una copia. Si se pierde, `python3 scripts/servidor-updates.py clave` crea otra y cambia la clave pública del código; esa versión hay que repartirla por GitHub, porque los paneles ya instalados solo aceptan la anterior. Un fork tiene que crear la suya.
