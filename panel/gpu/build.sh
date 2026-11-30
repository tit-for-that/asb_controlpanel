#!/bin/bash
# Recompila el minero GPU y lo verifica contra vanity_core (Python). Uso: ./build.sh
set -e
cd "$(dirname "$0")"
python3 -I gen_consts.py
nvcc -O3 -arch=native -std=c++17 -o vanity_gpu.new vanity_gpu.cu
mv vanity_gpu.new vanity_gpu
./vanity_gpu selftest
python3 -I verify_gpu.py
