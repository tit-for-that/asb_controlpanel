# asb_controlpanel

Panel web para administrar un **ASB de [eigenwallet](https://github.com/eigenwallet/core)** (el proveedor de liquidez de los atomic swaps BTC ↔ XMR) desde el navegador, en tu red local.

> *English summary: a self-hosted, LAN-only web control panel for an eigenwallet ASB (BTC↔XMR atomic swap maker): status, swaps, wallets, Monero node failover, config editing, update checks, vanity Peer ID / .onion / BTC / XMR mining (CPU or NVIDIA GPU), and end-to-end encrypted alerts via a SimpleX bot. Python standard library plus `cryptography`, HTTPS with its own name-constrained CA. UI in Spanish.*

**Proyecto independiente**: no está afiliado a eigenwallet. Úsalo bajo tu responsabilidad (licencia MIT, sin garantía).

## Qué hace

| Página | |
|---|---|
| **Estado** | Servicio del ASB, saldos BTC/XMR, precio ofrecido, conexiones, Tor, errores recientes |
| **Swaps** | Lista de swaps con su estado; devolver el depósito anti-spam retenido |
| **Wallets** | Wallets del ASB, dirección de cobro BTC externa, QR de depósito y una tabla con **todas las carteras** (las del ASB y las minadas) con su saldo, desde la que puedes retirar de cada una si lo activas, con libreta y límite, y **repartir el saldo XMR** en varias partes para atender varios swaps seguidos |
| **Nodo** | Salud del nodo Monero (latencia, sincronización, historial) y cambio a un nodo de reserva |
| **Conexiones** | Todas las conexiones del ASB y si van por Tor: clientes que llegan al .onion, relés de Tor, nodo Monero, Electrum, fuentes de precio y puntos de encuentro; IP local y de internet |
| **Mercado** | Makers activos con su precio, markup sobre el mercado, mínimo y máximo, como la lista de la app de eigenwallet (registro público), en qué puesto queda tu ASB y un asistente para comprar XMR con el BTC del ASB |
| **Identidad** | Minado de **Peer ID**, **.onion**, direcciones **Bitcoin** (bc1q) y **Monero** personalizadas, sueltas o **en grupo** (una palabra en las cuatro), y aplicarlas al ASB |
| **Logs** | Registro del ASB filtrable |
| **Updates** | Avisa de versiones nuevas del ASB y da los pasos para actualizar (con verificación de firma) |
| **Avisos** | Notificaciones en el móvil por **SimpleX** (cifradas de extremo a extremo) |
| **Configuración** | Edición segura de una lista cerrada de parámetros del `config.toml` |
| **Panel** | Ajustes del propio panel: activar las retiradas de BTC y XMR, pedir o no las contraseñas, cambiar la del panel, generar otra de `asb-controller` y **descargar un backup completo** y **restaurarlo subiéndolo** (o con `scripts/restaurar-backup.sh`) → [docs/panel.md](docs/panel.md) |

Diseño de seguridad:
- **Nunca muestra seeds ni claves del ASB.** Las únicas claves que se pueden ver son las de las direcciones que mines tú, con contraseña.
- **Solo lectura por RPC**, salvo acciones concretas (cambiar la dirección de cobro, devolver depósitos), siempre con contraseña.
- **No mueve fondos**, salvo que actives las retiradas (en **Configuración → Panel**, BTC y XMR por separado): van en dos pasos (revisar y enviar), con contraseña, libreta de direcciones de confianza, límite diario, registro y aviso por SimpleX → [docs/retiradas.md](docs/retiradas.md).
- **HTTPS** con una autoridad propia limitada a tu red privada, y acceso **solo desde la red local** (configurable).
- Antes de cualquier cambio en el ASB comprueba que no haya swaps en curso y **guarda copia** de lo anterior.
- Casi sin dependencias: la biblioteca estándar de Python, `qrcode` (incluida) y `cryptography` (de la distribución en Linux; en macOS, en un entorno virtual del panel que crea el instalador).

## Requisitos

- Linux con **systemd** (Debian 12/13 o Ubuntu 22.04+), **Python 3.11+** con `python3-cryptography`, `openssl` y `curl`.
- O **macOS** (Apple Silicon), con Homebrew: los servicios son LaunchAgents de tu usuario → [docs/macos.md](docs/macos.md).
- El **ASB de eigenwallet**. Si no lo tienes, **el instalador lo instala y configura por ti** (ver abajo). Si ya lo tienes, debe ser un servicio systemd (por defecto `asb`, con `Restart=always`; en macOS, el LaunchAgent `org.asb-panel.asb`) con el **RPC activado** y su contraseña de `asb-controller`.
- El panel debe ejecutarse con **el mismo usuario que el ASB**: así puede reiniciarlo y leer sus logs sin ser root.

Opcional:
- **monero-wallet-cli** para crear archivos de wallet de las direcciones Monero minadas. `install.sh` ofrece instalarlo (o más tarde: `scripts/instalar-monero-cli.sh`, que descarga el paquete oficial de getmonero.org y comprueba su firma). Se detecta en el PATH, en `~/monero-cli`, `~/Descargas`, `~/Downloads`, `/opt` y la app Monero GUI de macOS; o fija `MONERO_CLI`. Si una cartera se minó sin él, sus archivos se crean al usarla o aplicarla.
- **GPU NVIDIA + CUDA** para minar direcciones miles de veces más rápido, en el mismo equipo o en otro de la red (**GPU en red**: una GPU para varias VM o contenedores) → [docs/gpu.md](docs/gpu.md).
- **SimpleX Chat** en el móvil para los avisos.

## Instalación

En **macOS**, sigue [docs/macos.md](docs/macos.md). En un **Debian 13 / Ubuntu 24.04+ recién instalado**, primero lo básico:

```bash
sudo apt update && sudo apt install -y git curl openssl python3 python3-cryptography iproute2 gnupg
```

En Debian, si al instalar pusiste contraseña a root, tu usuario no tiene `sudo`. Añádelo con `su -c "apt install -y sudo && usermod -aG sudo $USER"` y vuelve a iniciar sesión.

Después:

```bash
git clone https://github.com/tit-for-that/asb_controlpanel.git
cd asb_controlpanel
./install.sh
```

El instalador:
1. Comprueba los requisitos.
2. **Si no hay ASB, ofrece instalarlo** (ver «Instalación del ASB»). Si ya lo hay, pregunta su carpeta, su servicio y la contraseña del RPC, y la comprueba.
3. Crea la contraseña para entrar al panel y pregunta qué redes pueden entrar (por defecto, tu red local).
4. Genera la autoridad y el certificado HTTPS para la IP del equipo.
5. Crea y arranca el servicio `asb-panel`.
6. Opcional: compila el minero GPU (o enlaza una GPU de otra máquina) e instala el bot de SimpleX.

Después abre `https://IP-DEL-EQUIPO:8443`. El puerto `8090` solo redirige a HTTPS.

Se puede volver a ejecutar `./install.sh` para actualizar o cambiar la configuración: no borra datos. Si ya hay un panel, pregunta **«¿Usar la configuración existente?»**: con Intro lo deja todo igual y solo actualiza el servicio; con «n» vuelve a preguntar cada cosa. Para quitarlo: `./uninstall.sh` (deja los datos en su sitio).

### Instalación del ASB

Si en el equipo no hay ningún ASB, `install.sh` lo instala con `scripts/instalar-asb.sh`, que también se puede ejecutar por separado. Sin asistente de terminal:
1. **Descarga** la última versión estable de `asb` y `asb-controller` de las [releases de eigenwallet](https://github.com/eigenwallet/core/releases). Para fijar una versión: `ASB_VERSION=5.0.6`.
2. **Verifica la firma GPG** con las claves del proyecto (`scripts/eigenwallet-release-keys.asc`, huellas fijadas en el script). Si no coincide, no instala nada.
3. **Te hace las mismas preguntas que el asistente del ASB** y escribe `config.toml`:
   - La red: **pruebas** (Bitcoin testnet + Monero stagenet, sin valor real) o **real** (mainnet).
   - El puerto P2P.
   - Los servidores Electrum (públicos o los tuyos).
   - El nodo Monero (el «pool» público o el tuyo).
   - El servicio oculto de Tor.
   - Los límites de compra, el margen, los puntos de encuentro y la propina a los desarrolladores.
4. **Genera una contraseña fuerte de `asb-controller`** y su verificador `rpc-auth`. La contraseña se guarda directamente para el panel (`panel/rpc-password`), sin que tengas que escribirla.
5. **Crea el servicio `asb`** (RPC solo en `127.0.0.1:9944`), lo arranca y espera a que responda. En el primer arranque el ASB crea su **seed** (`~/asb/data/seed.pem`), sus wallets y su dirección .onion.

**Haz copia de seguridad de `~/asb/data`**: ahí están la seed y las wallets del ASB.

> Nunca copies la seed y las wallets de otro ASB que siga funcionando. Dos ASB con la misma identidad a la vez pueden estropear swaps y fondos. Para **migrar** de máquina, para primero el antiguo.

### Instalar la autoridad en tus equipos

El panel usa su propia autoridad de certificación. Instálala una vez en cada equipo desde el que entres y el navegador mostrará el candado sin avisos. La autoridad **solo puede firmar certificados para tu red privada y `localhost`**: aunque alguien robara su clave, no serviría para suplantar otras webs.

1. Descárgala: `http://IP-DEL-EQUIPO:8090/ca.crt`
2. Comprueba que la huella SHA-256 coincide con la que mostró el instalador:
   `openssl x509 -in panel-asb-ca.crt -noout -fingerprint -sha256`
3. Instálala:
   - **macOS**: `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain panel-asb-ca.crt`, o doble clic → Acceso a Llaveros → Confiar siempre.
   - **iPhone/iPad**: AirDrop → Ajustes → Perfil descargado → Instalar; luego Ajustes → General → Información → Ajustes de confianza de certificados → activarla.
   - **Android**: Ajustes → Seguridad → Cifrado y credenciales → Instalar certificado → Certificado de CA.
   - **Firefox** (usa su propio almacén): Ajustes → Privacidad y seguridad → Certificados → Ver certificados → Autoridades → Importar.
   - **Linux**: `sudo cp panel-asb-ca.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates`.

El certificado del servidor dura 825 días. Para renovarlo, o si cambia la IP del equipo, usa la tarjeta **Certificado HTTPS** en Configuración → Panel (se carga sin reiniciar), o ejecuta `panel/tls/generar-certs.sh [IP|NOMBRE]...` y luego `sudo systemctl restart asb-panel`. Dentro de la misma red privada la autoridad se conserva, así que no hay que reinstalarla. Un nombre de tu DNS (p. ej. `asb.casa`) u otra red privada necesita `--nueva-autoridad` y volver a instalarla.

## Avisos por SimpleX

Con el bot instalado (`scripts/instalar-simplex-bot.sh`, o desde el instalador):
1. En el panel, abre **Avisos → Vincular móvil**.
2. Escanea el QR con la app de SimpleX. El enlace es de un solo uso: solo tu móvil queda vinculado.
3. Recibirás avisos de:
   - Minados encontrados.
   - Swaps nuevos, cada cambio de estado (BTC del cliente bloqueado, XMR bloqueado, firma recibida, BTC cobrado…), completados o con problemas. Con un swap en curso se mira cada 15 segundos. Los cambios de estado se pueden desactivar en **Avisos**.
   - El ASB caído o recuperado.
   - El nodo Monero caído o desincronizado.
   - El ASB más de 15 minutos sin poder dar precio (los clientes no lo ven), con el motivo: nodo Monero o fuentes de precio.
   - Saldo XMR bajo, disco casi lleno y fallos de la GPU.
4. Puedes escribir al bot `/estado`, `/saldo` (incluye la dirección de cobro BTC externa, si la usas), `/swaps` (los 5 últimos con su estado y las cantidades de BTC y XMR) o `/ayuda`. Son órdenes de solo lectura: nunca mueven fondos ni muestran claves.

La API del bot (`simplex-chat`) escucha solo en `127.0.0.1:5225`. El binario se descarga de las releases oficiales y se verifica su SHA-256.

## Minado de direcciones e identidades

En **Identidad** puedes buscar un texto en:
- **Peer ID** (`12D3KooW…`): sale de la seed del ASB. Solo se cambia si la wallet BTC interna está vacía.
- **.onion** de Tor.
- **Bitcoin** (`bc1q…`): para cobrar los swaps en una dirección tuya.
- **Monero** (`4…`): la wallet del ASB.

Cada tipo tiene su alfabeto (por ejemplo, bech32 no tiene `o`, `i`, `b` ni `1`), así que el panel adapta la palabra y estima el tiempo antes de empezar. Cada resultado se vuelve a calcular en Python antes de guardarlo. Las claves se guardan solo en el equipo, con permisos 600; las de BTC/XMR van a la colección `~/wallets`.

## Configuración

Las opciones se fijan como variables de entorno en el servicio (`sudo systemctl edit asb-panel`). El instalador ya pone las principales. Lista completa: [docs/configuracion.md](docs/configuracion.md).

## Estructura

```
install.sh / uninstall.sh   instalación y desinstalación
panel/                      la aplicación (y, al instalar, sus datos: ignorados por git)
  panel.py                  servidor web + API
  ajustes.py                ajustes del panel (página Panel)
  xmr_retiro.py, btc_spend.py   saldos y retiradas de todas las carteras (Monero y BTC minadas)
  backup.py                 backup completo y su restauración
  avisos.py, simplex_client.py   avisos por SimpleX
  vanity_core.py, vanity_worker.py   minado (CPU) y verificación
  gpu_server.py, gpu_remote.py       GPU en red: servidor y cliente
  gpu/                      minero CUDA (build.sh compila y verifica contra Python)
  tls/generar-certs.sh      autoridad y certificado HTTPS
  lib/qrcode                librería qrcode (BSD, ver NOTICE)
scripts/                    instalar el ASB, servidor de GPU en red, bot de SimpleX, driver NVIDIA, importar una dirección BTC minada en Bitcoin Core (macOS)
docs/                       configuración, GPU, importar en Bitcoin Core
```

## Seguridad: lo que conviene saber

- **No expongas el panel a internet.** Está pensado para la red local. Para entrar desde fuera, usa una VPN (WireGuard, Tailscale…).
- Los datos sensibles se quedan en `panel/`, con permisos 600/700: contraseñas, claves HTTPS, claves minadas y copias de identidades. `.gitignore` los excluye. **No subas esa carpeta tal cual si la has usado.**
- Usa una contraseña del panel distinta de la del RPC.
- Las copias de identidades anteriores (`panel/backups/`) contienen seeds del ASB. Guárdalas como tales.
