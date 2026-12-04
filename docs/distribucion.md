# Publicar una versión de Atomic Market

La distribución para Debian amd64 incluye el panel, los binarios atomic_xmr y atomic_btc, el asistente web y las unidades de systemd del actualizador. El paquete y su suma se publican en GitHub Releases. La imagen se publica en GHCR con la etiqueta de versión y con `latest`.

1. Actualiza `deploy/VERSION` con el tag previsto, por ejemplo `v1.0.7`. Ajusta en `deploy/install.sh` el tag de descarga, la lista de archivos que se actualizan en instalaciones existentes y sus sumas. Si cambia atomic_xmr, actualiza el binario comprimido y la suma del binario descomprimido en `bin/` y en el instalador.
2. Desde la raíz del repositorio del panel, ejecuta `python3 -m unittest discover -s tests` y `sh deploy/package.sh`. El paquete y su archivo `.sha256` quedan en `dist/`. Para probar una instalación nueva desde esos archivos, copia ambos junto con el instalador al LXC y ejecuta como root `sh install.sh ./atomic-market-amd64.tar.gz`.
3. Publica el commit y el tag correspondiente. GitHub Actions comprueba que el tag coincide con `deploy/VERSION`, construye el paquete y la imagen, ejecuta el binario y prueba por HTTPS el alta manual y la importación de TOML antes de distribuirlos.
4. Comprueba que la publicación estable incluye `atomic-market-amd64.tar.gz` y que la API de GitHub informa de su digest SHA-256. El botón del panel para LXC se habilita cuando la publicación supera la versión instalada y ese digest está disponible.

El panel consulta la última publicación estable de `tit-for-that/asb_controlpanel`. El servicio de actualización vuelve a validar la publicación y su digest de forma independiente. Al mantener un fork, revisa tanto el repositorio configurado en el panel como el del servicio, además de las rutas de instalación y los nombres de imagen. [Workflow de distribución](../.github/workflows/distribute.yml)
