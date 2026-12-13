# Retiradas desde el panel

El panel puede sacar el BTC y el XMR de las wallets del atomic_xmr a direcciones tuyas, y ayudarte a **comprar XMR** con el BTC del atomic_xmr para reponer liquidez. Está **desactivado por defecto**: mientras no lo actives en **Configuración → Panel**, el panel no puede mover fondos.

## Todas las carteras

Al final de la página **Wallets**, la tabla **Todas las carteras** muestra con su saldo:
- la **wallet interna BTC** del atomic_xmr;
- las **direcciones BTC minadas**;
- la **wallet Monero del atomic_xmr**;
- las **carteras Monero minadas**.

Elige una fila y aparece debajo el formulario para retirar sus fondos.

- **Saldo**: lo que tiene la cartera, incluido lo pendiente. **Disponible**: lo que se puede enviar ya (BTC confirmado, o XMR desbloqueado).
- **Actualizar saldos** vuelve a preguntar los saldos en ese momento.

### De dónde salen los saldos

- **BTC interna**: del propio atomic_xmr.
- **BTC minadas**: del **servidor Electrum del atomic_xmr** (`electrum_rpc_urls`). El panel solo le pregunta por esas direcciones.
- **Monero**: un solo `monero-wallet-rpc` del paquete oficial (lo instala `scripts/instalar-monero-cli.sh`; en el paquete LXC y la imagen Docker ya viene, junto a monero-wallet-cli) sincroniza cada 10 minutos todas las carteras, una tras otra, con el **nodo Monero del atomic_xmr** (`daemon_url`, o el nodo de reserva de la página Nodo).
  - **No descarga la cadena ni ocupa espacio**: cada wallet pide al nodo solo los bloques nuevos. En disco solo hay la caché de cada wallet, unos pocos MB.
  - Trabaja con **copias** en `panel/xmr-sync/` (permisos 700): nunca toca los archivos del atomic_xmr ni los de tu colección.
  - El atomic_xmr sigue funcionando todo el rato.
  - Se puede desactivar en **Configuración → Panel → Carteras**.

## Cómo se retira

1. Elige la cartera en la tabla, el destino (de tu libreta o, si lo permites, otra dirección) y la cantidad, o «Todo».
2. **Revisar** prepara la transacción **sin enviarla**. El panel comprueba:
   - la dirección: suma de verificación, y que sea de la misma red (no deja enviar a testnet desde mainnet ni al revés);
   - el saldo y las reglas;
   - si sales de la wallet del atomic_xmr, que **no haya swaps en curso**.

   Te enseña la **comisión**, la dirección en grupos de 4 caracteres (compara al menos los del principio y del final con tu monedero) y el saldo antes y después.
3. **Enviar**: confirmando la contraseña del panel y en los 5 minutos siguientes. Se envía exactamente la transacción revisada, que no sale del servidor. Si cambias algo, hay que volver a revisar.

Quién construye cada envío:
- **BTC interna**: el propio atomic_xmr (`withdraw_btc`), igual que `asb-controller withdraw-btc`. La comisión la calcula el atomic_xmr.
- **BTC minadas**: el panel construye y firma la transacción con la clave de la dirección (segwit, comprobada con los vectores de prueba de BIP143), verifica la firma y la emite por el servidor Electrum.
  - Eliges la velocidad: rápida, normal o económica, según la estimación del servidor.
  - Si hay cambio, vuelve a la misma dirección.
  - RBF activado: se puede acelerar desde otro monedero.
- **Monero**: la prepara `monero-wallet-rpc` sobre la copia, con la **comisión real**.
  - La cartera original ve el gasto cuando la transacción entra en un bloque (unos 2 minutos).
  - El cambio, si lo hay, tarda 10 bloques (unos 20 minutos) en desbloquearse, como en cualquier wallet Monero.

Cada retirada queda en `panel/backups/retiradas.jsonl` y en `cambios.log`, y se avisa por SimpleX si tienes el bot vinculado.

## Comprar XMR para tu atomic_xmr

Cuando el atomic_xmr acumula BTC y se queda sin XMR para vender, puedes cambiar ese BTC por XMR de otro maker con un atomic swap. El cliente oficial de eigenwallet ya no tiene orden para comprar desde la terminal (la quitaron en la 3.x y dicen que volverá), así que **el swap lo hace la app de eigenwallet** y el panel pone las dos piezas que conectan con tu atomic_xmr. Está en **Mercado → Comprar XMR para tu atomic_xmr**:

1. Elige maker en la lista (y el mismo en la app, en **Swap**).
2. Copia la **dirección XMR de tu atomic_xmr** y ponla en la app como dirección de recepción: el XMR comprado llega directamente al atomic_xmr.
3. Pega la **dirección de depósito BTC** que te da la app y la cantidad (dentro del mínimo y el máximo del maker). El panel la envía desde la wallet del atomic_xmr con el mismo proceso que una retirada: revisar, contraseña, libreta, límite, registro y aviso.
4. Sigue el swap en la app (de 20 a 60 minutos). Si algo falla, la app devuelve el BTC a la dirección de cambio que le indiques.

Si tienes activado **solo libreta**, añade antes la dirección de depósito de la app a la libreta (cambia en cada swap) o desactiva esa regla mientras compras.

## Libreta y reglas

En la tarjeta **Retiradas: libreta y reglas**:

- **Direcciones de confianza** de BTC y de XMR, con un nombre.
- **Solo permitir retiradas a la libreta**: si está marcado, no se puede escribir otra dirección. Es lo más seguro. Añade tus direcciones una vez, comprobándolas bien, y deja la opción activada.
- **Límite en 24 horas**, en BTC y en XMR por separado.

Cada cambio pide confirmar la contraseña del panel y queda registrado. Si añades una dirección o relajas las reglas, también se avisa por SimpleX. Así, si alguien consiguiera la contraseña, te enterarías.

## Activarlo

En **Configuración → Panel → Retiradas desde el panel**, marca **Retiradas de BTC**, **Retiradas de XMR** o las dos. Pide confirmar la contraseña del panel, queda registrado y se avisa por SimpleX. Para desactivarlas, desmárcalas.

Si quieres que nadie pueda activarlas desde la web, ni siquiera con las contraseñas, bloquéalas en el servicio del panel con `PANEL_WITHDRAW=0` (ver [panel.md](panel.md#bloquear-las-retiradas)).

## Antes de usarlo con dinero real

- Pruébalo primero con un **atomic_xmr de pruebas** (Bitcoin testnet + Monero stagenet): `scripts/instalar-asb.sh` puede instalarlo eligiendo la red de pruebas.
- Con mainnet, empieza por una **cantidad pequeña** a una dirección tuya y comprueba que llega.
- Activa **solo libreta** y un **límite** razonable.
- Recuerda que el panel ya exige estar en tu red local, entrar con la contraseña del panel y, para retirar, volver a escribirla. No expongas el panel a internet.
