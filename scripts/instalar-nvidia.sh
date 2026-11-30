#!/bin/bash
# EJEMPLO para Ubuntu: driver NVIDIA (rama 580 server, módulos abiertos, sin entorno gráfico) y CUDA.
# Ajusta la rama (580) a la que soporte tu tarjeta y tu versión de Ubuntu: apt search linux-modules-nvidia
# Usa los módulos ya compilados de Ubuntu para el kernel actual (sin DKMS).
set -e
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  linux-modules-nvidia-580-server-open-generic \
  nvidia-headless-no-dkms-580-server-open \
  nvidia-utils-580-server \
  libnvidia-compute-580-server \
  nvidia-cuda-toolkit
echo
echo "=== Instalado. Falta reiniciar el equipo para cambiar nouveau por el driver NVIDIA: sudo reboot ==="
