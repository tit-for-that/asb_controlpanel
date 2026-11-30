# Minado en GPU (NVIDIA)

Con una GPU NVIDIA y CUDA, el panel mina direcciones e identidades miles de veces más rápido que con la CPU. Velocidades medidas con una RTX 6000 Ada:

| Tipo | CPU (16 núcleos, Python) | GPU |
|---|---|---|
| Bitcoin `bc1q` | ~40.000/s | ~2.700 millones/s |
| Monero | ~50.000/s | ~3.600 millones/s |
| .onion (al principio) | ~100.000/s | ~3.800 millones/s |
| .onion (en medio/al final) | ~100.000/s | ~1.400 millones/s |
| Peer ID | ~100.000/s | ~100 millones/s |

Si no hay GPU, o si falla, el panel mina por CPU sin que tengas que hacer nada. **Todo resultado de la GPU se vuelve a calcular en Python** antes de aceptarlo.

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
