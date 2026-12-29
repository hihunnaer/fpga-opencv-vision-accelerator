#!/usr/bin/env bash
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
{
  echo "# Toolchain versions (recorded by make versions)"
  echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "os: $(. /etc/os-release; echo $PRETTY_NAME)"
  echo "yosys: $(yosys -V)"
  echo "iverilog: $(iverilog -V 2>&1 | head -1)"
  echo "verilator: $(verilator --version)"
  echo "nextpnr-ecp5: $(nextpnr-ecp5 --version 2>&1 | head -1)"
  echo "fpga-trellis (ecppack): $(dpkg-query -W -f='${Version}' fpga-trellis 2>/dev/null)"
  echo "z3: $(z3 --version)"
  echo "sby: $(tools/sby/bin/sby --help 2>&1 | head -1 || echo missing) (git tag yosys-0.33)"
  echo "g++: $(g++ --version | head -1)"
  . .venv/bin/activate
  echo "python: $(python --version)"
  python -c "import numpy,cv2,skimage,matplotlib,cocotb;print('numpy',numpy.__version__);print('opencv',cv2.__version__);print('scikit-image',skimage.__version__);print('matplotlib',matplotlib.__version__);print('cocotb',cocotb.__version__)"
  echo "yowasp-yosys: $(yowasp-yosys -V 2>/dev/null | sed -E 's#Clang /[^ ]*clang\+\+ #Clang #g')"
} > reports/versions.txt 2>&1
cat reports/versions.txt
