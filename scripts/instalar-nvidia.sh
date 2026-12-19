#!/bin/bash
# EJEMPLO para Ubuntu: driver NVIDIA (rama 580 server, módulos abiertos, sin entorno gráfico) y CUDA.
# Ajusta la rama (580) a la que soporte tu tarjeta y tu versión de Ubuntu: apt search linux-modules-nvidia
# Usa los módulos ya compilados de Ubuntu para el kernel actual (sin DKMS).
set -e
# --- idioma ---
# Idioma de los mensajes (es/en): --lang en|es (o --lang=en), si no ATOMIC_LANG=en|es, si no el del entorno (LC_ALL,
# LC_MESSAGES o LANG, el primero que tenga valor): «en…» → inglés; si no, español. Los demás argumentos no cambian.
# Se exporta en ATOMIC_LANG para los scripts que se llamen desde aquí. _t 'español' 'English' escribe uno de los dos.
L=; n=$#
while [ "$n" -gt 0 ]; do
  a=$1; shift; n=$((n - 1))
  case "$a" in
    --lang=*) L=${a#--lang=} ;;
    --lang) if [ "$n" -gt 0 ]; then L=$1; shift; n=$((n - 1)); fi ;;
    *) set -- ${1+"$@"} "$a" ;;
  esac
done
case "$L" in en|es) ;; *) L=${ATOMIC_LANG:-} ;; esac
case "$L" in en|es) ;; *) case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in en*) L=en ;; *) L=es ;; esac ;; esac
export ATOMIC_LANG="$L"
_t() { if [ "$L" = en ] && [ $# -ge 2 ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
msg() { _t "$@"; printf '\n'; }
# --- fin idioma ---
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  linux-modules-nvidia-580-server-open-generic \
  nvidia-headless-no-dkms-580-server-open \
  nvidia-utils-580-server \
  libnvidia-compute-580-server \
  nvidia-cuda-toolkit
echo
msg "=== Instalado. Falta reiniciar el equipo para cambiar nouveau por el driver NVIDIA: sudo reboot ===" "=== Installed. Restart the machine to replace nouveau with the NVIDIA driver: sudo reboot ==="
