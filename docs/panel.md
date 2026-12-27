# Ajustes del panel

En **Configuración → Panel** están los ajustes del propio panel. Los cambios de esta página quedan en `panel/backups/cambios.log` y se avisa por SimpleX si tienes el bot vinculado. Se guardan en `panel/ajustes.json`, con permisos 600.

## Logo

En **General → Logo** se elige el logo de Atomic Market: Átomo, Intercambio (el de fábrica), Hexágono, Monero (clásico: el símbolo de Monero de siempre) o sin logo. Sale a la izquierda del título, en la página de entrar y en la pestaña del navegador, y cambia al momento. Va en `ajustes.json` (`logo`), así que entra en los backups. Sin logo, la pestaña lleva el icono de siempre.

Los dibujos están en `panel/logos.py`; si se cambian, `node scripts/logos-png.cjs` rehace los PNG (`panel/icono-*.png`).

## Acceso

- **Pedir contraseña para entrar al panel.** Si lo desactivas, cualquiera que llegue al panel desde tu red local lo ve sin contraseña. El filtro de red (`PANEL_ALLOW`) sigue funcionando.
### Una sola contraseña

Solo hay una contraseña que escribir: **la del panel**. Con la sesión abierta se puede editar la configuración, reiniciar, detener o iniciar el atomic_xmr, activar o desactivar rendezvous, instalar actualizaciones, el nodo, los avisos, los precios, la identidad…

Para lo crítico el panel pide **volver a escribirla** (se comprueba igual que al entrar, con el mismo bloqueo tras 5 intentos fallidos):
- enviar o retirar fondos BTC/XMR (también repartir el saldo XMR, la compra de XMR y su retirada), y cambiar la libreta o las reglas de retirada;
- cambiar la dirección de cobro BTC (también desde la configuración o el editor de `config.toml`) o de wallet;
- ver o exportar claves (**Wallets → Exportar**, revelar claves), borrar wallets;
- descargar, subir o restaurar un backup;
- activar las retiradas o quitar la contraseña de entrada;
- cambiar la contraseña del panel (ahí hace de confirmación la actual).

Así nadie puede mover tus fondos ni ver tus claves con solo una sesión abierta.

La contraseña de `asb-controller` (`panel/rpc-password` y el `rpc-auth` del atomic_xmr) es **interna**: el panel la usa para hablar con el RPC del atomic_xmr y no la pide ni la enseña nunca.

## Carteras

**Sincronizar las carteras Monero en segundo plano** (activado por defecto) mantiene al día el saldo de todas las carteras Monero (la del atomic_xmr y las minadas) en **Wallets → Carteras**, con el nodo Monero del atomic_xmr, cada 10 minutos. Detalles en [retiradas.md](retiradas.md#todas-las-carteras). El `monero-wallet-rpc` de esta sincronización arranca con la prioridad más baja (`nice 19`) y usa como mucho la mitad de los núcleos: sincronizar una cartera desde una altura antigua deja la CPU al máximo mucho rato y eso frenaba el Tor del atomic_xmr hasta que los clientes no llegaban.

## GPU para el minado

Muestra con qué se mina: la GPU local, si este equipo tiene NVIDIA y el minero compilado; la **GPU remota** enlazada (nombre, si está lista, trabajos en curso); o la CPU. Pega aquí el enlace `asbgpu://…` que da el servidor `asb-gpu-worker` de la máquina con la GPU (ver [gpu.md](gpu.md)). Se puede **probar** y **desvincular**: el enlace anterior se guarda en `panel/backups/`.

Si hay un minado en curso con la CPU y la GPU está lista, avisa. Pasa cuando la GPU no respondía al empezar el minado: cancélalo en Identidad y vuelve a lanzarlo. Un minado con la CPU al máximo frena el atomic_xmr, incluido su Tor.

## Retiradas desde el panel

Las retiradas de **BTC** y de **XMR** se activan por separado. El funcionamiento está en [retiradas.md](retiradas.md).

La página **Wallets** tiene cuatro pestañas: **General** (las wallets del atomic_xmr, el destino del cobro BTC y el QR de depósito), **Carteras** (la tabla con todas las carteras; al elegir una aparece el formulario para retirar), **Libreta y reglas** (direcciones de confianza, límites e historial) y **Exportar** (descargar las carteras).

### Exportar las carteras

**Wallets → Exportar** descarga las carteras para abrirlas con los clientes oficiales. Cada descarga pide la sesión del panel y **siempre** volver a escribir la contraseña del panel, queda anotada en `backups/cambios.log` (qué, cuándo y desde qué IP; nunca claves ni contraseñas) y se avisa por SimpleX. El zip se prepara en una carpeta `0700` que se borra al terminar y se envía sin caché.

- **Monero**: un zip por cartera (o todas en uno) con sus archivos tal como los abre monero-wallet-gui / monero-wallet-cli (`.keys` y caché, contraseña vacía) y un `README.txt` con la dirección, la altura de inicio y cómo abrirla. Se copia la versión que sincroniza el panel con su `monero-wallet-rpc` bloqueado (y guardada antes con `store` si está abierta), así la caché nunca sale a medio escribir. De la wallet en uso por el atomic_xmr sin copia del panel solo va el `.keys` (la caché se rehace al abrirla). Una minada sin archivos se crea al descargarla; si falta monero-wallet-cli, va su clave en `claves.txt`.
- **Bitcoin**: un solo `wallet.dat` de Bitcoin Core (cartera de descriptores, 0.21 o posterior; probado con 25.2 y 32.1) con la wallet interna del atomic_xmr y la del atomic_btc (recepción y cambio BIP84, sacadas de su `seed.pem` y comprobadas contra el descriptor público de su base de datos BDK) y las direcciones minadas. La del atomic_xmr es la activa. Cada descriptor lleva su fecha de nacimiento, y Bitcoin Core revisa la cadena desde ahí al abrirla. Por defecto va **cifrado** con la contraseña que se pone al descargar (el mismo cifrado que `encryptwallet`); sin cifrar hay que marcarlo expresamente. Lleva también los descriptores en formato `importdescriptors` (sin claves privadas si va cifrado). La dirección de cobro externa, si no es una minada, no va: el panel no tiene su clave.

No gastes desde otro programa con estas claves mientras el atomic_xmr funciona: son las mismas que usa en los swaps.

### Repartir el saldo XMR

En **Wallets → Carteras**, al elegir una cartera Monero hay dos pestañas: **Retirar** y **Repartir (XMR)**. Repartir divide todo el saldo desbloqueado en varias partes iguales (de 2 a 15) que vuelven a la dirección principal de la misma cartera.

Sirve para que el atomic_xmr pueda atender varios swaps seguidos. Cuando bloquea XMR en un swap, la salida que gasta y su cambio quedan bloqueados 10 bloques (unos 20 min). Si todo el saldo está en una sola salida, durante ese rato no puede ofrecer más swaps; repartido, solo se bloquea esa parte. Cada parte debería cubrir el swap más grande que aceptes.

Va en dos pasos, como una retirada: **Revisar** prepara la transacción sin enviarla (comisión real, salidas antes y después) y **Repartir** la envía, confirmando la contraseña del panel. El destino lo pone la propia cartera, no se puede cambiar. No cuenta para el límite diario ni necesita la libreta, pero sí que las retiradas de XMR estén activadas. Queda en el historial y en `cambios.log`, y se avisa por SimpleX.

Al repartir, **todo el saldo queda bloqueado unos 20 min** y el atomic_xmr no puede hacer swaps durante ese rato. Con swaps en curso no deja repartir la wallet del atomic_xmr.

### Bloquear las retiradas

Si quieres que nadie pueda activarlas desde la web, ni con las contraseñas, añade `PANEL_WITHDRAW=0` al servicio del panel. La página las mostrará bloqueadas.

**Linux:**

```bash
sudo systemctl edit asb-panel
```

Añade estas dos líneas y reinicia el panel:

```
[Service]
Environment=PANEL_WITHDRAW=0
```

**macOS:**

```bash
/usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:PANEL_WITHDRAW string 0" ~/Library/LaunchAgents/org.asb-panel.panel.plist
```

Si ya tenías `PANEL_WITHDRAW=1` de antes, se usa como valor inicial hasta que cambies algo en la página.

## Contraseña del panel

Escribe la actual y la nueva dos veces (mínimo 10 caracteres). Al cambiarla se cierran **todas las sesiones abiertas**, también las de otros navegadores.

## Contraseña interna del RPC

La de `asb-controller` ya no se ve en el panel: se generó al instalar (`panel/rpc-password` y el `rpc-auth` del atomic_xmr) y el panel la usa por dentro. Si necesitas usar `asb-controller` en la terminal, la tienes en `panel/rpc-password`.

Solo funciona si el atomic_xmr arranca con `--rpc-auth-file`, como lo deja `scripts/instalar-asb.sh`. Si no, la página lo indica y la contraseña se cambia volviendo a ejecutar ese script.

## Web pública en la .onion

Quien abra la .onion del atomic_xmr en Tor Browser (`http://<tu-onion>.onion/`) ve una página con el tiempo online acumulado y la disponibilidad de los últimos 30 días, cómo reconocerte en eigenwallet (dirección onion y Peer ID), tu oferta (precio, mínimo y máximo), la versión del atomic_xmr y, si lo activas, los swaps completados. También hay un formulario de contacto: los mensajes te llegan por el bot de SimpleX y se guardan en `backups/mensajes-web.jsonl`. La página funciona sin JavaScript (Tor Browser en modo «Más seguro»), está en español, inglés, alemán, francés, italiano, portugués, ruso, turco, chino, japonés, coreano, persa, árabe y esperanto (persa y árabe, de derecha a izquierda) (sale en el idioma del navegador y se cambia con el menú de banderas de arriba a la derecha), y no carga nada de fuera. El nombre y la presentación que escribes en el panel se muestran tal cual, sin traducir.

Se configura en la tarjeta **Web pública en la .onion**: publicarla o no, un nombre, unas líneas sobre ti y qué datos se enseñan. «Ver cómo queda» abre la vista previa con tu sesión del panel.

Cómo funciona: el `asb` oficial de eigenwallet solo atiende el puerto de libp2p (9939) en su .onion y rechaza el resto. El **asb parcheado con web** reenvía además el puerto 80 a una dirección local, y el panel sirve allí la página. El servidor de la página es aparte del panel: escucha solo en `127.0.0.1:8099` (`PANEL_PUBLIC_PORT`; `0` lo desactiva), no tiene sesiones ni API, y solo pinta la página y recibe mensajes, con un límite de 4 cada 10 minutos y 30 al día. Mientras la web esté desactivada responde «no encontrado».

En la instalación en LXC o Docker (paquete Atomic Market, con Supervisor) no hay que hacer nada: desde v1.0.11 el lanzador del maker (`deploy/atomic_xmr-start`; hasta v1.0.23, `deploy/asb-start`) pone `ASB_ONION_HTTP_FORWARD=127.0.0.1:8099` (o el `PANEL_PUBLIC_PORT` que tenga el contenedor; con `0` no la pone, y si ya viene puesta la respeta). Tras actualizar desde una versión anterior, reinicia el atomic_xmr una vez para que la coja.

La tarjeta comprueba si el atomic_xmr que está en marcha tiene el reenvío (mirando su entorno o, si no puede, su log) y solo enseña la indicación cuando falta.

En una instalación manual con systemd, añade la variable al servicio del atomic_xmr parcheado:

```
sudo mkdir -p /etc/systemd/system/asb.service.d
printf '[Service]\nEnvironment=ASB_ONION_HTTP_FORWARD=127.0.0.1:8099\n' | sudo tee /etc/systemd/system/asb.service.d/web.conf
sudo systemctl daemon-reload && sudo systemctl restart asb
```

El atomic_xmr solo acepta una dirección de loopback (127.0.0.1 o ::1) en esa variable, así que la .onion no puede convertirse en un proxy hacia tu red. Atiende como mucho 32 visitas a la vez, y cada una dura como mucho 2 minutos. Sin la variable, el atomic_xmr parcheado se comporta igual que el oficial.

El tiempo online lo apunta el panel cada minuto, mirando si el servicio del atomic_xmr está en marcha. Lo anterior a la primera vez se estima con los logs del atomic_xmr que haya (minutos con actividad por día), así que el total no empieza de cero.

## Certificado HTTPS

Muestra para qué IPs y nombres vale el certificado del panel, cuándo caduca, la IP actual del equipo y qué puede firmar la autoridad propia (con su huella y el enlace para descargarla). Si el equipo ha cambiado de IP y el certificado no la cubre, avisa en naranja.

Para generar uno nuevo, marca las IPs por las que entras (la del equipo viene marcada) y añade, separados por comas, otras IPs privadas o nombres de tu DNS (`asb.casa`). Queda en el historial de cambios, avisa por SimpleX y **se carga sin reiniciar el panel**: basta con recargar la página desde la dirección nueva. El certificado anterior queda en `tls/server.crt.old`.

La autoridad solo puede firmar para las redes privadas y los nombres que tenía al crearla. Con una IP de la misma red (192.168.x.x → otra 192.168.x.x) se conserva y no hay que instalar nada. Para un nombre nuevo o una red distinta (10.x.x.x) la tarjeta ofrece **Crear una autoridad nueva**: la anterior deja de valer (queda en `tls/ca.crt.old`) y hay que descargar la nueva e instalarla otra vez en cada equipo, comprobando la huella. Si la IP nueva no está en `PANEL_ALLOW`, la tarjeta también lo avisa: el panel no dejaría entrar a los equipos de esa red.

Desde la terminal: `panel/tls/generar-certs.sh [--nueva-autoridad] [IP|NOMBRE]...` y reiniciar el panel.

## Configuración del atomic_xmr (`config.toml`)

La página **Configuración** tiene cuatro pestañas:

- **Configuración**: lo que usa el atomic_xmr, con sus valores por defecto. Las credenciales se ocultan.
- **Editar configuración**: un formulario para cambiar cualquier parámetro, uno a uno.
- **Editar config.toml**: el archivo entero en un editor de código (colores, números de línea, `Ctrl+S` / `⌘S` para guardar), comentarios incluidos. Muestra las credenciales tal cual (basta con la sesión del panel); si al guardar cambias la dirección de cobro, pide confirmar la contraseña del panel.
- **Backup**: descargar `config.toml`, subir uno para reemplazar el actual, y descargar o restaurar las copias que guarda el panel en `panel/backups/` (las 30 más recientes).

Al guardar desde el editor o al subir un archivo, el panel comprueba que sea TOML válido (si no, marca la línea del fallo), que no cambien `data.dir`, `bitcoin.network` ni `monero.network` (el atomic_xmr se quedaría sin sus wallets) y que el atomic_xmr lo acepte (`asb config`). Si otra pestaña cambió el archivo mientras tanto, no se guarda. Antes de escribir se guarda copia del anterior en `panel/backups/config-FECHA.toml`. El cambio queda en `cambios.log` (sin credenciales) y se avisa por SimpleX. Como siempre, se aplica al reiniciar el atomic_xmr.

## Backups

La pestaña **Configuración → Panel → Backups** tiene un submenú con tres secciones, cada una con su dirección (se puede recargar o guardar en marcadores): **Copias** (`/panel#backups`: descargar el backup y el estado de las copias automáticas), **Copia en NAS** (`/panel#nas`) y **Restaurar** (`/panel#restaurar`: desde un archivo o desde una copia del NAS). En inglés: *Backups*, *NAS backup* y *Restore backup*.

**Descargar backup** crea un archivo `.tar.bz2` con todo lo necesario para dejar el atomic_xmr y el panel tal como están, en este equipo o en otro:

- **atomic_xmr**: `config.toml`, `seed.pem` (de ahí salen sus claves), la base de datos de swaps, la wallet BTC, la wallet Monero, las claves del .onion y el verificador de la contraseña interna del RPC (`rpc-auth`).
- **Panel**: contraseñas, ajustes, libreta y reglas de retirada, avisos, nodo de reserva, minados, certificados HTTPS, historial de cambios y las copias de las wallets Monero sincronizadas.
- **Carteras minadas**: la colección completa, con sus claves.
- **SimpleX**: el bot de avisos, para no tener que volver a vincular el móvil.
- Cómo estaban definidos los servicios, solo para consultarlo.
- Un `README.md` con qué hay y cómo usarlo, y `importar-btc-macos.sh`: descomprime el backup, ejecuta `./importar-btc-macos.sh` dentro de `asb-backup/` y tendrás todas las direcciones BTC minadas en Bitcoin-Qt (ver [importar-btc-en-bitcoin-core.md](importar-btc-en-bitcoin-core.md)).

No van los logs (ninguna carpeta `logs/` ni archivo `*.log`, tampoco los de atomic_btc en `compra-xmr/`) ni la caché de Tor (se rehacen solos), ni los programas ni el código del panel. Al restaurar un backup de v1.0.55 o anterior que traiga logs, se comprueban pero no se escriben. Las bases de datos se copian de forma coherente aunque el atomic_xmr esté funcionando. Cada archivo lleva su suma sha256 en `manifest.json`.

Pide confirmar la contraseña del panel, queda en `cambios.log` y se avisa por SimpleX.

> ⚠️ **El archivo no está cifrado.** Quien lo tenga puede vaciar las wallets. Guárdalo en un sitio seguro, como un USB cifrado, y no lo subas a la nube ni lo envíes por correo.

### Restaurar desde la web

En **Configuración → Panel → Backups → Restaurar** se elige la copia (paso 1 de 3): **desde un archivo** (el `.tar.bz2` descargado en **Copias** o una copia cifrada `.tar.bz2.enc` del NAS, que pide la contraseña de las copias) o **desde el NAS** (se elige de la lista, con su fecha y tamaño, se escribe la contraseña de las copias y se ve el progreso de la bajada y de la comprobación). Arriba se avisa de lo que se sobrescribe y de que lo de ahora se mueve a `~/restaurar-anterior-FECHA/`. Luego:

1. **Subir y revisar** (confirmando la contraseña del panel): el panel comprueba la suma de cada archivo y te enseña qué contiene comparado con lo que hay ahora (equipo, fecha, red, Peer ID, wallet Monero, carteras minadas). Avisa si es de otro equipo o de otra identidad, si es de otra red o si hay swaps en curso. **Todavía no cambia nada.**
2. Escribe «restaurar» y pulsa **Restaurar** (otra vez con la contraseña).
   - Se paran el atomic_xmr y el bot de SimpleX.
   - Lo que hay ahora se mueve a `~/restaurar-anterior-FECHA/`: no se borra nada.
   - Se pone el backup en su sitio.
   - El panel arranca el atomic_xmr y el bot cuando termina de colocar los archivos y se reinicia. Si falla la sustitución, revierte los cambios antes de arrancarlos. Si también falla la reversión, los mantiene parados e indica dónde están las copias.
3. Vuelve a entrar con la **contraseña del panel del backup**. Si el backup venía de otro equipo, el navegador puede avisar del certificado HTTPS (es el del otro equipo).

Con swaps en curso no se restaura (cambia la base de datos de swaps), salvo que marques que quieres hacerlo igualmente.

La subida desde el panel admite hasta 2 GiB comprimidos. El restaurador admite hasta 16 GiB de contenido y 50.000 entradas, con un manifiesto de hasta 16 MiB. Antes de extraer comprueba el espacio disponible, la lista de archivos y sus tamaños. Después verifica la suma de cada archivo del manifiesto.

### Restaurar desde la terminal

En un equipo con el panel y el atomic_xmr instalados (`install.sh`):

```bash
scripts/restaurar-backup.sh atomicmarket-backup-….tar.bz2
```

El script:
1. comprueba el archivo y enseña de qué equipo y fecha es;
2. pide que escribas «restaurar» para seguir;
3. para el panel, el atomic_xmr y el bot de SimpleX;
4. mueve lo que hubiera a `~/restaurar-anterior-FECHA/` (no borra nada) y pone el backup en su sitio;
5. vuelve a arrancar los servicios.

Si el backup viene de otra carpeta o de otro usuario, ajusta solo la carpeta de datos de `config.toml`. Un archivo con daños o incoherencias con su manifiesto se rechaza antes de sustituir los datos.

Si restauras en otro equipo, **para el atomic_xmr del equipo original**: dos atomic_xmr a la vez con las mismas claves se pisan (mismo Peer ID y mismo .onion).

### Copia en NAS

En **Configuración → Panel → Backups → Copia en NAS** el panel sube el mismo backup (sin logs) a una carpeta compartida de un NAS (OpenMediaVault, Synology, Windows…), a mano con **Copia ahora** o automáticamente (**cada N horas** o **una vez al día a una hora**). No se monta nada en el equipo: el panel se conecta, sube el archivo y se desconecta, así que funciona igual en un LXC sin privilegios, en Docker y en una instalación a mano.

- **Protocolos**: **SMB/CIFS** (lo normal en una carpeta compartida de OpenMediaVault) con `smbclient`, el cliente oficial de Samba; o **SFTP** (el servicio SSH del NAS) con `python3-paramiko`. Los dos son paquetes de Debian: en el LXC los instala el actualizador (al instalar, al actualizar y, si faltan, el propio panel se lo pide); en Docker van en la imagen; con `install.sh` en Linux se instalan con apt (en macOS: `brew install samba`). La contraseña del NAS le llega a `smbclient` por una tubería: no aparece en la lista de procesos ni en su entorno. Con SFTP se guarda la **huella del servidor** en la primera conexión; si cambia, no se envía nada hasta que pulses «Olvidar la huella del servidor».
- **Cifrado obligatorio**: las copias del NAS van cifradas con la **contraseña de las copias** (mínimo 12 caracteres): AES-256-GCM en bloques de 1 MiB con la clave sacada por scrypt (N=2^17, r=8, p=1). Quien tenga acceso al NAS no puede leerlas ni cambiarlas (ni cortarlas) sin que se note. El `.tar.bz2` sin cifrar no llega a escribirse: se cifra mientras se crea. **Guarda esa contraseña aparte**: sin ella no se puede restaurar ninguna copia del NAS. Si la cambias, las copias que ya están en el NAS siguen necesitando la anterior. El backup que se descarga sigue sin cifrar, como siempre.
- **Nombre y retención**: `atomicmarket-backup-<equipo>-AAAAMMDD-HHMMSS.tar.bz2.enc` (se sube como `.….part` y se renombra al terminar). Tras cada copia correcta se borran las más antiguas de **este** equipo hasta dejar las últimas N (14 de serie). Nada más se toca: ni otros archivos, ni copias de otros equipos, ni backups sin cifrar dejados a mano.
- **Probar conexión** se conecta, crea el directorio si no existe, escribe y borra un archivo de prueba y dice qué falla: el NAS no responde, rechaza el puerto (servicio apagado), no existe el nombre, usuario o contraseña, recurso compartido que no existe, sin permiso de escritura o NAS lleno.
- **Contraseñas**: la del NAS y la de las copias se guardan en `panel/nas-secret.json` (600) y no vuelven nunca al navegador (solo «guardada»); los ajustes, en `panel/nas.json` (600). Los dos entran en los backups, para que tras restaurar la copia en el NAS siga funcionando: el backup descargado ya lleva cosas más delicadas (seeds y claves) y el del NAS va cifrado con la propia contraseña. El estado (última copia, lista del NAS, programación) va en `panel/nas-state.json`, que no entra. Cambiar los ajustes, quitarlos, **Copia ahora** y restaurar piden la contraseña del panel; la copia automática no.
- **Estado y avisos**: arriba, una tarjeta de estado con el destino, la última copia (correcta o el error, hace cuánto), tamaño, duración, la próxima copia, el espacio libre del NAS y el botón **Copia ahora** con su progreso; debajo, la lista de copias del NAS (archivo, tamaño, fecha y **Restaurar…**) y las tarjetas **Conexión** (con **Probar conexión**), **Cifrado** y **Programación**, que se guardan juntas con **Guardar ajustes** (se marca si hay cambios sin guardar y se pueden descartar). Si falla una copia automática se avisa en la campana del panel y por SimpleX (tipo «Copia automática en el NAS fallida» en **Qué avisar**; como mucho un aviso al día mientras siga fallando) y se reintenta a la hora (hasta 3 veces). Las correctas solo se ven en la sección. Cada copia queda en `cambios.log`.
- **Restaurar desde el NAS**: «Restaurar…» en la lista lleva a **Restaurar** con esa copia elegida; con la contraseña de las copias la baja, la descifra y la comprueba, y sigue el flujo de **Restaurar desde la web** (resumen y confirmación con la contraseña del panel). También se puede subir un `.tar.bz2.enc` en «Restaurar backup» (pide la contraseña de las copias) o usar `scripts/restaurar-backup.sh copia.tar.bz2.enc`, que la pide en la terminal. Para descifrar a mano: `python3 panel/backup.py descifrar copia.tar.bz2.enc copia.tar.bz2`.

En **OpenMediaVault** (SMB): **Almacenamiento → Carpetas compartidas** → crea una (p. ej. `backups`); **Usuarios** → crea uno solo para esto; en la carpeta, **Permisos** → ese usuario con lectura y escritura; **Servicios → SMB/CIFS** → activado y, en **Recursos compartidos**, añade la carpeta. En el panel: IP del NAS, ese usuario y su contraseña, recurso `backups` y, si quieres, un directorio dentro (se crea solo). Para SFTP: **Servicios → SSH** activado, el usuario en el grupo `_ssh` y el directorio absoluto (`/srv/dev-disk-by-uuid-…/backups/…`).


En Linux, vuelve a ejecutar `install.sh` al actualizar una instalación anterior. Si ya hay un panel instalado, el instalador enseña su configuración y pregunta **«¿Usar la configuración existente?»**: con Intro se conserva todo (puertos, redes, carpeta y servicio del atomic_xmr, contraseñas y certificado) y solo se actualiza el servicio del panel. El instalador concede al usuario del panel permiso para ejecutar únicamente las órdenes de parada y arranque de las unidades del atomic_xmr y de SimpleX. En macOS, la restauración usa los LaunchAgents del usuario.

## Tarjeta «Servicio Tor»

Cuenta las conexiones de clientes que entraron por el .onion en la última hora y las que se quedaron a medias (rendezvous fallidos y «Incoming connection failed»). También muestra el **ping con los clientes** (mediana de los últimos 10 minutos, sacada de `tracing-libp2p*.log`). Lo normal es menos de 1 s. A partir de 3 s la tarjeta pasa a «Accesible · lento», porque la app de los clientes corta la conexión a los 10 s. Si además la carga de la CPU supera el número de núcleos, lo dice: casi siempre es un minado o una sincronización de cartera Monero.

## Tarjeta «Rendezvous»

Cada nodo rendezvous (sus direcciones web y .onion, con el mismo peer ID) tiene un botón **Desactivar** o **Activar**. Basta con la sesión del panel, como los demás cambios de configuración.

- **Desactivar** no reinicia el atomic_xmr ni quita el nodo de `config.toml`. El panel escribe `rendezvous-desactivados.json` junto a `config.toml` y el atomic_xmr lo lee cada 10 s: deja de registrarse en ese nodo, se da de baja y cierra la conexión. Cuando el atomic_xmr confirma el cambio, la fila dice «aplicado». Si el atomic_xmr instalado es anterior, dice «necesita la versión nueva del atomic_xmr» y el cambio se aplica al actualizarlo.
- **Activar** lo vuelve a llamar y a registrar al momento.
- Los desactivados se comprueban desde el panel al desactivarlos y luego cada hora (o con **Comprobar ahora**), sin que el atomic_xmr se registre: las direcciones `/wss` con conexión TLS y saludo WebSocket, las `.onion` por el Tor del panel. No es una prueba completa del protocolo libp2p, pero basta para saber si el nodo contesta. Si un nodo que no respondía vuelve a responder, sale un aviso arriba en Estado y otro por SimpleX (tipo de aviso «Rendezvous desactivado que vuelve a responder»): se reactiva a mano.

- **Conectando o reintentando.** Sin conexión, la fila dice «conectando por Tor…» o «reintentando por Tor… (intento N)», con el último error debajo (v1.0.93, con su atomic_xmr). Un punto .onion puede tardar uno o varios minutos en contestar: el atomic_xmr le da hasta 90 s por intento, prueba otro circuito cada 20 s y aprovecha las respuestas tardías de los intentos anteriores. Las direcciones que no son .onion siguen con 10 s. Una vez conectado, el punto tiene 45 s para abrir el canal y 120 s para contestar al registro (v1.0.95; 30 s en la v1.0.94 y 10 s antes). Si un nodo tiene dirección web y .onion, cada una se marca y se reintenta por separado: una .onion lenta ya no retrasa los reintentos de la otra (v1.0.95).
- **Ignorado: sólo onion.** Con **Sólo rendezvous .onion** marcado (**Configuración → atomic_xmr**, junto a `network.rendezvous_point`; v1.0.93, con su atomic_xmr) el atomic_xmr se registra solo en direcciones `/onion3`. Los nodos sin .onion salen en gris, no cuentan como fallo, no se comprueban y no dan avisos; un nodo con las dos direcciones se usa solo por la .onion. Marcarla da de baja y cierra las conexiones que no son .onion; desmarcarla las trae de vuelta. Tarda unos 10 s, sin reiniciar y sin tocar `config.toml`. Viene sin marcar, pide la contraseña del panel y no se puede marcar (ni guardar la lista) si no queda ningún .onion. El ajuste se guarda en `ajustes.json`, que va en los backups, y el panel lo copia a `rendezvous-solo-onion.json`, junto a `config.toml`, que es lo que lee el atomic_xmr. Es aparte de **Desactivar** y de la pausa automática.
- **En pausa: sin XMR para ofrecer.** Mientras el atomic_xmr no puede ofrecer nada (la cotización que daría tiene máximo 0: sin XMR libre y desbloqueado, o menos del mínimo de un swap), se da de baja de todos los puntos de encuentro y deja de renovar el registro; cuando vuelve a tener XMR se registra otra vez él solo, sin reiniciar. Lo mira cada minuto y solo cambia tras dos comprobaciones seguidas iguales, para no ir y venir justo después de un swap. Es aparte de **Desactivar**: no toca `rendezvous-desactivados.json` ni `config.toml`, y un nodo desactivado a mano sigue desactivado al salir de la pausa. El estado queda en `rendezvous-pausa.json`, junto a `config.toml`. Los nodos en pausa no se comprueban cada hora ni dan avisos: no están caídos.
- **Prueba de reserva (v1.0.96, con su atomic_xmr).** El atomic_xmr no ofrece ninguna cantidad sin la prueba de que tiene los XMR, porque los compradores con eigenwallet 5.3.1 o posterior ocultan esas ofertas. Si la cartera Monero falla o tarda más de 10 s, sirve la última cotización con prueba, hasta 120 s después de calcularla y sin pasar del saldo que conoce, y vuelve a intentarlo a los 10 s. Si no queda ninguna vigente, contesta con máximo 0. Desde la v1.0.97 calcula una cotización, con su prueba, cada 30 s (antes 60).
- **Saldo desconocido no es saldo 0 (v1.0.97, con su atomic_xmr).** Si la cotización falla (no contestan la cartera Monero, Electrum o el precio), el atomic_xmr no sabe cuánto puede ofrecer: no entra en la pausa de arriba salvo que dure 10 comprobaciones seguidas, unos 10 min. Si ya estaba en pausa, sigue en ella hasta saberlo. En `rendezvous-pausa.json`, `max_quantity_sat` es entonces `null`. En el panel, un saldo que no se sabe sale como «saldo desconocido».

## Altura de inicio de las carteras Monero minadas

Hasta esta versión, las carteras Monero minadas se guardaban con la altura buena en `keys.json`, pero sus archivos de wallet quedaban con **altura 0**. monero-wallet-cli sin conexión pregunta «Still apply restore height?» cuando la altura es reciente, y al no recibir respuesta la ponía a 0. Esas carteras revisan la cadena entera desde 2014: horas de CPU que frenan el Tor del atomic_xmr. En **Identidad** salen con la etiqueta «revisar altura» y el botón **Corregir altura**, que rehace sus archivos con la altura guardada y corta la sincronización que estaba en curso. Las carteras nuevas ya se crean bien.

## Red → Logs de conexión

La página **Red** (en el menú, a la izquierda de Configuración) tiene dos pestañas: **Conexiones** y **Logs de conexión**. **Logs de conexión** estaba antes en Configuración → Logs, que ahora solo tiene el log del atomic_xmr. Cuenta los eventos de conexión que el atomic_xmr deja en `tracing-libp2p*.log` y `tracing-tor*.log`, de la última hora, las 3 o las 6 últimas (el atomic_xmr guarda unas 6 h):

- **Entrantes completadas y cortadas** y **rendezvous fallidos**: clientes que llegan a tu .onion, si terminan bien o se caen, y en qué fase (negociando el protocolo, en el saludo cifrado, abriendo el circuito).
- **Salientes a .onion fallidas**: el propio atomic_xmr no consigue llegar a otro .onion. Es el mismo error que da la app de eigenwallet (`DescriptorDownload`, `RendezvousCompletionTimeout`).
- **Salientes directas fallidas**: puntos de encuentro por internet que no responden (DNS, TLS…).
- **Circuitos lentos** y **descripciones no descargadas** del registro de arti, **pings sin respuesta** y **cambios de estado del .onion**.

Arriba sale un resumen con el porcentaje de entradas completadas y el ping. Debajo, una tabla por franjas de 10 o 30 minutos y los últimos eventos con su motivo. Al pulsar una tarjeta, la lista muestra solo los eventos de ese tipo.

## Red → Información

Pestaña **Información** de la página **Red** (`/red#info`): la conexión del servidor vista desde dentro y desde fuera, como haría ipleak.net en un navegador.

- **Red local** (se lee al abrir la pestaña, sin salir a internet): nombre del equipo, interfaces con sus IPv4/IPv6 y MAC (`ip -j addr`), máscara, puerta de enlace (`ip -j route`), servidores DNS (`/etc/resolv.conf`; si apunta a systemd-resolved en 127.0.0.53, los reales con `resolvectl dns` o `/run/systemd/resolve/resolv.conf`) y DHCP: servidor y fin de la concesión según systemd-networkd, NetworkManager o dhclient; si no se puede leer ninguno, se deduce de la dirección dinámica del kernel.
- **Internet** y **DNS que se ven desde fuera** (solo al pulsar «Comprobar IP y DNS»): IP pública v4/v6 con proveedor y país (ipleak.net; si no responde, `1.1.1.1/cdn-cgi/trace`) y los resolvedores que de verdad llegan a internet: se resuelven 3 nombres al azar `<40 hex>.ipleak.net` y ipleak.net dice desde qué IPs le llegaron las consultas. Se avisa si no coinciden con los DNS configurados. El resultado se guarda 5 minutos.
- **Test de conexión** (solo al pulsar «Iniciar test», uno a la vez): latencia TCP al puerto 443 de 1.1.1.1, 8.8.8.8 y speed.cloudflare.com (el ping ICMP necesita privilegios) y velocidad de bajada y subida contra speed.cloudflare.com, unos 10 s cada una.

Estas comprobaciones salen **directamente por internet, nunca por Tor** (se ignora cualquier proxy del entorno) y enseñan la IP del servidor a ipleak.net, Cloudflare y Google. Nada se hace solo.
