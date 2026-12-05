# Importar una dirección Bitcoin minada en Bitcoin Core

Guía para meter en Bitcoin Core una dirección `bc1q…` minada en el panel atomic_xmr
(**Identidad → Carteras**), con su clave privada, para poder ver y gastar los fondos.

> ⚠️ La clave WIF da control total sobre los fondos. No la pegues en ningún sitio
> salvo en la consola de Bitcoin Core, y no la compartas con nadie.

## Lo más rápido: Wallets → Exportar

**Wallets → Exportar → Descargar wallet.dat** da un `wallet.dat` de Bitcoin Core con todas las claves BTC del panel (la wallet interna, la del atomic_btc y las direcciones minadas), cifrado con la contraseña que elijas. En Bitcoin Core: **Archivo → Restaurar cartera…** y elige ese archivo. El `README.txt` del zip lo explica.

## Desde un backup del panel

Descarga un backup en **Configuración → Panel → Backups**, descomprímelo y ejecuta el script que lleva dentro:

```bash
cd asb-backup
./importar-btc-macos.sh
```

Importa de una vez **todas** las direcciones BTC minadas en la cartera `vanity` de Bitcoin Core. Cada una va con su nombre y se revisa la cadena desde el día en que se minó. El `README.md` del backup lo explica. El resto de esta guía es para hacerlo a mano, con una sola dirección.

El script también sirve fuera del backup: `scripts/importar-btc-macos.sh ~/wallets` importa toda la colección, y `scripts/importar-btc-macos.sh ruta/key.json` importa una sola dirección.

---

## 0. Qué necesitas

- Bitcoin Core (versión 0.21 o posterior, con carteras de descriptores; las actuales lo son por defecto).
- La **clave WIF** de la dirección: en el panel, **Identidad → Carteras → "Ver claves"** (pide la contraseña).
  Empieza por `K` o `L` y tiene 52 caracteres.
- La **dirección** `bc1q…` minada, para comprobar al final.

---

## 1. Crear una cartera vacía

En Bitcoin Core: **Archivo → Crear cartera**

- **Nombre:** por ejemplo `vanity`.
- ✅ **Cartera en blanco**.
- ✅ **Cifrar cartera** (recomendado; elige una contraseña y guárdala bien).
- ❌ *Desactivar claves privadas*: **no** lo marques (si no, no podrías gastar).

---

## 2. Abrir la consola

**Ventana → Consola**. En el desplegable de arriba, elige la cartera **vanity**.

Si cifraste la cartera, desbloquéala durante 5 minutos:

```
walletpassphrase "TU_CONTRASEÑA" 300
```

---

## 3. Obtener el checksum del descriptor

Sustituye `TU_WIF` por tu clave WIF:

```
getdescriptorinfo "wpkh(TU_WIF)"
```

Respuesta (ejemplo):

```
{
  "descriptor": "wpkh(02abc…)#xxxxxxxx",
  "checksum": "gul0776m",
  ...
}
```

Copia el valor de **`"checksum"`**: 8 caracteres (en el ejemplo, `gul0776m`).

> ⚠️ **No** uses el que va tras el `#` en `"descriptor"`: ese es el de la versión con clave pública.

---

## 4. Importar la clave

Todo en **una sola línea**. Sustituye `TU_WIF` y `CHECKSUM` y **deja el `#`**:

```
importdescriptors '[{"desc":"wpkh(TU_WIF)#CHECKSUM","timestamp":"now","label":"vanity"}]'
```

Debe responder `"success": true`.

- `"timestamp":"now"`: no revisa la cadena antigua; vale porque la dirección es nueva.
  Si ya hubiera recibido fondos, pon en su lugar la fecha del primer pago en segundos
  Unix (por ejemplo `1764374400`) y la cartera los buscará desde ahí.
- Si la consola da un error de formato, prueba con comillas dobles escapadas:

  ```
  importdescriptors "[{\"desc\":\"wpkh(TU_WIF)#CHECKSUM\",\"timestamp\":\"now\",\"label\":\"vanity\"}]"
  ```

Ejemplo completo con una clave de prueba **pública** (no la uses para fondos reales):

```
getdescriptorinfo "wpkh(KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU73sVHnoWn)"
importdescriptors '[{"desc":"wpkh(KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU73sVHnoWn)#gul0776m","timestamp":"now","label":"vanity"}]'
```

---

## 5. Comprobar

```
getaddressinfo "bc1q…TU_DIRECCION"
```

Debe salir:

```
"ismine": true,
"solvable": true,
```

Con eso Bitcoin Core tiene la clave y puede gastar desde esa dirección.

### Que aparezca en "Direcciones de recepción" (opcional, solo estético)

```
setlabel "bc1q…TU_DIRECCION" "vanity"
```

Devuelve `null`, y eso significa que ha funcionado. Compruébalo con:

```
getaddressesbylabel "vanity"
```

Debe salir la dirección con `"purpose": "receive"`. Cierra y vuelve a abrir
**Ventana → Direcciones de recepción**, o reinicia Bitcoin Core, para verla en la lista.

---

## 6. Copia de seguridad

- **Archivo → Copia de seguridad de la cartera** y guarda el archivo en un lugar seguro.
- Esta cartera **no tiene frase semilla**: lo que permite recuperar los fondos es la WIF
  o el archivo de la cartera. Guarda la WIF también en papel o en tu gestor de contraseñas.

---

## 7. Cosas a tener en cuenta

- **"Crear nueva dirección de recepción"** (pestaña Recibir) dará error en esta cartera:
  solo tiene tu dirección minada. Es normal. Para cobrar, da directamente tu `bc1q…`.
- **Gastar:** la cartera no puede generar direcciones de cambio.
  - Para enviar **todo** el saldo: pulsa **"Usar saldo disponible"** (no hay cambio).
  - Para enviar **una parte**: activa **Configuración → Opciones → Cartera →
    "Activar funciones de control de monedas"** y, al enviar, marca
    **"Dirección de cambio personalizada"** con tu misma `bc1q…`.
- Bitcoin Core tiene que estar **sincronizado** para ver los fondos que lleguen.
- Si usas esta dirección como **destino de cobro del atomic_xmr** (panel → Identidad → Carteras →
  "Usar para cobrar"), lo que cobres en los swaps llegará aquí.

---

## Alternativa: solo vigilar (sin poder gastar)

Si solo quieres ver el saldo sin que la clave privada salga del servidor:

1. **Archivo → Crear cartera**, marcando ✅ **Desactivar claves privadas** (y en blanco).
2. `getdescriptorinfo "addr(bc1q…TU_DIRECCION)"` y copia el `"checksum"`.
3. `importdescriptors '[{"desc":"addr(bc1q…TU_DIRECCION)#CHECKSUM","timestamp":"now","label":"vanity"}]'`
