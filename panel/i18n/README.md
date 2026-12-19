# Idiomas del panel

El panel web está en español (idioma base) y se puede ver en otros idiomas. El idioma se elige en el
menú superior (desplegable «Español / English») y se guarda en el servidor como preferencia del panel
(`panel/ajustes.json` → `lang`, que va en los backups). Los avisos de SimpleX tienen su propio ajuste,
«Idioma de los avisos» (Avisos SimpleX → Configuración; por defecto, igual que el panel): ver «Avisos» más abajo.

## Dónde está cada cosa

| Archivo | Qué es |
|---|---|
| `panel/i18n/<código>.json` | Los textos de un idioma (`es.json`, `en.json`…). Claves anidadas por página. |
| `panel/i18n.js` | Ayudante del navegador: `T()`, formatos de números y fechas, `data-i18n`. |
| `panel/i18n.py` | Ayudante del servidor: `i18n.tr()` para los textos que genera el backend. |
| `panel/nav.js` | Selector de idioma del menú (`langSelectHtml`). |

El servidor sirve `/i18n.js` con el ayudante y, al final, el diccionario del idioma elegido ya mezclado con
el español (lo que falte en un idioma sale en español; una clave que no existe nunca se ve tal cual). Lo mete
el primero en el `<head>` de todas las páginas, así que no hay que añadirlo a mano.

## Formato de los archivos

```json
{
  "_meta": { "name": "English", "locale": "en-GB" },
  "nav": { "estado": "Status" },
  "swaps": {
    "n_swaps": { "one": "{n} swap", "other": "{n} swaps" },
    "ayuda_html": "See <a href=\"/precios\">Prices</a>"
  }
}
```

- Espacios de nombres de primer nivel por página: `nav` (menú, campana, paginación), `comun` (lo compartido:
  fechas, «hace 5 min»…), `estado`, `swaps`, `timeline`, `pasos`, `stats`, `charts`…
- `{nombre}`: marcadores. Todas las traducciones de una clave deben tener los mismos.
- Plurales: objeto con `one` / `other` (y `zero` opcional), elegido con `n`.
- Claves que acaban en `_html`: HTML de confianza (no se escapa). El resto es texto plano.
- `_meta.name` es el nombre del idioma en el selector y `_meta.locale` el formato de números y fechas
  (`es-ES`: 1234,56 · 12.345,67; `en-GB`: 1,234.56 y 24 h).

## En el navegador

```js
T("estado.oferta.titulo")                    // texto
T("swaps.n_swaps", { n: 3 })                 // plural y marcadores
I18N.num(x, { maximumFractionDigits: 4 })    // número con el formato del idioma
I18N.fixed(x, 2) · I18N.eur(x)               // decimales fijos · euros
I18N.date(t, opts) · I18N.time(t) · I18N.dateOnly(t)   // fechas (ms o segundos)
I18N.ago(segundos) · I18N.month(0..11)       // «hace 5 min» / «5 min ago» · «dic» / «Dec»
I18N.locale · I18N.lang
```

HTML estático: `data-i18n="clave"` (texto), `data-i18n-html`, `data-i18n-title`, `data-i18n-placeholder`,
`data-i18n-aria-label`. Se rellenan solos al cargar la página (y con `I18N.apply(elemento)` si se añade HTML
estático después).

## En el servidor

```python
import i18n
i18n.tr("swaps.err.rango", n=3)   # en el idioma del panel; lo que falte, en español
```

Solo para textos que van a la web (respuestas de la API). Nunca en lo que acaba en SimpleX: eso va en el «Idioma de
los avisos», no en el del panel (ver «Avisos»).

## Añadir un idioma

1. Copia `en.json` a `<código>.json` (p. ej. `fr.json`), cambia `_meta.name` («Français») y `_meta.locale`
   («fr-FR») y traduce los valores. Lo que no traduzcas sale en español.
2. Añade el archivo a `deploy/install.sh` (`files=` y la copia a `/var/lib/atomic-market/panel/i18n`) y
   regenera `setup_hashes`.
3. Ya está: el selector lo enseña solo (lee los `*.json` de la carpeta).
4. `tests/test_i18n.py` comprueba que tenga las mismas claves y marcadores que `es.json`.

## Migrar una página

1. Cambia `<html lang="es">` por `<html lang="es" data-i18n-ready>`: el servidor le pone el `lang` del idioma
   elegido y la página se oculta hasta tener sus textos (sin parpadeo del español).
2. HTML estático → `data-i18n…`; textos del JS → `T("pagina.clave")`; `toLocaleString("es-ES")` →
   `I18N.locale` / `I18N.num` / `I18N.date`.
3. Añade las claves a `es.json` **y** a `en.json` (mismo nombre y marcadores).
4. Textos del backend que se ven en esa página → `i18n.tr()`.
5. Añade la página a `PAGINAS_TRADUCIDAS` de `tests/test_i18n_paginas.cjs`, que falla si queda texto en
   español sin traducir.

Estado de la migración: todas las páginas del panel están traducidas (las de `PAGES` en `panel/panel.py`, con todas sus
pestañas), además del menú, la campana y la paginación comunes, la página de entrar, el asistente de instalación, los
mensajes de terminal de los instaladores y los avisos de SimpleX. `tests/test_i18n_paginas.cjs` falla si una página de
`PAGES` no está en `PAGINAS_TRADUCIDAS` o no lleva `data-i18n-ready`. Lo que sigue en español a propósito: lo que solo
va a `cambios.log`, los README de los zip exportados, los datos ya guardados (historial de retiradas, etiquetas), los
mensajes de programas externos y las herramientas que corren fuera del panel (`gpu_server.py` en el equipo con GPU).

Página de entrar (`/login`, sin sesión): sale en el idioma de este navegador (cookie `am_lang`, que ponen su selector y
el del menú), si no en el guardado en el panel (`ajustes.json` → `lang`), si no en el del navegador (`Accept-Language`:
`en*` → inglés; si no, español). Carga `/i18n.js?lang=<código>` y sus errores salen en ese idioma. Si se elige el
idioma en esa página, al entrar se guarda también como idioma del panel.

Asistente de instalación (`deploy/firstboot.py` sirve `deploy/setup.html`, que no puede cargar nada más): sus textos y los
errores del servidor son las claves `setup.*` de estos mismos archivos (firstboot.py los lee con `panel/i18n.py`) y van
dentro de la página, todos los idiomas, para que el selector cambie de idioma sin recargar (el token del enlace ya no
está en la dirección). Idioma inicial: el del navegador. Al terminar, el elegido se guarda como idioma del panel
(`ajustes.json` → `lang`), así que el panel y la página de entrar arrancan ya en él. Pruebas: `tests/test_setup_i18n.py` y
`tests/test_setup_page.cjs`.

Instalador del LXC (`deploy/install.sh`, terminal): sus mensajes van dentro del propio script, en español y en inglés
(`msg 'español' 'English'`, sin leer JSON). Idioma: `--lang en|es`, si no `ATOMIC_LANG=en|es`, si no `LC_ALL`,
`LC_MESSAGES` o `LANG` (el primero con valor): `en…` → inglés; si no, español. Lo exporta en `ATOMIC_LANG` para
`deploy/update.py monero-cli|simplex|tor`, que escriben su línea de resultado con las plantillas `updates.det.*` (de
español a ese idioma). Pruebas: `tests/test_install_lang.py`.

Lo mismo en la instalación a mano y sus scripts (`install.sh`, `uninstall.sh`, `scripts/instalar-*.sh`,
`scripts/restaurar-backup.sh`, `scripts/importar-btc-macos.sh`, `panel/tls/generar-certs.sh`): todos llevan el mismo bloque
de idioma entre `# --- idioma ---` y `# --- fin idioma ---` (copiado tal cual: `importar-btc-macos.sh` va suelto en los
backups) y sus mensajes con `_t`/`msg`/`say`/`ok`/`warn`/`die`… `'español' 'English'` (`ask` lleva además el valor por
defecto). `instalar-nym.sh` y `generar-certs.sh` los ejecutan también el panel o `deploy/update.py`, que leen su salida: su
bloque es el «estricto» (solo `--lang` o `ATOMIC_LANG`; sin ellos, español aunque `LANG` sea inglés). `sudo` no pasa
`ATOMIC_LANG`: a esos scripts se les pasa `--lang "$L"`.


Avisos: lo que se envía a SimpleX sale en el «Idioma de los avisos» (Avisos SimpleX → Configuración: Español, English o
igual que el panel, que es el valor por defecto; se guarda en `panel/avisos.json` → `lang`, que va en los backups). Los
textos de fábrica en español son los de `avisos_textos.TEMPLATES`; los ingleses, `avisos.tpl.<clave>` y
`avisos.estado.<slug>` de `en.json`, con las palabras fijas que el panel mete en los valores («oculto», «completado»,
resultados…) en `avisos.val.*` (`avisos_textos.defaults(idioma)`; deben tener los mismos marcadores que los españoles,
lo comprueba `tests/test_avisos_i18n.py`). Los textos propios del usuario (`avisos-textos.json`) no se traducen nunca: salen
tal cual en cualquier idioma; «Restaurar textos por defecto» los borra todos y vuelven los de fábrica del idioma elegido.
Las respuestas del bot (`/estado`, `/saldo`, `/swaps`, `/ayuda`, y sus equivalentes `/status`, `/balance`, `/help`, que
entiende siempre) y su menú de órdenes también van en ese idioma (`avisos.BOT`, en el propio módulo). La pestaña de textos
traduce la interfaz, los nombres, grupos y marcadores (`avisos.tx.*`) según el idioma del panel, y enseña como «de
fábrica» y en la vista previa los del idioma de los avisos. La campana y las notificaciones del escritorio enseñan cada
aviso con la plantilla de fábrica del idioma del panel (aunque a SimpleX saliera en otro): el aviso recuerda la plantilla y
los valores (`avisos_textos.Msg`). Los textos propios salen tal cual.

Updates: `deploy/update.py` escribe los mensajes de `status.json` en español (y al actualizar corre el actualizador ya
instalado, el de la versión anterior): la página los traduce por el texto exacto (`UPDATE_MSGS` en updates.html) o, si
no lo conoce, por el paso (`updates.paso.*`). El detalle del paso «Preparando componentes: …» (lo que escriben al instalar
monero-wallet-cli, simplex-chat y tor) se traduce por su plantilla en español: `EXTRA_DETAILS` en updates.html, la misma
lista y en el mismo orden que `updates.det.*` de es.json (los `{marcadores}` valen cualquier texto; las más concretas
primero). Si cambia un texto de update.py, añádelo allí (`tests/test_updates_page.cjs` y `tests/test_install_lang.py` lo
comprueban).

Red: lo que el servidor guarda en español (motivos de conexión del log del atomic_xmr, navegador y sistema de las visitas a
la web pública, mensajes del ayudante root de Nym en `status.json`/`revert.json`, el aviso de reinicio y el mensaje de
«Nueva ruta») se traduce al responder: `panel.reason_text`, `panel.visit_label`, `nym.helper_text` (`_HELPER_MSGS`),
`nym.restart_public(text=True)` y `nym.route_public` (claves `red.srv.*`). Si cambia un texto de `scripts/nym-helper.py`,
añádelo a `_HELPER_MSGS` (lo que no se reconoce sale tal cual). Pruebas: `tests/test_red_i18n.py`, `tests/test_nym_page.cjs`
y `tests/test_conexiones_selftest.cjs`.
