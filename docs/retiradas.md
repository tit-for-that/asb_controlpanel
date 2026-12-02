# Retiradas desde el panel

El panel puede sacar el BTC y el XMR de las wallets del ASB a direcciones tuyas, y ayudarte a **comprar XMR** con el BTC del ASB para reponer liquidez. Está **desactivado por defecto**: mientras no lo actives, el panel no puede mover fondos.

## Cómo funciona

1. En **Wallets → Retirar BTC** eliges el destino (de tu libreta o, si lo permites, otra dirección) y la cantidad, o «Todo el saldo».
2. **Revisar**: el panel comprueba la dirección (suma de verificación y red: no deja enviar a una dirección de testnet desde mainnet ni al revés), el saldo, las reglas y que **no haya swaps en curso**. Te enseña un resumen con la dirección en grupos de 4 caracteres (compara al menos los del principio y del final con tu monedero) y el saldo antes y después.
3. **Enviar**: con la contraseña de asb-controller y en los 5 minutos siguientes. El código de la revisión sirve una sola vez y solo para los mismos datos: si cambias algo, hay que volver a revisar.

El envío lo hace el propio ASB (`withdraw_btc` de su RPC), igual que `asb-controller withdraw-btc`. La comisión la calcula el ASB según la red: con «Todo el saldo» se descuenta de lo enviado; con una cantidad, se paga aparte.

Cada retirada queda en `panel/backups/retiradas.jsonl` y en `cambios.log`, y se avisa por SimpleX si tienes el bot vinculado.

## Retirar XMR

El ASB no tiene orden para enviar XMR y su wallet está abierta mientras funciona. Por eso el panel usa **su propia copia de la wallet del ASB** (mismas claves) en `panel/xmr-retiro/` (permisos 700) y la abre con `monero-wallet-rpc`, del paquete oficial de Monero (lo instala `scripts/instalar-monero-cli.sh`). **El ASB sigue funcionando todo el rato.**

1. En **Wallets → Retirar XMR**, pulsa **Abrir wallet para retirar**. El panel copia la wallet (la primera vez, o si ha cambiado), arranca `monero-wallet-rpc` solo en `127.0.0.1` con una contraseña aleatoria y la sincroniza con tu nodo. La primera vez puede tardar varios minutos; después, segundos.
2. Elige destino y cantidad, o «Todo lo desbloqueado», y pulsa **Revisar**: la transacción se prepara **sin enviarla** y ves la **comisión real**.
3. **Enviar**, con la contraseña y en los 5 minutos siguientes. Se envía exactamente la transacción revisada (no viaja a la página: se queda en el servidor).

La wallet se cierra al enviar, al pulsar «Cerrar wallet» o tras 15 minutos sin uso. Las contraseñas de `monero-wallet-rpc` van en un archivo de configuración con permisos 600 que se borra en cuanto arranca: nunca aparecen en la lista de procesos.

Necesita un **nodo Monero tuyo** (`daemon_url`, o el nodo de reserva de la página Nodo): con el pool público no se puede sincronizar la copia.

Ten en cuenta:
- La wallet del ASB ve el gasto cuando la transacción entra en un bloque (unos 2 minutos). Por eso no se permite retirar con swaps en curso.
- El cambio, si lo hay, tarda 10 bloques (unos 20 minutos) en desbloquearse, como en cualquier wallet Monero.

## Comprar XMR para tu ASB

Cuando el ASB acumula BTC y se queda sin XMR para vender, puedes cambiar ese BTC por XMR de otro maker con un atomic swap. El cliente oficial de eigenwallet ya no tiene orden para comprar desde la terminal (la quitaron en la 3.x y dicen que volverá), así que **el swap lo hace la app de eigenwallet** y el panel pone las dos piezas que conectan con tu ASB. Está en **Estado → Mercado → Comprar XMR para tu ASB**:

1. Elige maker en la lista (y el mismo en la app, en **Swap**).
2. Copia la **dirección XMR de tu ASB** y ponla en la app como dirección de recepción: el XMR comprado llega directamente al ASB.
3. Pega la **dirección de depósito BTC** que te da la app y la cantidad (dentro del mínimo y el máximo del maker). El panel la envía desde la wallet del ASB con el mismo proceso que una retirada: revisar, contraseña, libreta, límite, registro y aviso.
4. Sigue el swap en la app (de 20 a 60 minutos). Si algo falla, la app devuelve el BTC a la dirección de cambio que le indiques.

Si tienes activado **solo libreta**, añade antes la dirección de depósito de la app a la libreta (cambia en cada swap) o desactiva esa regla mientras compras.

## Libreta y reglas

En la tarjeta **Retiradas: libreta y reglas**:

- **Direcciones de confianza** de BTC y de XMR, con un nombre.
- **Solo permitir retiradas a la libreta**: si está marcado, no se puede escribir otra dirección. Es lo más seguro. Añade tus direcciones una vez, comprobándolas bien, y deja la opción activada.
- **Límite en 24 horas**, en BTC y en XMR por separado.

Cada cambio pide la contraseña de asb-controller y queda registrado. Si añades una dirección o relajas las reglas, también se avisa por SimpleX. Así, si alguien consiguiera la contraseña, te enterarías.

## Activarlo

**Linux (systemd):**

```bash
sudo systemctl edit asb-panel
```

En el editor, añade estas dos líneas, guarda y cierra:

```
[Service]
Environment=PANEL_WITHDRAW=1
```

Después reinicia el panel:

```bash
sudo systemctl restart asb-panel
```

**macOS (LaunchAgent):**

```bash
/usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:PANEL_WITHDRAW string 1" ~/Library/LaunchAgents/org.asb-panel.panel.plist
```

Después recarga el panel:

```bash
launchctl bootout gui/$(id -u)/org.asb-panel.panel; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.asb-panel.panel.plist
```

Para desactivarlo, quita esa línea (en macOS: `PlistBuddy -c "Delete :EnvironmentVariables:PANEL_WITHDRAW"`) y reinicia el panel.

## Antes de usarlo con dinero real

- Pruébalo primero con un **ASB de pruebas** (Bitcoin testnet + Monero stagenet): `scripts/instalar-asb.sh` puede instalarlo eligiendo la red de pruebas.
- Con mainnet, empieza por una **cantidad pequeña** a una dirección tuya y comprueba que llega.
- Activa **solo libreta** y un **límite** razonable.
- Recuerda que el panel ya exige estar en tu red local, entrar con la contraseña del panel y, para retirar, la contraseña de asb-controller. No expongas el panel a internet.
