# Retiradas desde el panel

El panel puede sacar el BTC de la wallet interna del ASB a una dirección tuya. Está **desactivado por defecto**: mientras no lo actives, el panel no puede mover fondos.

Retirar XMR llegará en una fase posterior.

## Cómo funciona

1. En **Wallets → Retirar BTC** eliges el destino (de tu libreta o, si lo permites, otra dirección) y la cantidad, o «Todo el saldo».
2. **Revisar**: el panel comprueba la dirección (suma de verificación y red: no deja enviar a una dirección de testnet desde mainnet ni al revés), el saldo, las reglas y que **no haya swaps en curso**. Te enseña un resumen con la dirección en grupos de 4 caracteres (compara al menos los del principio y del final con tu monedero) y el saldo antes y después.
3. **Enviar**: con la contraseña de asb-controller y en los 5 minutos siguientes. El código de la revisión sirve una sola vez y solo para los mismos datos: si cambias algo, hay que volver a revisar.

El envío lo hace el propio ASB (`withdraw_btc` de su RPC), igual que `asb-controller withdraw-btc`. La comisión la calcula el ASB según la red: con «Todo el saldo» se descuenta de lo enviado; con una cantidad, se paga aparte.

Cada retirada queda en `panel/backups/retiradas.jsonl` y en `cambios.log`, y se avisa por SimpleX si tienes el bot vinculado.

## Libreta y reglas

En la tarjeta **Retiradas: libreta y reglas**:

- **Direcciones de confianza**, con un nombre.
- **Solo permitir retiradas a la libreta**: si está marcado, no se puede escribir otra dirección. Es lo más seguro. Añade tus direcciones una vez, comprobándolas bien, y deja la opción activada.
- **Límite en 24 horas**, en BTC.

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

- Pruébalo primero con un **ASB de pruebas** (Bitcoin testnet): `scripts/instalar-asb.sh` puede instalarlo eligiendo la red de pruebas.
- Con mainnet, empieza por una **cantidad pequeña** a una dirección tuya y comprueba que llega.
- Activa **solo libreta** y un **límite** razonable.
- Recuerda que el panel ya exige estar en tu red local, entrar con la contraseña del panel y, para retirar, la contraseña de asb-controller. No expongas el panel a internet.
