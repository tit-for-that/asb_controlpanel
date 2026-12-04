# Distribución

Para probar antes de publicar, ejecuta `sh deploy/package.sh` en el repositorio del panel. Copia el contenido de `dist/` y `deploy/install.sh` al LXC y ejecuta `sh install.sh ./atomic-market-amd64.tar.gz` como root.

En este repositorio del **panel**, incluye los archivos de `deploy/`, el workflow y los binarios comprimidos de `bin/` con sus sumas. Un tag de versión como `v1.0.0` construye la imagen, ejecuta `asb --version`, publica en GHCR y adjunta el paquete y su SHA-256 a la Release. Al publicar en un fork, reemplaza el propietario en los ejemplos y pasa `ATOMIC_REPO=propietario/repositorio` al proceso `sh` del instalador.
