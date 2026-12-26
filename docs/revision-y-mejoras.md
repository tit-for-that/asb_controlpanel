# Revisión y mejoras de Atomic Market

## Revisión inicial

La revisión estática abarcó el servidor Python, la portada, las carteras, los backups y los scripts de instalación. El panel reúne en un mismo sitio los swaps, el nodo, las carteras, los avisos y los logs. La revisión de una retirada antes del envío y la comprobación de un backup antes de restaurarlo ya formaban parte del flujo.

Se priorizaron tres problemas. Una confirmación XMR podía enviar una transacción diferente de la revisada, el control de retiradas podía usar reglas o importes desactualizados y el ASB podía volver a arrancar mientras la restauración aún sustituía archivos. También se detectó que un RPC lento podía retrasar la portada y que la coordinación de retiradas y restauración estaba concentrada en `panel.py`.

## Retiradas de BTC y XMR

- **Confirmación XMR.** Cada preparación recibe un identificador de revisión. Al enviar, el panel comprueba que la transacción preparada corresponde a esa revisión y a esa cartera. Si otra pestaña prepara una retirada posterior, la confirmación anterior caduca y el usuario debe revisar de nuevo.
- **Reglas vigentes al enviar.** El panel vuelve a comprobar la libreta de direcciones y el límite de 24 horas justo antes de emitir. Las operaciones de retirada se procesan de una en una para que dos confirmaciones simultáneas tengan en cuenta el saldo del límite tras el primer envío.
- **Historial de 24 horas.** El cálculo consulta todas las retiradas exitosas del periodo. La ventana de entradas que se muestra en pantalla ya no determina el importe acumulado.
- **Separación del código.** [withdrawals.py](../panel/withdrawals.py) concentra las revisiones, los envíos y las reglas. [retiradas.py](../panel/retiradas.py) mantiene las reglas y el historial, y [xmr_retiro.py](../panel/xmr_retiro.py) verifica la revisión al pasar la transacción a Monero.

## Restauración de backups

- El panel detiene el ASB y SimpleX mediante systemd o launchd antes de sustituir archivos. Si alguno de los servicios no se puede detener, la restauración se interrumpe antes de tocar los datos.
- Se pausa la sincronización de Monero y se invalidan las retiradas pendientes antes de sustituir las carteras.
- La restauración conserva los archivos anteriores y registra los movimientos para poder revertirlos. Si falla la sustitución, se recupera el estado anterior antes de arrancar los servicios. Si falla también la reversión, los servicios quedan parados y el mensaje indica dónde buscar las copias.
- La recuperación se probó también cuando los archivos anteriores se guardan en otro sistema de archivos. El [script de terminal](../scripts/restaurar-backup.sh) distingue un fallo de restauración de un fallo de reversión.
- [restoration.py](../panel/restoration.py) coordina la parada, la restauración y el arranque. [backup.py](../panel/backup.py) aplica y revierte los cambios en disco. [service.py](../panel/service.py) ejecuta las operaciones del gestor de servicios.

En instalaciones Linux existentes, vuelve a ejecutar [install.sh](../install.sh) para conceder al usuario del panel permiso para parar y arrancar únicamente las unidades configuradas del ASB y SimpleX. [uninstall.sh](../uninstall.sh) retira esa regla al desinstalar. En macOS se utilizan los LaunchAgents del usuario. La guía de uso está en [Ajustes del panel](panel.md).

## Rendimiento e interfaz

- [status_cache.py](../panel/status_cache.py) permite que `/api/status` responda mientras una única tarea actualiza los datos en segundo plano. Si la consulta falla, conserva la última lectura disponible y devuelve el error de actualización.
- La [portada](../panel/index.html) muestra la hora de la lectura del servidor. Señala cuándo está actualizando y cuándo sigue mostrando datos anteriores por un fallo. Durante la primera consulta muestra un estado de carga.
- La portada programa la siguiente consulta después de terminar la anterior. La carga del estado principal es independiente de la tarjeta del nodo Monero y del gráfico de precios. Un cambio de periodo del gráfico descarta las respuestas correspondientes a otro periodo.

## Verificación

| Pruebas | Qué cubren |
| --- | --- |
| [Operaciones](../tests/test_operations.py) | Revisiones XMR distintas para la misma cartera, cambios de reglas entre revisión y envío, confirmaciones concurrentes, historial de más de 200 entradas, contrato RPC de BTC, arranque después de restaurar, fallo al detener un servicio y fallos de sustitución y reversión. |
| [Caché de estado](../tests/test_status_cache.py) | Una sola actualización simultánea, disponibilidad de la lectura anterior durante una consulta lenta, error RPC, arranque sin datos y recuperación. |
| [Portada](../tests/test_dashboard.cjs) | Orden de las consultas, conservación de la lectura visible durante un fallo y recuperación al volver a recibir datos. |

Pasaron **14 pruebas de Python y una de JavaScript** (después, 20 de Python con las de los ajustes de abajo). También se comprobó que `GET /api/status` responde mientras la primera lectura sigue pendiente y entrega la instantánea al terminar. Las comprobaciones de sintaxis de Python, Bash y la regla de sudoers también pasaron.

Para ejecutar las pruebas desde la raíz del repositorio:

```sh
python3 -m unittest discover -s tests -v
node --test tests/test_dashboard.cjs
```

Las pruebas usaron RPC y servicios simulados, además de archivos temporales para verificar la restauración. Queda por comprobar la portada en un navegador real, medir el rendimiento con un ASB activo y validar la parada y el arranque con systemd y launchd reales.

## Ajustes tras la revisión

- **Falta la regla de sudo.** En una instalación que aún no ha vuelto a ejecutar `install.sh`, parar o arrancar un servicio ya no da el error genérico de sudo. Ahora dice que hay que volver a ejecutar `install.sh` y para qué sirve la regla.
- **ASB sin servicio.** Si el gestor de servicios no conoce el servicio del ASB, la restauración se niega antes de tocar nada, porque no podría pararlo de forma segura. Si el que falta es el bot de SimpleX, se sigue sin él.
- **Sin esperas indefinidas.** Restaurar o revisar una retirada XMR mientras se sincroniza otra cartera Monero, o mientras hay otra retirada en curso, espera como mucho 20 segundos. Después avisa de que hay que volver a intentarlo, en vez de dejar la página colgada.
- Seis pruebas nuevas cubren estos casos ([test_operations.py](../tests/test_operations.py), clase `Fixes`). También se comprobó el panel completo con un ASB, Electrum y monero-wallet-rpc simulados: las retiradas, el estado y la restauración.

