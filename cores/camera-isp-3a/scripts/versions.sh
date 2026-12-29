#!/bin/bash
# Record toolchain versions -> reports/versions.txt
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
{
  echo "date: $(date -u +%Y-%m-%dT%H:%MZ)"
  yosys -V
  iverilog -V 2>&1 | head -1
  verilator --version
  nextpnr-ecp5 --version 2>&1 | head -1
  echo "ecppack (prjtrellis): $(dpkg-query -W -f='${Version}' fpga-trellis 2>/dev/null)"
  z3 --version
  echo "sby: $(git -C tools/src/sby describe --tags --always 2>/dev/null || echo n/a) (yosys-0.33 tag)"
  $PY -c "import sys,numpy,cv2,skimage,sklearn,cocotb,scipy,matplotlib;print('python',sys.version.split()[0],'numpy',numpy.__version__,'opencv',cv2.__version__,'skimage',skimage.__version__,'sklearn',sklearn.__version__,'cocotb',cocotb.__version__,'scipy',scipy.__version__,'matplotlib',matplotlib.__version__)"
  $PY -m pip list 2>/dev/null | grep -i -E "^(colour-demosaicing|yowasp-yosys) "
  echo "Infinite-ISP commit: $(git -C data/ext/Infinite-ISP rev-parse HEAD 2>/dev/null || echo 'not fetched (synthetic-only)')"
} > reports/versions.txt 2>&1
cat reports/versions.txt
