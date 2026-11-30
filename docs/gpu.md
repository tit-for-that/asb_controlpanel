# Minado en GPU (NVIDIA)

Con una GPU NVIDIA y CUDA, el panel mina direcciones e identidades miles de veces más rápido que con la CPU. Velocidades medidas con una RTX 6000 Ada:

| Tipo | CPU (16 núcleos, Python) | GPU |
|---|---|---|
| Bitcoin `bc1q` | ~40.000/s | ~2.700 millones/s |
| Monero | ~50.000/s | ~3.600 millones/s |
| .onion (al principio) | ~100.000/s | ~3.800 millones/s |
| .onion (en medio/al final) | ~100.000/s | ~1.400 millones/s |
| Peer ID | ~100.000/s | ~100 millones/s |

La GPU puede estar en la misma máquina que el panel o en otra (ver «GPU en red» más abajo). Si no hay GPU, o si falla, el panel mina por CPU sin que tengas que hacer nada. **Todo resultado de la GPU se vuelve a calcular en Python** antes de aceptarlo.

## 1. Driver y CUDA

En Ubuntu, con los módulos ya compilados de la propia distribución (sin DKMS ni entorno gráfico), mira [`scripts/instalar-nvidia.sh`](../scripts/instalar-nvidia.sh). Ajusta la rama del driver (580 en el ejemplo) a la que soporte tu tarjeta y tu versión de Ubuntu, y reinicia.

Comprueba que funciona con `nvidia-smi` y `nvcc --version`.

## 2. Compilar y verificar

```bash
panel/gpu/build.sh
```

Genera las constantes, compila con `nvcc -arch=native`, ejecuta la autoprueba (SHA-256, SHA-512, RIPEMD-160 y SHA3 contra vectores conocidos) y compara cientos de resultados de la GPU con el código Python. Tiene que terminar en `TODO OK`.

**Después de actualizar el driver o el kernel**, si el minero deja de funcionar, vuelve a ejecutar `build.sh`.

## Máquina virtual (Proxmox u otro)

Si el ASB corre en una VM, hay que pasarle la GPU por PCI passthrough (IOMMU + vfio-pci en el anfitrión). Algunos consejos:
- Activa IOMMU en el anfitrión (en AMD suele bastar con `iommu=pt` en la línea del kernel) y asocia la GPU y su función de audio a `vfio-pci`.
- En Proxmox, **no marques «GPU primaria»** si la tarjeta no la necesita para mostrar imagen: añade `x-vga`, que algunas tarjetas rechazan y la VM no arranca.
- Con máquina `i440fx` no marques «PCI-Express».

## GPU en red: una GPU para varias máquinas

Con passthrough, la GPU es de una sola VM. Para usarla desde varias VM, contenedores u otros PC, pon la GPU en **una** máquina con el servidor `asb-gpu-worker` y enlaza con él los paneles de las demás.

```
 VM con la GPU ─ asb-gpu-worker (HTTPS :8445) ◄── panel de la VM 1
                                              ◄── panel del LXC 2 …
```

**1. En la máquina de la GPU**, con el driver y CUDA ya funcionando:

```bash
git clone https://github.com/tit-for-that/asb_controlpanel.git
cd asb_controlpanel
scripts/instalar-gpu-worker.sh
```

Compila y verifica el minero, crea una clave compartida y un certificado propio, arranca el servicio `asb-gpu-worker` y muestra un **código de enlace**: `asbgpu://IP:8445/HUELLA/CLAVE`. No hace falta ASB ni panel en esa máquina.

**2. En cada panel**, pega el código cuando `install.sh` pregunte por una GPU de otra máquina, o enlázalo en cualquier momento:

```bash
python3 panel/gpu_remote.py enlazar 'asbgpu://…'
sudo systemctl restart asb-panel
```

Para comprobarlo: `python3 panel/gpu_remote.py probar`. Para quitarlo: `python3 panel/gpu_remote.py quitar`.

Cómo funciona:
- Cola de trabajos: la GPU mina un trabajo cada vez y los demás esperan. El panel muestra «en cola, puesto N».
- Si el servidor no responde, el panel sigue minando por CPU.
- Si un panel se cae a mitad, su trabajo se cancela a los 30 s y la GPU queda libre.

Seguridad:
- **HTTPS con huella fijada**: el panel comprueba el certificado del servidor antes de enviar nada, así que nadie puede hacerse pasar por él.
- **Clave compartida** en cada petición. El servidor solo acepta conexiones de las redes privadas, o de las que pongas en `GPU_ALLOW`.
- Las claves encontradas **se generan en la máquina de la GPU** y viajan cifradas al panel. El servidor las borra de memoria al entregarlas y nunca las escribe en disco ni en el registro. Aun así, esa máquina tiene que ser **tuya y de confianza**.
- Cada resultado se vuelve a calcular en Python en el servidor y otra vez en el panel. Uno que no cuadre se descarta.
- El código de enlace lleva la clave: trátalo como una contraseña. Para cambiar la clave: `scripts/instalar-gpu-worker.sh --nueva-clave`. Después hay que volver a enlazar los paneles.
