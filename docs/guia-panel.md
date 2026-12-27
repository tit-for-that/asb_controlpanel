# Guía de administración del panel

## Qué hace

| Página | |
|---|---|
| **Estado** | Servicio del atomic_xmr, saldos BTC/XMR, precio ofrecido, conexiones, Tor, errores recientes |
| **Swaps** | Lista de swaps con su estado; devolver el depósito anti-spam retenido. El detalle de cada swap (v1.0.72) trae la línea de tiempo con las confirmaciones en vivo «[ N / 10 ]» de cada tx (bloqueo BTC del cliente, bloqueo XMR, cobro, cancelación, reembolso o castigo; BTC por el Electrum del atomic_xmr, XMR por la copia de su cartera) y los datos por secciones: cantidades con su valor en € al precio del momento del swap (guardado al verlo; en los antiguos, «≈ aproximado» del historial de precios, o «sin datos»), transacciones con hash acortado, copiar y explorador, cliente y tiempos |
| **Swaps → BTC → XMR → Swaps** | Los makers encontrados, con el estado de su **prueba de reserva** (v1.0.97): si demuestran que tienen el XMR que ofrecen. El atomic_btc la comprueba con el nodo Monero de Ajustes, mientras busca y otra vez justo antes de comprar. A un maker sin prueba, con una no válida o que no cubre lo que ofrece no se le puede comprar. «Sin comprobar» es que el nodo aún no ha contestado: se puede pedir la compra, pero sin una prueba válida no empieza ni se bloquea BTC. Un swap ya empezado se reanuda igual |
| **Swaps → BTC → XMR → Ajustes** | Los nodos del atomic_btc en listas, como las del atomic_xmr: puntos de encuentro, servidores Electrum y nodo Monero (los del atomic_xmr o unos propios), con papelera y un campo para añadir. **Sólo rendezvous .onion** deja de usar los puntos de encuentro que no lo son (salen en gris) y necesita al menos uno; no afecta a Electrum ni al nodo Monero. **Usar Tor para todo el atomic_btc** manda por Tor todo lo que sale de tu red (puntos de encuentro, makers, Electrum, nodo Monero y comisiones de mempool.space); van directas las IP privadas y los nombres .lan, .local, .home.arpa y .m4k que lleven a una, y lo que no puede ir por Tor da error en vez de salir directo. Cada fila dice si va «por Tor» o «directo». **Sólo makers .onion** oculta los demás de la lista y no les compra, tampoco en la compra automática. Las tres vienen sin marcar y se guardan con el resto de ajustes (v1.0.91). Un punto de encuentro .onion puede tardar uno o varios minutos en contestar la primera vez: la tabla de **Swaps** dice cuánto lleva arrancado Tor, si se está conectando o reintentando y el último error, y se reintenta solo (v1.0.92). Si una conexión se queda muda, la herramienta la cierra, se vuelve a conectar y pregunta otra vez: hacen falta dos consultas seguidas sin respuesta; con una sola (v1.0.94) un Tor lento perdía la conexión sin parar. Cada dirección se marca y se reintenta por separado, con hasta 60 s por Tor (90 s las .onion), y la tabla dice en qué fase se quedó cada una (Tor, TLS o saludo). **Parar** deja la búsqueda parada, también al recargar o reiniciar el panel, hasta pulsar **Buscar**. **Probar la conexión** mira hasta dónde se llega en cada dirección, sin Tor (DNS, TCP y TLS; el punto de encuentro ve tu IP) y por el Tor del panel; con una casilla de Tor marcada solo prueba por Tor. Debajo sale la carga del equipo y la CPU de la búsqueda. Si el Tor de la búsqueda no avanza en 3 min o sus datos están dañados, el panel los aparta en `tor.apartado` y empieza de cero, como mucho una vez por hora. La herramienta ya no resuelve la prueba de trabajo que anuncian los makers .onion: gastaba varios núcleos (v1.0.95) |
| **Swaps → Contabilidad** | El libro de cuentas (v1.0.98), solo de lectura: ingresos y retiradas externas, transferencias entre carteras propias («interna», fuera de ingresos y salidas), swaps vendidos y comprados, reembolsos, castigos, depósitos anti-spam y comisiones de todas las carteras del panel (las del atomic_xmr y el atomic_btc, las minadas y la dirección de cobro BTC). Cada fila lleva su importe, la comisión, el valor en € al precio de ese momento («≈» si es aproximado, «sin precio» si no se guardó ninguno), la transacción y el swap. Arriba, el resumen del periodo: saldos al empezar y al acabar, ingresos, retiradas, comisiones, volumen y margen de los swaps frente al mercado, y el **resultado neto** = margen de los swaps ± depósitos y castigos − comisiones (no cuenta ingresos, retiradas ni lo que sube o baja el precio de lo guardado). Filtros por cartera, tipo y moneda (solo cambian la lista) y **Exportar CSV** con el periodo y los filtros. El XMR de una compra, el que vuelve de un reembolso y, si falta la transacción anterior, el BTC devuelto se asocian a su swap por importe y fecha, y la fila lo dice |
| **Wallets** | Wallets del atomic_xmr, dirección de cobro BTC externa, QR de depósito y una tabla con **todas las carteras** (las del atomic_xmr y las minadas) con su saldo, desde la que puedes retirar de cada una si lo activas, con libreta y límite, y **repartir el saldo XMR** en varias partes para atender varios swaps seguidos |
| **Nodo** | Salud del nodo Monero (latencia, sincronización, historial) y cambio a un nodo de reserva |
| **Precios** | Dos pestañas. **Precios**: con un nodo-cripto, su precio y sus exchanges y swaps en uso (las fuentes propias del panel no se piden ni se enseñan); el precio de mercado que usa el atomic_xmr (fuente, sats y BTC por XMR), el que ofrece con su comisión (mercado × (1 + `maker.ask_spread`)), las cantidades mínima y máxima por swap y, si el RPC responde, la cotización en vivo (`get_current_quote`) con avisos si no cuadra (cambio sin reiniciar, saldo XMR que no llega al máximo, mínimo subido por comisiones); y las fuentes del precio XMR/BTC (URL propia, CoinGecko, Kraken, Wagyu y ChangeNOW; ninguna pide clave) con su precio, edad, estado, ruta y diferencia con la mediana. Avisa si la elegida se separa más de un 3 % de la mediana. **Configuración**: con un nodo-cripto, qué exchange o swap suyo se prefiere, su orden y cuáles se usan, con todo lo que da el nodo (ver «Nodo-cripto»); sin él, fuente del atomic_xmr y orden de respaldo (si la elegida falla o su precio se queda viejo, el panel escribe el de la siguiente), cuáles se piden y cada cuánto (CoinGecko, como mínimo cada minuto), la URL propia, la comisión en %, las cantidades por swap la antigüedad máxima que acepta el atomic_xmr (`maker.price_ticker_validity_duration_secs`) y el precio mínimo de venta (`maker.min_ask_price_btc_per_xmr`, en BTC por XMR; vacío = sin tope): el atomic_xmr nunca ofrece por debajo, ya con la comisión, y cuando el tope actúa se ve en Estado y se avisa una vez, en la campana y por SimpleX. Lo del panel se aplica al momento; lo de config.toml, al reiniciar el atomic_xmr (botón en la página; no reinicia con swaps en curso). Todo pide la contraseña de asb-controller |
| **Red** | Pestaña **Conexiones**: todas las conexiones del atomic_xmr y si van por Tor (clientes que llegan al .onion, relés de Tor, nodo Monero, Electrum, fuentes de precio y puntos de encuentro; IP local y de internet). Pestaña **Logs de conexión**: los errores y entradas de conexión del atomic_xmr por franjas. Pestaña **Información**: red local del equipo (interfaces, IP, puerta de enlace, DHCP, DNS) y, al pulsar los botones, IP pública, DNS vistos desde fuera y test de conexión. Pestaña **Nym**: cliente NymVPN para todo el servidor (ver más abajo) |
| **Mercado** | Makers activos con su precio, markup sobre el mercado, mínimo y máximo, como la lista de la app de eigenwallet (registro público), en qué puesto queda tu atomic_xmr y un asistente para comprar XMR con el BTC del atomic_xmr |
| **Identidad** | Minado de **Peer ID**, **.onion**, direcciones **Bitcoin** (bc1q) y **Monero** personalizadas, sueltas o **en grupo** (una palabra en las cuatro), y aplicarlas al atomic_xmr |
| **Logs** | Registro del atomic_xmr filtrable |
| **Updates** | Versión instalada y disponible, notas de la versión y, en el paquete LXC, **Actualizar ahora** con un clic: barra de progreso con cada paso (descarga en MB, SHA-256, instalación, reinicio), sigue sola tras el reinicio del panel (v1.0.71) |
| **Avisos** | Notificaciones en el móvil por **SimpleX** (cifradas de extremo a extremo) |
| **Configuración** | Una sola página con tres secciones: **Panel**, **atomic_xmr** y **Nodo-cripto** (`/config/panel`, `/config/atomic-xmr`, `/config/nodo-cripto`; las direcciones de antes, `/panel` y `/config`, llevan a la suya) |
| **Configuración → atomic_xmr** | Edición segura de una lista cerrada de parámetros del `config.toml`. La ayuda de cada parámetro sale en un globo al pasar el ratón por su nombre (o al enfocarlo con el teclado o tocarlo). El margen (`maker.ask_spread`), la propina y el depósito anti-spam se escriben en % (2 = 2 %); el panel guarda la fracción (0.02). El margen admite negativos hasta −50 % (vendes por debajo del mercado). `maker.developer_tip_address` cambia la dirección Monero que recibe la propina (vacío = la de los desarrolladores de eigenwallet, que se muestra con un botón para copiarla). **Sólo rendezvous .onion**, junto a la lista de puntos de encuentro, deja de usar los que no lo son sin borrarlos ni reiniciar (v1.0.93) |
| **Configuración → Panel** | Ajustes del propio panel: activar las retiradas de BTC y XMR, pedir o no la contraseña de entrada (la única: lo crítico pide volver a escribirla), cambiarla y **descargar un backup completo**, **copiarlo cifrado a un NAS** (a mano o automático, SMB o SFTP) y **restaurarlo** (subiéndolo, desde el NAS o con `scripts/restaurar-backup.sh`) → [docs/panel.md](panel.md) |

Diseño de seguridad:
- **Nunca muestra seeds ni claves del atomic_xmr.** Las únicas claves que se pueden ver son las de las direcciones que mines tú, con contraseña.
- **Solo lectura por RPC**, salvo acciones concretas (cambiar la dirección de cobro, devolver depósitos), siempre con contraseña.
- **No mueve fondos**, salvo que actives las retiradas (en **Configuración → Panel**, BTC y XMR por separado): van en dos pasos (revisar y enviar), con contraseña, libreta de direcciones de confianza, límite diario, registro y aviso por SimpleX → [docs/retiradas.md](retiradas.md).
- **HTTPS** con una autoridad propia limitada a tu red privada, y acceso **solo desde la red local** (configurable).
- Antes de cualquier cambio en el atomic_xmr comprueba que no haya swaps en curso y **guarda copia** de lo anterior.
- Casi sin dependencias: la biblioteca estándar de Python, `qrcode` (incluida) y `cryptography` (de la distribución en Linux; en macOS, en un entorno virtual del panel que crea el instalador).

## Requisitos

- Linux con **systemd** (Debian 12/13 o Ubuntu 22.04+), **Python 3.11+** con `python3-cryptography`, `openssl` y `curl`.
- O **macOS** (Apple Silicon), con Homebrew: los servicios son LaunchAgents de tu usuario → [docs/macos.md](macos.md).
- El **atomic_xmr de eigenwallet**. Si no lo tienes, **el instalador lo instala y configura por ti** (ver abajo). Si ya lo tienes, debe ser un servicio systemd (por defecto `asb`, con `Restart=always`; en macOS, el LaunchAgent `org.asb-panel.asb`) con el **RPC activado** y su contraseña de `asb-controller`.
- El panel debe ejecutarse con **el mismo usuario que el atomic_xmr**: así puede reiniciarlo y leer sus logs sin ser root.

Opcional:
- **monero-wallet-cli** para crear archivos de wallet de las direcciones Monero minadas. `install.sh` ofrece instalarlo (o más tarde: `scripts/instalar-monero-cli.sh`, que descarga el paquete oficial de getmonero.org y comprueba su firma). En el paquete LXC lo instala solo el actualizador (como root, en `/opt/atomic-market-monero-cli`, también al instalar y al actualizar), y si falta, Identidad y Wallets muestran el botón **Instalar monero-wallet-cli**; la imagen Docker lo trae de serie. Se detecta primero ahí, luego en el PATH, en `~/monero-cli`, `~/Descargas`, `~/Downloads`, `/opt` y la app Monero GUI de macOS; o fija `MONERO_CLI`. Si una cartera se minó sin él, sus archivos se crean al usarla o aplicarla.
- **GPU NVIDIA + CUDA** para minar direcciones miles de veces más rápido, en el mismo equipo o en otro de la red (**GPU en red**: una GPU para varias VM o contenedores) → [docs/gpu.md](gpu.md).
- **SimpleX Chat** en el móvil para los avisos.

## Instalación

En **macOS**, sigue [docs/macos.md](macos.md). En un **Debian 13 / Ubuntu 24.04+ recién instalado**, primero lo básico:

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
2. **Si no hay maker (el `asb` oficial de eigenwallet, que el panel llama atomic_xmr), ofrece instalarlo** (ver «Instalación del maker»). Si ya lo hay, pregunta su carpeta, su servicio y la contraseña del RPC, y la comprueba.
3. Crea la contraseña para entrar al panel y pregunta qué redes pueden entrar (por defecto, tu red local).
4. Genera la autoridad y el certificado HTTPS para la IP del equipo.
5. Crea y arranca el servicio `asb-panel`.
6. Opcional: compila el minero GPU (o enlaza una GPU de otra máquina) e instala el bot de SimpleX.

Después abre `https://IP-DEL-EQUIPO:8443`. El puerto `8090` solo redirige a HTTPS.

Se puede volver a ejecutar `./install.sh` para actualizar o cambiar la configuración: no borra datos. Si ya hay un panel, pregunta **«¿Usar la configuración existente?»**: con Intro lo deja todo igual y solo actualiza el servicio; con «n» vuelve a preguntar cada cosa. Para quitarlo: `./uninstall.sh` (deja los datos en su sitio).

### Instalación del maker

En una instalación a mano el maker es el `asb` oficial de eigenwallet (en el panel aparece como atomic_xmr; el paquete del LXC y Docker trae su propia versión con ese nombre). Si en el equipo no hay ninguno, `install.sh` lo instala con `scripts/instalar-asb.sh`, que también se puede ejecutar por separado. Sin asistente de terminal:
1. **Descarga** la última versión estable de `asb` y `asb-controller` de las [releases de eigenwallet](https://github.com/eigenwallet/core/releases). Para fijar una versión: `ASB_VERSION=5.0.6`.
2. **Verifica la firma GPG** con las claves del proyecto (`scripts/eigenwallet-release-keys.asc`, huellas fijadas en el script). Si no coincide, no instala nada.
3. **Te hace las mismas preguntas que el asistente del `asb`** y escribe `config.toml`:
   - La red: **pruebas** (Bitcoin testnet + Monero stagenet, sin valor real) o **real** (mainnet).
   - El puerto P2P.
   - Los servidores Electrum (públicos o los tuyos).
   - El nodo Monero (el «pool» público o el tuyo).
   - El servicio oculto de Tor.
   - Los límites de compra, el margen, los puntos de encuentro y la propina a los desarrolladores.
4. **Genera una contraseña fuerte de `asb-controller`** y su verificador `rpc-auth`. La contraseña se guarda directamente para el panel (`panel/rpc-password`), sin que tengas que escribirla.
5. **Crea el servicio `asb`** (RPC solo en `127.0.0.1:9944`), lo arranca y espera a que responda. En el primer arranque el atomic_xmr crea su **seed** (`~/asb/data/seed.pem`), sus wallets y su dirección .onion.

**Haz copia de seguridad de `~/asb/data`**: ahí están la seed y las wallets del atomic_xmr.

> Nunca copies la seed y las wallets de otro atomic_xmr que siga funcionando. Dos atomic_xmr con la misma identidad a la vez pueden estropear swaps y fondos. Para **migrar** de máquina, para primero el antiguo.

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
1. En el panel, abre **Configuración → Avisos → Avisos SimpleX → Vincular móvil**.
2. Escanea el QR con la app de SimpleX. El enlace es de un solo uso: solo tu móvil queda vinculado.
3. Recibirás avisos de:
   - Minados encontrados.
   - Swaps nuevos, cada cambio de estado (BTC del cliente bloqueado, XMR bloqueado, firma recibida, BTC cobrado…), completados o con problemas. Con un swap en curso se mira cada 15 segundos. Los cambios de estado se pueden desactivar en **Avisos SimpleX**.
   - El atomic_xmr caído o recuperado.
   - El nodo Monero caído o desincronizado.
   - El atomic_xmr más de 15 minutos sin poder dar precio (los clientes no lo ven), con el motivo: nodo Monero o fuentes de precio.
   - Saldo XMR bajo, disco casi lleno y fallos de la GPU.
4. Puedes escribir al bot `/estado`, `/saldo` (cada cartera de **Wallets → Carteras** con saldo, en uso o no: las BTC minadas o guardadas, la dirección de cobro externa, el monedero de atomic_btc y las Monero; la wallet XMR del atomic_xmr siempre, la BTC interna solo si no está a 0; con su etiqueta, la dirección acortada, lo pendiente o bloqueado y los totales), `/swaps` (los 5 últimos con su estado y las cantidades de BTC y XMR) o `/ayuda`. Son órdenes de solo lectura: nunca mueven fondos ni muestran claves.

5. En **Avisos SimpleX → Configuración** (`/avisos#configuracion`; la dirección antigua `/avisos` sigue valiendo) puedes cambiar el texto de cada aviso, agrupados (Swaps, estados de los swaps, Comprar XMR, atomic_xmr, Red y Tor, Carteras y retiradas, Sistema). Cada uno muestra sus `{marcadores}` (se insertan con un clic; los obligatorios van resaltados), una vista previa con datos de ejemplo, «Restaurar» (vuelve al de fábrica) y «Enviar prueba» (lo manda al móvil con los datos de ejemplo, aunque no esté guardado). Al guardar se comprueba que no haya marcadores desconocidos ni falten los obligatorios, que no pase de 1000 caracteres y que no lleve HTML. Solo se guardan los textos cambiados, en `panel/avisos-textos.json` (entra en los backups); si uno fallara al enviarse, sale el de fábrica y se anota en el registro. Los estados de los swaps cambian en los avisos y en `/swaps`; la línea de tiempo de la página **Swaps** sigue con los de fábrica.

La API del bot (`simplex-chat`) escucha solo en `127.0.0.1:5225`. El binario se descarga de las releases oficiales y se verifica su SHA-256.

## Avisos del panel (campana y sonido)

**Configuración → Avisos → Avisos del panel** (`/avisos/panel`, v1.0.70) muestra los mismos avisos en el navegador, sin bot ni móvil:

- Una **campana** en el menú de todas las páginas, con el número de avisos sin leer y un desplegable con los 50 últimos (marcar uno o todos como leídos). El panel guarda esos 50 en `panel/avisos-panel-state.json`.
- **Sonido** al llegar cada aviso nuevo: activable, con volumen y tres sonidos (campana, doble tono, suave) hechos con WebAudio, sin archivos. **Probar sonido** lo reproduce. Los navegadores no dejan sonar nada hasta que pulsas algo en la página: el primer clic o tecla lo activa, y si antes llega un aviso la campana lo recuerda. Al abrir el panel no vuelven a sonar los avisos viejos.
- **Notificaciones del escritorio** (opcionales, por navegador): al activarlas el navegador pide permiso; salen cuando la pestaña del panel no está a la vista.
- Su propio **Qué avisar** (`panel/avisos-panel.json`): puedes tener en la campana avisos que no quieres en el móvil, o al revés. Los umbrales (saldo XMR mínimo, disco), los importes y los textos son los de Avisos SimpleX. Los avisos de seguridad (contraseñas, ajustes, backups, claves) llegan siempre.

La campana pregunta cada 15 s y deja de preguntar con la pestaña oculta (cada 60 s si tienes las notificaciones del escritorio activadas).

## Minado de direcciones e identidades

En **Identidad** puedes buscar un texto en:
- **Peer ID** (`12D3KooW…`): sale de la seed del atomic_xmr. Solo se cambia si la wallet BTC interna está vacía.
- **.onion** de Tor.
- **Bitcoin** (`bc1q…`): para cobrar los swaps en una dirección tuya.
- **Monero** (`4…`): la wallet del atomic_xmr.

Arriba, fija al bajar, va la identidad actual: Peer ID, .onion, dirección XMR del atomic_xmr y dirección BTC de cobro, una por línea, recortadas por el medio (enteras al pasar el ratón) y con botón de copiar. Debajo, pestañas (con enlace propio, y el panel recuerda la última):
- **Generar** (`#generar`): una palabra en las cuatro a la vez, o cada tipo suelto.
- **Minería** (`#mineria`): el minado en curso y los grupos (aplicar, reintentar, cancelar).
- **Guardadas** (`#guardadas`): los resultados por tipo (Peer ID, .onion, Monero, Bitcoin; lo más nuevo primero dentro de cada uno), para aplicar o borrar.
- **Carteras** (`#carteras`): las carteras Monero y Bitcoin minadas («Usar…», «Ver claves», «Corregir altura»).
- **Rotación** (`#rotacion`): rotación automática del Peer ID (apagada de serie). Marca los Peer ID entre los que rotar (al menos dos) y el tiempo (de 10 a 1440 min, 30 de serie). Cada minuto el panel mira si toca: cuando no hay ningún swap sin terminar (tampoco los que esperan cancelación, reembolso, castigo o el depósito anti-spam), no ha empezado ninguno en ese tiempo y el Peer ID actual lleva al menos ese tiempo, pasa al siguiente marcado de la lista, en orden. Lo hace igual que «Aplicar» (copia de lo anterior en `backups/`, reinicio del atomic_xmr; la .onion, la wallet Monero y el destino BTC no cambian), lo anota en `cambios.log` y avisa por SimpleX («Peer ID rotado», en Avisos). No rota con el atomic_xmr detenido a mano, durante otro cambio de identidad ni si el cambio de Peer ID está bloqueado (p. ej. la wallet BTC interna con saldo). Guardar pide la contraseña del panel; si marcas el Peer ID actual y no estaba guardado, su clave se guarda con los demás para poder volver a él. Los ajustes van en `panel/rotacion.json` (solo Peer ID públicos), que entra en los backups.
- **Copias** (`#copias`): las identidades anteriores, para restaurarlas.

Las explicaciones largas salen al pasar el ratón (o tocar) por el nombre marcado con ⓘ, como en Configuración.

Cada tipo tiene su alfabeto (por ejemplo, bech32 no tiene `o`, `i`, `b` ni `1`), así que el panel adapta la palabra y estima el tiempo antes de empezar. Cada resultado se vuelve a calcular en Python antes de guardarlo. Las claves se guardan solo en el equipo, con permisos 600; las de BTC/XMR van a la colección `~/wallets`.

## Configuración

Las opciones se fijan como variables de entorno en el servicio (`sudo systemctl edit asb-panel`). El instalador ya pone las principales. Lista completa: [docs/configuracion.md](configuracion.md).

## Estructura

```
install.sh / uninstall.sh   instalación y desinstalación
panel/                      la aplicación (y, al instalar, sus datos: ignorados por git)
  panel.py                  servidor web + API
  ajustes.py                ajustes del panel (página Panel)
  xmr_retiro.py, btc_spend.py   saldos y retiradas de todas las carteras (Monero y BTC minadas)
  criptonodo.py             lectura del JSON de un nodo-cripto
  backup.py                 backup completo y su restauración (y el cifrado de las copias del NAS)
  nas.py                    copia en el NAS (SMB con smbclient, SFTP con paramiko), programación y retención
  avisos.py, simplex_client.py   avisos por SimpleX
  vanity_core.py, vanity_worker.py   minado (CPU) y verificación
  gpu_server.py, gpu_remote.py       GPU en red: servidor y cliente
  gpu/                      minero CUDA (build.sh compila y verifica contra Python)
  tls/generar-certs.sh      autoridad y certificado HTTPS
  lib/qrcode                librería qrcode (BSD, ver NOTICE)
scripts/                    instalar el ASB, servidor de GPU en red, bot de SimpleX, driver NVIDIA, importar una dirección BTC minada en Bitcoin Core (macOS)
docs/                       configuración, GPU, importar en Bitcoin Core
```

## Nodo-cripto (Configuración → Nodo-cripto)

Con un nodo-cripto en casa basta con escribir su IP (o un nombre, o la URL completa del JSON). «Leer» trae `http://<ip>:8090/api/nodos.json` y, al lado, `prices.json`, y enseña los nodos, su red, si están sincronizados, el precio de ahora y su exchange de origen. Nada cambia hasta «Aplicar» (pide la contraseña del panel), que pone todo de una vez:

- **Precios**: el precio de atomic_xmr, los saldos en euros y las gráficas salen solo del nodo.
- **Exploradores**: los enlaces de Bitcoin y Monero, por https (certificado propio, que el navegador pide aceptar una vez) o por http.
- **Nodos de atomic_xmr** (`config.toml`, con copia del anterior): el servidor Electrum del nodo delante de los que ya hubiera y el nodo Monero (RPC restringido). Se usa Electrum por `tcp://`, porque atomic_xmr no acepta un certificado propio en `ssl://`. Cada uno se puede desmarcar. Se usan al reiniciar atomic_xmr; sin swaps en curso se ofrece «Aplicar y reiniciar».

No se aplica nada de un nodo de otra red que la de atomic_xmr, y uno parado o sin sincronizar no se puede poner en `config.toml`. Una vez aplicado, el panel vuelve a leer `nodos.json` cada media hora: los exploradores se actualizan solos (si no los has cambiado a mano) y, si cambian Electrum o Monero, solo avisa. Lo leído se guarda en `panel/cripto-nodo.json` y va en los backups. El asistente de instalación tiene el mismo campo.

**Precios del nodo.** Con el nodo aplicado, el panel no pregunta nada a CoinGecko, a los exchanges ni a la URL propia. Lee `prices.json` cada 2 min (de 1 a 5), y cada 5 min los máximos y mínimos, directo por la red local, sin Tor. En Estado → Precios → Configuración sale cada exchange y cada swap del nodo con sus precios, hora, intervalo, prioridad, nota y último error; la conexión del nodo (Tor, internet o apagada), la comparación entre exchanges, los swaps en los dos sentidos, los extremos de 24 h, 7 y 30 días y el historial de cada fuente. Se elige la preferida, el orden y cuáles se usan: atomic_xmr usa la primera con un precio reciente (menos de 15 min o de 3 veces su intervalo). La primera vez vale el orden del nodo, con los swaps al final; de los swaps se elige una dirección para todos, junto a «Fuente preferida»: **1 XMR → BTC** (por defecto: los BTC que dan por 1 XMR; la comisión baja el precio) o **1 BTC → XMR** (1 ÷ los XMR que dan por 1 BTC; la comisión lo sube). Si un swap no trae la dirección elegida, no se usa la otra: se pasa a la siguiente fuente. Una fuente nueva en el nodo entra la última y desactivada, con aviso. Qué fuentes consulta el nodo, cada cuánto y por dónde se cambia en su propia administración (hay un enlace).

**Si el nodo falla** no hay respaldo: se sigue con el último precio hasta que caduca para atomic_xmr (`maker.price_ticker_validity_duration_secs`, 1 h por defecto) y entonces deja de cotizar. Se avisa en la campana al minuto y por SimpleX a los 10 min (o antes, si al precio le queda menos), con la hora a la que dejará de ofertar; también se ve en Estado. Si una fuente cambia más de un 10 % de golpe y las demás del nodo no lo confirman (5 %), se pasa a la siguiente; si solo hay una, hacen falta tres lecturas. «Dejar de usar sus precios», en la misma página, devuelve las fuentes propias con la configuración que tenían.

## NymVPN (Red → Nym)

La pestaña **Nym** conecta **todo el servidor** a la red de Nym con el cliente oficial (`nym-vpnd` + `nym-vpnc`, versión 2026.17.0, Linux x86_64). Desde ella se instala o actualiza el cliente, se conecta y desconecta, se elige el modo (**dVPN**, 2 saltos con WireGuard, o **Mixnet**, 5 saltos), el país o el nodo de entrada y de salida, se inicia sesión con la frase de recuperación y se ven y eliminan los dispositivos de la cuenta.

Valores por defecto: dVPN, entrada y salida al azar, **red local permitida**, **bloqueo sin VPN** activado y **atomic_xmr fuera de Nym** activado.

- **Permitir la red local (bypass LAN)**: las redes privadas (10/8, 172.16/12, 192.168/16, enlace local) no pasan por Nym. El panel, Proxmox y los nodos de tu red (Electrum, Monero) siguen accesibles. `nym-vpnd` solo deja fuera del túnel las rutas directas de la tabla `main` (`lookup main suppress_prefixlength 0`), así que la respuesta a un equipo de **otra** subred privada (p. ej. el navegador en 192.168.5.x y el servidor en 192.168.1.x) se iría por el túnel. Por eso el ayudante root marca con `0x14d` (tabla `inet atomic_market_lan`) todo lo que sale hacia redes privadas, salvo lo que va al propio equipo y las rutas concretas de la tabla del túnel (los extremos 10.1.x del túnel de `nym-vpnd`), y añade sus propias reglas de rutas (`ip rule`): las redes privadas van por la tabla `main` (por la puerta de enlace de tu red si no son la tuya) salvo las rutas concretas del túnel. La marca hace que la regla de `nym-vpnd` que mete todo en el túnel (`not fwmark 0x14d lookup 333`) no se aplique y que su cortafuegos lo deje salir, así que funciona sea cual sea el orden de las reglas. Ese orden cambia solo: `nym-vpnd` añade sus reglas sin prioridad y el kernel les da la de la primera regla menos uno, así que en cada reconexión (también al cambiar el DNS de la red local) quedan delante de las nuestras; la vigilancia del panel lo ve en un minuto y el ayudante vuelve a poner las nuestras justo delante (sin quitarlas antes). Están puestas siempre que se permita la red local, también con Nym desconectado (entonces no cambian nada), para que ya estén si `nym-vpnd` conecta solo al arrancar. Antes de conectar, el panel comprueba con `nym-vpnc lan get` que `nym-vpnd` permite la red local; si no puede comprobarlo, no conecta.
- **DNS de la red local** (opcional): con Nym, los nombres los resuelve el DNS de Nym por el túnel y `nym-vpnd` rechaza cualquier otro DNS, así que los nombres de tu red (p. ej. un nodo en `cryptonode.lan`) no se resuelven. Si escribes aquí la IP del DNS de tu red, `nym-vpnd` lo usa (`nym-vpnc dns custom`) y lo deja salir por la red local (la tabla `inet atomic_market_lan` también lo marca con `0x14d`, como todo lo que va a redes privadas). Tu DNS resolverá también los nombres de internet: quien lo gestione (o tu operador, si tu DNS no los cifra) los verá.
- **Bloquear sin VPN (kill switch)**: mientras Nym está activado, una tabla de nftables (`inet atomic_market_nym`) solo deja salir a internet el tráfico de los usuarios que no son root (el atomic_xmr con su Tor y el panel) por el túnel de Nym. Si el túnel se cae, tarda en conectar o se reinicia el equipo, el atomic_xmr se queda sin internet en lugar de salir con la IP del servidor. La red local sigue abierta y los procesos de root (el propio `nym-vpnd`, apt) no se bloquean. El propio `nym-vpnd` también bloquea mientras reconecta. **Desconectar** apaga Nym del todo: quita el bloqueo y el servidor vuelve a salir directamente. Lo que muestra la pestaña (bloqueo, cortafuegos de `nym-vpnd`, reglas de la red local) es lo que el ayudante root ve de verdad en nftables y en `ip rule`, no lo que el panel cree haber pedido. El bloqueo rechaza (no descarta) lo que no puede salir y deja salir siempre las respuestas a quien se conecta al panel. Ojo: mientras conecta, sin conexión o en error, `nym-vpnd` bloquea internet por su cuenta (también a root); eso no es el kill switch y solo se quita desconectando. Las actualizaciones del panel funcionan con el bloqueo puesto: si el panel no llega a GitHub, se lo pregunta al actualizador, que es root.
- **Vuelta atrás automática**: al conectar o al cambiar la configuración con Nym activado, el ayudante root programa deshacer el cambio a los 150 s (`atomic-market-nym-revert`, con `systemd-run`). El panel lo confirma en cuanto el navegador le sigue llegando después del cambio (y, al conectar, cuando Nym ya está conectado). Si no llega la confirmación, se desconecta Nym, se quita la conexión automática y se quitan el bloqueo, las reglas y «atomic_xmr fuera de Nym»; si `nym-vpnd` no suelta su cortafuegos, se para el servicio y se borran su tabla y sus reglas de rutas. La pestaña avisa de lo que se deshizo.
- **atomic_xmr fuera de Nym (Tor directo)**: el Tor del atomic_xmr sale directo por tu conexión y el resto del servidor (panel, compra de XMR, sistema) sigue por Nym. El atomic_xmr solo habla con Tor y con la red local, así que las contrapartes siguen sin ver tu IP, y Tor no pierde velocidad ni estabilidad dentro del túnel. Cómo funciona: el ayudante root pasa el proceso del atomic_xmr a un cgroup propio (`asb-direct`, hijo del de su servicio) y la tabla `inet atomic_market_asb` marca sus paquetes con `0x14d`, la marca que `nym-vpnd` reserva para el tráfico que va fuera del túnel: sus reglas de enrutado lo mandan por la tabla `main` y su cortafuegos lo deja salir como túnel dividido (también con el bloqueo sin VPN, que acepta esa marca). El DNS no se marca. Con el cliente de Nym instalado y la opción activada, el atomic_xmr **nace** dentro de `asb-direct` (`atomic_xmr-start` lo pide y espera antes de arrancarlo), también con Nym desconectado: el kernel fija el cgroup de cada conexión al abrirla, y una conexión de Tor abierta fuera de `asb-direct` nunca llevaría la marca. La tabla se mantiene mientras el atomic_xmr se reinicia y un temporizador del ayudante (`atomic-market-nym-asb-watch.timer`, cada 20 s) vuelve a ponerlo todo si falta algo. Se quita solo al desactivar la opción.
- **Reinicio del atomic_xmr tras cambiar Nym** (v1.0.63): al conectar, desconectar, reconectar, «Nueva ruta», cambiar la configuración con Nym conectado, o si `nym-vpnd` reconecta o se cae por su cuenta, las conexiones que arti ya tenía abiertas cambian de camino a mitad y se quedan colgadas (en el log: «Circuit took too long to build», y la .onion no responde) aunque se vuelva atrás. Por eso el panel reinicia el atomic_xmr unos 20 s después de que el cambio se asiente: nunca con swaps sin terminar (lo hace en cuanto terminen; Estado y Red → Nym lo avisan) ni si está detenido a mano. Los cambios que no hace el panel reinician como mucho una vez cada 10 min. Queda anotado en `backups/cambios.log`. La tarjeta de Tor de Estado dice si Tor sale directo o pasa por Nym. Si `nym-vpnd` no tiene su túnel dividido disponible en el equipo (necesita poder crear su cgroup `nym-exclusions` y un kernel 5.13 o posterior), no se marca nada, el atomic_xmr sigue dentro de Nym y la pestaña lo indica.

### Cómo se instala

El panel no es root. Un ayudante root (`scripts/nym-helper.py`) atiende sus peticiones mediante `atomic-market-nym.path` y solo sabe hacer estas cosas: instalar o actualizar el cliente, poner o quitar el bloqueo y las reglas de la red local (cada petición trae el estado completo), programar y ejecutar la vuelta atrás automática y sacar el atomic_xmr de Nym (`atomic-market-nym-asb.path`). Para instalar, descarga de GitHub el `nym-vpn-core-v2026.17.0_linux_x86_64.tar.gz` fijado, comprueba su SHA-256 (`2312c08b…9238`), copia `nym-vpnd` y `nym-vpnc` a `/usr/local/bin`, crea el grupo `nym-vpn` con el usuario del panel (así `nym-vpnc` habla con el daemon sin root) y arranca `nym-vpnd.service`. Los binarios no se incluyen en el repositorio: pesan más de 90 MB y Nym los publica con su propia suma.

- **LXC de Atomic Market**: se prepara solo. El comando de instalación lo hace en un LXC nuevo y, al actualizar desde **Actualizaciones**, el actualizador del panel (que corre como root) lo hace con `scripts/instalar-nym.sh` de la versión instalada. Si al abrir la pestaña aún falta, el panel se lo pide al actualizador y la pestaña muestra el resultado. No se instala ni arranca `nym-vpnd` hasta que pulsas **Instalar cliente**.
- **Instalación con install.sh**: no tiene actualizador con permisos de root, así que lo prepara el instalador: al volver a ejecutar `./install.sh`, responde que sí a NymVPN (o a mano: `sudo scripts/instalar-nym.sh $USER`). La pestaña avisa si falta.
- **Docker**: no está disponible.

Nym necesita el dispositivo `/dev/net/tun`. En un LXC sin privilegios de Proxmox hay que pasárselo. En el host, añade a `/etc/pve/lxc/ID.conf`:

```
lxc.cgroup2.devices.allow: c 10:200 rwm
lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file
```

En Proxmox 8.1 o posterior basta con `dev0: /dev/net/tun`. Después reinicia el LXC. La pestaña avisa si falta.

### Cuenta y dispositivos

La frase de recuperación se escribe en un campo oculto, viaja por HTTPS y se entrega a `nym-vpnd`, que la guarda en su almacén de root (`/var/lib/nym-vpnd`). El panel no la guarda ni la registra. `nym-vpnc` solo la acepta como argumento, así que durante el instante que tarda la orden es visible en la lista de procesos del equipo. **Cerrar sesión** da de baja este servidor y borra la frase. Para eliminar otro dispositivo, `nym-vpnc` no tiene orden propia: el panel vuelve a pedir la frase, firma con ella la misma petición que usan las aplicaciones de Nym (`PATCH …/device/ID` a `nymvpn.com/api`) y la olvida.

Ninguna acción de la pestaña pide contraseña: basta con la sesión del panel.

## Seguridad: lo que conviene saber

- **No expongas el panel a internet.** Está pensado para la red local. Para entrar desde fuera, usa una VPN (WireGuard, Tailscale…).
- Los datos sensibles se quedan en `panel/`, con permisos 600/700: contraseñas, claves HTTPS, claves minadas y copias de identidades. `.gitignore` los excluye. **No subas esa carpeta tal cual si la has usado.**
- Usa una contraseña del panel distinta de la del RPC.
- Las copias de identidades anteriores (`panel/backups/`) contienen seeds del atomic_xmr. Guárdalas como tales.
