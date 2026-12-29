#!/bin/bash
# Record tool versions into reports/versions.txt
cd "$(dirname "$0")/.."
. .venv/bin/activate 2>/dev/null
{
echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "os: $(. /etc/os-release; echo $PRETTY_NAME), $(nproc) vCPU"
echo "yosys: $(yosys -V)"
echo "iverilog: $(iverilog -V 2>/dev/null | head -1)"
echo "verilator: $(verilator --version)"
echo "nextpnr-ecp5: $(nextpnr-ecp5 --version 2>&1 | head -1)"
echo "ecppack: $(dpkg -s fpga-trellis 2>/dev/null | awk '/^Version/{print $2}') (fpga-trellis)"
echo "z3: $(z3 --version)"
echo "sby: tools/src/sby @ $(git -C tools/src/sby rev-parse --short HEAD 2>/dev/null) (tag yosys-0.33)"
echo "g++: $(g++ --version | head -1)"
echo "python: $(python --version)"
python - <<'PY'
import importlib
for m in ["cocotb", "pyuvm", "cocotb_coverage", "numpy", "cv2", "skimage", "matplotlib", "imageio"]:
    try:
        mod = importlib.import_module(m); print(f"{m}: {getattr(mod, '__version__', '?')}")
    except Exception as e:
        print(f"{m}: not importable ({e})")
PY
echo "yowasp-yosys: $(yowasp-yosys -V 2>/dev/null)"
} > reports/versions.txt
cat reports/versions.txt
