# Ajustes del panel

En **Configuración → Panel** están los ajustes del propio panel. Todos los cambios de esta página piden la **contraseña de asb-controller**, quedan en `panel/backups/cambios.log` y se avisa por SimpleX si tienes el bot vinculado. Se guardan en `panel/ajustes.json`, con permisos 600.

## Acceso

- **Pedir contraseña para entrar al panel.** Si lo desactivas, cualquiera que llegue al panel desde tu red local lo ve sin contraseña. El filtro de red (`PANEL_ALLOW`) sigue funcionando.
- **Pedir contraseña de asb-controller para las acciones normales**: editar la configuración, reiniciar el ASB, nodo, avisos, identidad… Si lo desactivas, esas acciones ya no la piden.

Aunque desactives la segunda, la contraseña de asb-controller se pide **siempre** para:
- retirar fondos;
- cambiar la dirección de cobro BTC (también desde la configuración);
- cambiar de wallet;
- ver claves y borrar wallets;
- cambiar esta página.

Así nadie puede mover tus fondos sin ella.

## Carteras

**Sincronizar las carteras Monero en segundo plano** (activado por defecto) mantiene al día el saldo de todas las carteras Monero (la del ASB y las minadas) en **Wallets → Todas las carteras**, con el nodo Monero del ASB, cada 10 minutos. Detalles en [retiradas.md](retiradas.md#todas-las-carteras).

## Retiradas desde el panel

Las retiradas de **BTC** y de **XMR** se activan por separado. El funcionamiento está en [retiradas.md](retiradas.md).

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

Escribe la actual y la nueva dos veces (mínimo 10 caracteres, distinta de la de asb-controller). Al cambiarla se cierran **todas las sesiones abiertas**, también las de otros navegadores.

## Contraseña de asb-controller

**Generar contraseña nueva** hace esto:
1. crea una contraseña aleatoria y fuerte;
2. guarda su verificador en el `rpc-auth` del ASB y la contraseña en `panel/rpc-password`, con copia de los dos anteriores en `panel/backups/`;
3. reinicia el ASB para que la use.

La contraseña nueva se muestra **una sola vez**. Cópiala si usas `asb-controller` en la terminal o la tenías guardada en el navegador.

Si hay swaps en curso, el panel avisa antes de reiniciar. Cuando el ASB vuelve:
- si acepta la nueva, listo;
- si la rechaza y sigue aceptando la anterior, el panel **deshace el cambio solo**.

Solo funciona si el ASB arranca con `--rpc-auth-file`, como lo deja `scripts/instalar-asb.sh`. Si no, la página lo indica y la contraseña se cambia volviendo a ejecutar ese script.
