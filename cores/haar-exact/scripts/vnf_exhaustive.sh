#!/bin/bash
# Exhaustive vnf check split in 4 parallel chunks.  Output: build/reports/vnf_exhaustive.txt
set -e
cd "$(dirname "$0")/.."
mkdir -p build/reports
gcc -O2 -o build/vnf_exhaustive scripts/vnf_exhaustive.c -lm
./build/vnf_exhaustive 23425601 969600000   > build/reports/vnf_part0.txt &
./build/vnf_exhaustive 969600001 1915800000 > build/reports/vnf_part1.txt &
./build/vnf_exhaustive 1915800001 2862000000 > build/reports/vnf_part2.txt &
./build/vnf_exhaustive 2862000001 3808124100 > build/reports/vnf_part3.txt &
wait
cat build/reports/vnf_part[0-3].txt > build/reports/vnf_exhaustive.txt
cat build/reports/vnf_exhaustive.txt
