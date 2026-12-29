#!/usr/bin/env bash
# One-time toolchain setup (Ubuntu 24.04). Idempotent.
#   apt : verilator 5.020, iverilog 12, yosys 0.33, nextpnr-ecp5, fpga-trellis, z3
#   pip : numpy, opencv-python-headless==5.1.0.95 (pinned), scikit-image, scikit-learn,
#         matplotlib, pillow, imageio, cocotb==2.1.0
#   sby : SymbiYosys, yosys-0.33 tag, built from github into ~/.local (yowasp-sby and
#         apt boolector are NOT used: tested broken/too old with this flow)
set -e
if ! command -v verilator >/dev/null || ! command -v nextpnr-ecp5 >/dev/null; then
  sudo -n true 2>/dev/null && SUDO=sudo || SUDO=
  $SUDO apt-get update -qq
  DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq verilator iverilog yosys \
      nextpnr-ecp5 fpga-trellis z3 zip
fi
python3 -c "import cv2, skimage, sklearn, matplotlib, cocotb, imageio; assert cv2.__version__.startswith('5.1.0')" 2>/dev/null || \
  pip install -q numpy opencv-python-headless==5.1.0.95 scikit-image scikit-learn matplotlib pillow imageio cocotb==2.1.0
export PATH="$HOME/.local/bin:$PATH"
if ! command -v sby >/dev/null; then
  SRC="${TOOLS_SRC:-$HOME/tools-src}"; mkdir -p "$SRC"
  [ -d "$SRC/sby" ] || git clone --depth 1 -b yosys-0.33 https://github.com/YosysHQ/sby "$SRC/sby"
  make -C "$SRC/sby" install PREFIX="$HOME/.local" >/dev/null
fi
echo "tools OK"
