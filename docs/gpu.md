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

### Debian 13 (trixie)

1. Activa `contrib non-free non-free-firmware` en los repositorios. En el formato clásico (`/etc/apt/sources.list`):
   ```bash
   sudo sed -i -E '/^deb(-src)? https?:/ s/ main( .*)?$/ main contrib non-free non-free-firmware/' /etc/apt/sources.list
   sudo sed -i 's/^deb cdrom:/# deb cdrom:/' /etc/apt/sources.list
   ```
   Si tu sistema usa `/etc/apt/sources.list.d/debian.sources`, cambia allí la línea `Components:`.
2. Instala el driver **propietario** (`nvidia-kernel-dkms`) y CUDA:
   ```bash
   sudo apt update && sudo apt install -y linux-headers-amd64 nvidia-kernel-dkms firmware-nvidia-gsp nvidia-smi libcuda1 nvidia-cuda-toolkit
   ```
3. Si el sistema tiene escritorio y solo vas a usar la GPU para calcular, arranca sin él: `sudo systemctl set-default multi-user.target`.
4. Reinicia y comprueba con `nvidia-smi` y `nvcc --version`.

> **No uses `nvidia-open-kernel-dkms` (driver 550.163.01) con kernels 6.12.100 o posteriores.** No compila: `nv-pci.c: error: too few arguments to function 'pci_resize_resource'` y `apt` termina con *Se encontraron errores al procesar: nvidia-open-kernel-dkms*. Es el [bug de Debian #1143204](https://bugs.debian.org/1143204): el kernel añadió un argumento a esa función y el módulo *open* aún no lo tiene en cuenta. El módulo propietario del mismo driver sí compila y funciona igual con las RTX recientes. Si ya instalaste el *open*, cámbialo con:
> ```bash
> sudo apt install -y nvidia-kernel-dkms nvidia-open-kernel-dkms-
> sudo dkms status    # debe decir «installed», no «added»
> ```

Probado con Debian 13, kernel 6.12.118, driver 550.163.01, CUDA 12.4 y una RTX 6000 Ada.

### En cualquier sistema

Comprueba que funciona con `nvidia-smi` y `nvcc --version`.

## 2. Compilar y verificar

```bash
panel/gpu/build.sh
```

Genera las constantes, compila con `nvcc -arch=native`, ejecuta la autoprueba (SHA-256, SHA-512, RIPEMD-160 y SHA3 contra vectores conocidos) y compara cientos de resultados de la GPU con el código Python. Tiene que terminar en `TODO OK`.

**Después de actualizar el driver o el kernel**, si el minero deja de funcionar, vuelve a ejecutar `build.sh`.

## Máquina virtual (Proxmox u otro)

Si el atomic_xmr corre en una VM, hay que pasarle la GPU por PCI passthrough (IOMMU + vfio-pci en el anfitrión). Algunos consejos:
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

Compila y verifica el minero, crea una clave compartida y un certificado propio, arranca el servicio `asb-gpu-worker` y muestra un **código de enlace**: `asbgpu://IP:8445/HUELLA/CLAVE`. No hace falta atomic_xmr ni panel en esa máquina.

**2. En cada panel**, pega el código en **Configuración → Panel → GPU para el minado** (pide la contraseña de asb-controller). Ahí también ves si la GPU responde, si está lista y si el minado en curso la está usando, y puedes probarla o desvincularla. También se puede enlazar cuando `install.sh` pregunte por una GPU de otra máquina, o desde la terminal:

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
