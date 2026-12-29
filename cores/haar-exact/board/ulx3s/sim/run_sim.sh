#!/bin/bash
# Build (Verilator) and run the haar_demo simulation, then check it.
# usage: board/ulx3s/sim/run_sim.sh [sim|board] [max_ms] [det_frames]
#   sim   : reduced 96x72 test image (default; the detector config is still NENG=2 NCOPY=2
#           MAX 320x240 COEF_AW=13, i.e. the board build, only the image/config ROMs differ)
#   board : the full 320x240 board image (slow: ~5 M detector cycles per frame)
set -e
cd "$(dirname "$0")/../../.."
PYTHON=${PYTHON:-python3}
MODE=${1:-sim}
MAXMS=${2:-200}
NDET=${3:-2}
GEN=board/ulx3s/gen
if [ "$MODE" = board ]; then W=320; H=240; else W=96; H=72; fi
TAG=${W}x${H}
NS=$(wc -l < $GEN/scl_$TAG.hex)
NW=$(wc -l < $GEN/cfg_${TAG}_data.hex)
NSEG=$(wc -l < $GEN/cfg_${TAG}_seg.hex)
OUT=board/ulx3s/build/sim_$TAG
mkdir -p $OUT
RTL="rtl/haar_ram.sv rtl/haar_rsqrt.sv rtl/haar_engine.sv rtl/haar_rom.sv rtl/haar_wq.sv rtl/haar_producer.sv rtl/haar_csr.sv rtl/haar_top.sv"
P=$(pwd)
if [ ! -x $OUT/obj/Vhaar_demo ] || [ -n "$REBUILD" ]; then
  verilator --cc --exe --build -j 1 -O2 --x-assign fast --x-initial fast \
    -Wno-fatal -Wno-WIDTHEXPAND -Wno-WIDTHTRUNC -Wno-UNUSEDSIGNAL -Wno-UNUSEDPARAM \
    -Irtl -Irtl/gen --top-module haar_demo -Mdir $OUT/obj \
    -GW=$W -GH=$H -GNSCALES=$NS -GNWRITES=$NW -GNSEG=$NSEG \
    -GIMG_HEX="\"$P/$GEN/img_$TAG.hex\"" -GDATA_HEX="\"$P/$GEN/cfg_${TAG}_data.hex\"" \
    -GSEG_HEX="\"$P/$GEN/cfg_${TAG}_seg.hex\"" -GSCL_HEX="\"$P/$GEN/scl_$TAG.hex\"" \
    -GROM_FILE="\"$P/rtl/gen/cascade_rom.hex\"" \
    $RTL board/ulx3s/rtl/dvi_tx.sv board/ulx3s/rtl/haar_demo.sv \
    $P/board/ulx3s/sim/tb_demo.cpp -o Vhaar_demo > $OUT/build.log 2>&1 || { tail -30 $OUT/build.log; exit 1; }
fi
T0=$SECONDS
$OUT/obj/Vhaar_demo $OUT $MAXMS $NDET || echo "tb exit status $?"
echo "simulation wall time $((SECONDS - T0)) s" | tee -a $OUT/sim_log.txt
mkdir -p board/ulx3s/doc
PYTHONDONTWRITEBYTECODE=1 $PYTHON board/ulx3s/sim/check_sim.py $OUT $GEN $W $H board/ulx3s/doc/sim_frame_$TAG.png
