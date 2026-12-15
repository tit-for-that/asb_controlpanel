# Configuración

El panel se configura con variables de entorno en su servicio. Para cambiarlas:

```bash
sudo systemctl edit asb-panel     # añade líneas Environment=NOMBRE=valor en [Service]
sudo systemctl restart asb-panel
```

`install.sh` ya fija las principales (puertos, redes, carpeta y servicio del atomic_xmr, URL del RPC).

## Panel

| Variable | Por defecto | Qué es |
|---|---|---|
| `PANEL_PORT` | `8090` | Puerto HTTP. Con HTTPS activo solo redirige y sirve `/ca.crt` |
| `PANEL_TLS_PORT` | `8443` | Puerto HTTPS |
| `PANEL_PUBLIC_PORT` | `8099` | Web pública de la .onion (solo en 127.0.0.1; la trae el atomic_xmr parcheado con `ASB_ONION_HTTP_FORWARD`). `0` la desactiva |
| `ASB_PANEL_TOR` | `127.0.0.1:9052` en el LXC/Docker, `127.0.0.1:9050` en una instalación a mano | SOCKS del Tor del panel (precios, rendezvous .onion y prueba propia del .onion). En el LXC/Docker es el programa `tor` de Supervisor (v1.0.67); `0` lo desactiva (los precios van directos) |
| `PANEL_TLS` | `1` | HTTPS es obligatorio para el panel. Con `0` el panel se niega a arrancar. |
| `PANEL_TLS_DIR` | `panel/tls` | Carpeta con `server.crt`, `server.key` y `ca.crt` |
| `PANEL_BIND` | `0.0.0.0` | Dirección en la que escucha |
| `PANEL_WITHDRAW` | (vacío) | Valor inicial de las retiradas mientras no se cambien en **Configuración → Panel** (`1`: activadas). Con `0` quedan **bloqueadas** y la página no puede activarlas ([panel.md](panel.md)) |
| `MONERO_WALLET_RPC` | junto a `monero-wallet-cli` | Ruta de `monero-wallet-rpc` (para retirar XMR) |
| `SIMPLEX_DIR` | `~/simplex-bot` | Carpeta del bot de SimpleX (entra en el backup) |
| `MAKERS_REGISTRY_URL` | `https://api.unstoppableswap.net/api/list` | Registro público de makers que usa la página Mercado |
| `PANEL_ALLOW` | `192.168.0.0/16,127.0.0.0/8,::1/128` | Redes que pueden conectar; las demás se cortan sin respuesta |

Contraseñas, en la carpeta `panel/` con permisos 600:
- `panel-password`: contraseña para entrar al panel. Si no existe, se usa la del RPC. El panel requiere que al menos una esté configurada.
- `rpc-password`: contraseña interna del RPC del atomic_xmr (la de `asb-controller`). El panel la usa por dentro y no la pide nunca; la única que escribes es la del panel.
- `ajustes.json`: lo que eliges en **Configuración → Panel** (retiradas, contraseña de entrada y sincronización de carteras Monero).
- `xmr-sync/`: copias de las wallets Monero que sincroniza el panel para la tabla «Todas las carteras» (permisos 700).

En **Configuración → Panel** solo cambias la contraseña de acceso al panel. El panel gestiona internamente la credencial RPC de `atomic_xmr`. [Ajustes del panel](panel.md)

## atomic_xmr

| Variable | Por defecto | Qué es |
|---|---|---|
| `ASB_HOME` | `~/asb` | Carpeta con `config.toml` y `data/` |
| `ASB_CONFIG_FILE` | `$ASB_HOME/config.toml` | |
| `ASB_LOG_FILE` | `$ASB_HOME/data/logs/swap-all.log` | |
| `ASB_BTC_DB` | `$ASB_HOME/data/wallet/wallet-post-bdk-1.0/wallet-db.sqlite` | Base de datos de la wallet BTC (solo lectura) |
| `ASB_SERVICE` | `asb` | Servicio del atomic_xmr (unidad systemd, o etiqueta launchd sin el prefijo) |
| `ASB_SERVICE_MANAGER` | `systemd` en Linux, `launchd` en macOS | Gestor de servicios que usa el panel para ver, parar y reiniciar el atomic_xmr |
| `ASB_LAUNCHD_PREFIX` | `org.asb-panel.` | Prefijo de las etiquetas launchd (macOS): `org.asb-panel.asb`, `org.asb-panel.simplex-bot` |
| `ASB_RPC_URL` | `http://127.0.0.1:9944` | RPC del atomic_xmr |
| `ASB_RPC_PASSWORD_FILE` | `panel/rpc-password` | |
| `ASB_BIN` | `/opt/atomic-market/bin/atomic_xmr` si existe (paquete LXC/Docker); si no, `/usr/local/bin/asb` | Binario del maker: valida `config.toml` y lee la versión instalada |
| `ORCHESTRATOR_BIN` | `$ASB_HOME/orchestrator` | Ídem |

## Minado y carteras

| Variable | Por defecto | Qué es |
|---|---|---|
| `WALLETS_DIR` | `~/wallets` | Colección de carteras BTC/XMR minadas |
| `MONERO_CLI` | autodetectado | Ruta de `monero-wallet-cli` (`/opt/atomic-market-monero-cli` del paquete LXC/Docker, PATH, o `~/monero-cli`, `~/Descargas`, `~/Downloads`, `/opt`) |
| `VANITY_PROCS` | núcleos − 2 | Procesos para el minado por CPU |
| `VANITY_ENGINE` | `auto` | `auto`: GPU local, si no la remota, si no la CPU. `local`, `remote` o `cpu` fuerzan una (si falla, siempre se sigue en la CPU) |
| `GPU_REMOTE_FILE` | `panel/gpu-remote.json` | Enlace con la GPU remota (lo crea `gpu_remote.py enlazar`) |

## Avisos

| Variable | Por defecto | Qué es |
|---|---|---|
| `AVISOS` | `1` | `0` desactiva los avisos |
| `SIMPLEX_PORT` | `5225` | Puerto local de la API de `simplex-chat` |
| `SIMPLEX_SERVICE` | `simplex-bot` | Servicio del bot (para mostrar su estado) |

## Servidor de GPU en red (`asb-gpu-worker`)

Variables del servicio `asb-gpu-worker` (las pone `scripts/instalar-gpu-worker.sh`):

| Variable | Por defecto | |
|---|---|---|
| `GPU_WORKER_PORT` | `8445` | Puerto HTTPS |
| `GPU_WORKER_BIND` | `0.0.0.0` | Dirección en la que escucha |
| `GPU_ALLOW` | redes privadas y `127.0.0.0/8` | Redes que pueden conectarse (las demás se cortan antes de leer nada) |
| `GPU_WORKER_DIR` | `panel/gpu-worker` | Clave compartida y certificado |
