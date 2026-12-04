# macOS (Apple Silicon)

El panel y el atomic_xmr funcionan también en un Mac. Probado en Apple Silicon; en un Mac Intel debería funcionar igual (sin probar). Si algo falla en tu Mac, abre un issue con lo que muestra el instalador.

## Diferencias con Linux

| | Linux | macOS |
|---|---|---|
| Servicios | systemd (`asb`, `asb-panel`, `simplex-bot`) | LaunchAgents de tu usuario: `org.asb-panel.asb`, `org.asb-panel.panel`, `org.asb-panel.simplex-bot` en `~/Library/LaunchAgents` |
| Logs de los servicios | `journalctl -u asb` | `~/Library/Logs/asb-panel/` (el log del atomic_xmr sigue en su carpeta de datos, igual que en Linux) |
| Cuándo funcionan | Siempre, desde el arranque | **Con tu sesión abierta** (son servicios de usuario) |
| Cortafuegos | ufw (se abren los puertos) | El de macOS: si está activado, permite las conexiones entrantes a `python3` |
| GPU local | NVIDIA + CUDA | No: los Mac no tienen NVIDIA. Usa la **GPU en red** de otra máquina ([gpu.md](gpu.md)) |

Todo lo demás es igual: las páginas, el HTTPS con tu autoridad, el minado por CPU, los avisos por SimpleX, las carteras y la configuración.

## Instalación

1. Instala [Homebrew](https://brew.sh) y, con él, lo necesario:
   ```bash
   brew install python openssl@3 gnupg git
   ```
   Comprueba que `python3 --version` dice 3.11 o más. Si dice 3.9, se está usando el de Apple: abre una terminal nueva (Homebrew añade `/opt/homebrew/bin` al PATH) o ejecuta `eval "$(/opt/homebrew/bin/brew shellenv)"`.
2. Descarga el panel en una carpeta **sin espacios** e instálalo:
   ```bash
   git clone https://github.com/tit-for-that/asb_controlpanel.git
   cd asb_controlpanel
   ./install.sh
   ```
   El instalador es el mismo que en Linux:
   - Si no hay maker (el `asb` oficial; en el panel, atomic_xmr), descarga la versión para macOS de eigenwallet, comprueba su firma y lo instala en `/usr/local/bin` (pide tu contraseña de administrador para eso).
   - Crea un entorno virtual solo para el panel (`panel/.venv`) con el paquete `cryptography` de PyPI: el Python de Homebrew no deja instalar paquetes con `pip`.
   - Crea los LaunchAgents del atomic_xmr y del panel y los arranca.
   - Ofrece instalar `monero-wallet-cli` (paquete oficial para Mac de getmonero.org, con la firma comprobada) y el bot de SimpleX.
3. Abre `https://IP-DEL-MAC:8443` e instala la autoridad en tus equipos (README → «Instalar la autoridad en tus equipos»).

## Que el atomic_xmr esté siempre encendido

Un atomic_xmr tiene que estar disponible a todas horas: si el Mac se duerme, nadie puede hacer swaps contigo y los swaps en curso se retrasan.

- **No dejes que se duerma.** Desde la terminal:
  ```bash
  sudo pmset -a sleep 0 disksleep 0
  ```
  O en *Ajustes del Sistema → Pantalla bloqueada / Batería → Opciones*: que no entre en reposo con la pantalla apagada. La pantalla sí puede apagarse.
- **Si el Mac se reinicia** (por una actualización, por ejemplo), los servicios no vuelven hasta que inicias sesión. Para que vuelvan solos, activa el inicio de sesión automático en *Ajustes del Sistema → Usuarios y grupos*. No funciona si FileVault está activado.
- Un portátil con la tapa cerrada se duerme aunque cambies esos ajustes, salvo con una pantalla externa y alimentación. Para un atomic_xmr es mejor un Mac mini o un portátil siempre abierto y enchufado.

## Comandos útiles

```bash
launchctl print gui/$(id -u)/org.asb-panel.asb | grep -E "state|pid"   # estado del ASB
launchctl kickstart -k gui/$(id -u)/org.asb-panel.asb                  # reiniciar el ASB
launchctl kickstart -k gui/$(id -u)/org.asb-panel.panel                # reiniciar el panel
tail -f ~/Library/Logs/asb-panel/asb-panel.log                         # log del panel
launchctl bootout gui/$(id -u)/org.asb-panel.asb                       # parar el ASB (no vuelve solo)
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.asb-panel.asb.plist   # volver a arrancarlo
```

El panel reinicia el atomic_xmr igual que en Linux: lo para y launchd lo vuelve a arrancar a los 10 segundos.

## Desinstalar

`./uninstall.sh` quita los LaunchAgents del panel y del bot (sin sudo) y deja los datos en su sitio. El atomic_xmr no se toca. Para quitarlo también:

```bash
launchctl bootout gui/$(id -u)/org.asb-panel.asb
rm ~/Library/LaunchAgents/org.asb-panel.asb.plist
```

Su carpeta (`~/asb`, con la seed y las wallets) no se borra: hazlo a mano solo si estás seguro.

## Problemas conocidos

- **«killed: 9» al arrancar `asb` o `simplex-chat`**: Apple Silicon no ejecuta binarios sin firma de código. El instalador les pone una firma local si no la traen. A mano: `sudo codesign --force --sign - /usr/local/bin/asb`.
- **El panel no se ve desde otros equipos**: revisa el cortafuegos de macOS (*Ajustes del Sistema → Red → Cortafuegos → Opciones*) y permite `python3`.
- **El panel no arranca tras actualizar Python con Homebrew** (`brew upgrade`): el entorno virtual apunta a la versión anterior. Vuelve a ejecutar `./install.sh`; si el entorno no funciona, lo crea de nuevo.
- **`Hace falta OpenSSL 3`**: el `openssl` de macOS es LibreSSL. Instala `brew install openssl@3`; el instalador lo busca solo.
- **«Bootstrap failed: 5: Input/output error» al instalar o reiniciar un servicio**: `launchctl bootout` es asíncrono y launchd aún no había soltado el servicio. El instalador ya espera y reintenta. A mano: `launchctl bootout gui/$(id -u)/org.asb-panel.panel; sleep 3; launchctl enable gui/$(id -u)/org.asb-panel.panel; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.asb-panel.panel.plist` (es el panel; para otro servicio cambia `panel` por `asb` o `simplex-bot`).
