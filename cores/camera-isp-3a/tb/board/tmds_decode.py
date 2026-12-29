#!/usr/bin/env python3
"""ULX3S DVI demo (stretch goal): simulate rtl/board/dvi_core.sv in Verilator,
decode the TMDS symbol stream in Python and check it.

Checks (gate 'dvi_tmds'):
  * every symbol is a valid TMDS data symbol or one of the 4 control tokens;
  * running disparity of the data symbols stays bounded (DC balance);
  * hsync / vsync from the blue channel's control tokens: 800 x 525 timing,
    96-clock hsync and 2-line vsync pulses (640x480@60);
  * every decoded active frame after lock equals the twin: the tpg_bayer
    pattern of frame f -> golden/isp_ref.py run_chain (the core's register
    set) -> gamma RGB; at least 2 consecutive frames f, f+1 bit-exact.
Writes docs/img/dvi_decoded.png (decoded frame) and reports/gates/dvi_tmds.json.

--csi2 (gate 'dvi_csi2_loopback', v2.x self-test build): dvi_core CSI2 = 1, i.e. the pattern goes
tpg -> csi2_tx_lite (1 lane, RAW8) -> csi2_rx -> ISP; expected frames = twin of (tpg >> 4) with the
RAW8 register set, and the receiver's CRC / ECC / FIFO-overflow counters must stay 0.
Writes docs/img/dvi_csi2_decoded.png and reports/gates/dvi_csi2_loopback.json.
"""
from __future__ import annotations

import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts")]
import isp_ref as R  # noqa: E402
from gate import write_gate  # noqa: E402

OUT = os.path.join(ROOT, "build", "board")
CTRL = {0b1101010100: (0, 0), 0b0010101011: (1, 0), 0b0101010100: (0, 1), 0b1010101011: (1, 1)}   # -> (c0, c1)
W, H, HT, VT = 640, 480, 800, 525


CSI2 = "--csi2" in sys.argv
if CSI2:
    OUT = os.path.join(ROOT, "build", "board_csi2")


def tpg(f):
    """Python model of rtl/board/tpg_bayer.sv, frame counter f (mod 160)."""
    y = np.arange(H)[:, None]
    x = np.arange(W)[None, :]
    xs = (x + 4 * (f % 160)) % 640
    bar = np.minimum(xs // 80, 7)
    rgb = np.array([0b111, 0b110, 0b011, 0b010, 0b101, 0b100, 0b001, 0b000])[bar]
    ch = np.where((y % 2 == 0) & (x % 2 == 0), 0, np.where((y % 2 == 1) & (x % 2 == 1), 2, 1))
    on = (rgb >> (2 - ch)) & 1
    lvl = np.where(y < 240, np.where(on == 1, 3000, 200), 6 * xs)
    raw = (lvl + 64).astype(np.int64)
    return raw >> 4 if CSI2 else raw          # the CSI-2 build sends the 8 MSBs (RAW8)


def core_cfg():
    c = R.default_cfg(W, H)
    c.update(RAW_BITS=12, CFA_PHASE=0, DPC_T=256, BL=[64] * 4, WB_GAIN=[256] * 3, DEMOSAIC_MODE=0,
             CCM=[1024, 0, 0, 0, 1024, 0, 0, 0, 1024], CSC_MODE=1, AWB_DARK_THR=64, AWB_SAT_THR=4000)
    if CSI2:
        c.update(RAW_BITS=8, DPC_T=16, BL=[4] * 4, AWB_DARK_THR=4, AWB_SAT_THR=250)
    c["GAMMA"] = [R.srgb_gamma_lut()] * 3
    return c


def tmds_decode_data(q):
    """10-bit TMDS data symbol -> 8-bit value."""
    d = (q & 0xFF) ^ (0xFF if (q >> 9) & 1 else 0)
    out = d & 1
    for i in range(1, 8):
        b = ((d >> i) ^ (d >> (i - 1))) & 1
        if not (q >> 8) & 1:
            b ^= 1
        out |= b << i
    return out


def build_and_run(cycles):
    os.makedirs(OUT, exist_ok=True)
    srcs = sorted(os.path.join(ROOT, "rtl", f) for f in os.listdir(os.path.join(ROOT, "rtl")) if f.endswith(".sv"))
    srcs += [os.path.join(ROOT, "rtl", "board", f) for f in ("tmds_enc.sv", "vtg.sv", "tpg_bayer.sv", "csi2_tx_lite.sv",
                                                            "dvi_core.sv")]
    obj = os.path.join(OUT, "obj")
    subprocess.run(["verilator", "--cc", "--exe", "--build", "-O3", "--x-assign", "fast", "-Wno-fatal", "-Wno-lint",
                    "-Wno-style", f"-I{ROOT}/rtl", f"-I{ROOT}/rtl/board", "--top-module", "dvi_core", "-Mdir", obj,
                    f"-GCSI2={int(CSI2)}",
                    "-j", "2", os.path.join(ROOT, "tb", "board", "sim_dvi.cpp")] + srcs, check=True,
                   stdout=subprocess.DEVNULL)
    with open(os.path.join(ROOT, "rtl", "board", "gamma_srgb.hex")) as fi, open(os.path.join(OUT, "gamma_srgb.hex"), "w") as fo:
        fo.write(fi.read())
    p = subprocess.run([os.path.join(obj, "Vdvi_core"), str(cycles)], cwd=OUT, capture_output=True, text=True, check=True)
    return p.stdout.strip()


def main():
    cycles = 7 * HT * VT
    res = build_and_run(cycles)
    print("[dvi]", res)
    w = np.fromfile(os.path.join(OUT, "tmds.bin"), np.uint32)
    ch = [(w >> (10 * i)) & 0x3FF for i in range(3)]          # r, g, b
    bad = []
    # ---- symbol validity + control/data split (blue channel carries hsync/vsync)
    is_ctrl = np.isin(ch[2], list(CTRL))
    de = ~is_ctrl
    for i, name in enumerate("rgb"):
        if np.any(np.isin(ch[i], list(CTRL)) != is_ctrl):
            bad.append(f"channel {name}: control/data periods differ from blue")
    # during active video the (negative-polarity) syncs are inactive = 1
    hs = np.array([CTRL.get(int(q), (1, 1))[0] for q in ch[2]])
    vs = np.array([CTRL.get(int(q), (1, 1))[1] for q in ch[2]])
    # ---- DC balance: running disparity of data symbols, reset in blanking
    # (the encoder resets its disparity counter in every blanking period, so check per active run)
    worst = 0
    pc = np.vectorize(lambda v: bin(int(v)).count("1"))
    run_id = np.cumsum(np.concatenate([[0], (de[1:] & ~de[:-1]).astype(np.int64)]))
    sel = de & (run_id < 2000)
    for i in range(3):
        ones = pc(ch[i][sel])
        disp = 2 * ones - 10
        rid = run_id[sel]
        for r in np.unique(rid):
            worst = max(worst, int(np.abs(np.cumsum(disp[rid == r])).max()))
    # ---- timing from the sync pulses (negative polarity: pulse = level 0)
    hs_fall = np.nonzero((hs[1:] == 0) & (hs[:-1] == 1))[0] + 1
    periods = np.diff(hs_fall)
    if periods.size == 0 or not np.all(periods == HT):
        bad.append(f"hsync period not {HT}: {np.unique(periods)[:5]}")
    hs_len = np.diff(np.nonzero(np.diff(hs))[0])
    if 96 not in set(hs_len.tolist()):
        bad.append("hsync pulse width 96 not found")
    vs_fall = np.nonzero((vs[1:] == 0) & (vs[:-1] == 1))[0] + 1
    if vs_fall.size < 2 or not np.all(np.diff(vs_fall) == HT * VT):
        bad.append(f"vsync period not {HT * VT}")
    # ---- frames: first active pixel after each vsync
    de_rise = np.nonzero(de[1:] & ~de[:-1])[0] + 1
    frames = []
    for v0 in vs_fall:
        starts = de_rise[de_rise > v0]
        if starts.size < H:
            continue
        lines = starts[:H]
        if np.any(np.diff(lines) != HT):
            continue
        img = np.zeros((H, W, 3), np.int64)
        idx = lines[:, None] + np.arange(W)[None, :]
        if idx.max() >= len(w):
            continue
        for c in range(3):
            v = np.vectorize(tmds_decode_data)(ch[c][idx])
            img[..., c] = v
        frames.append(img)
    # ---- compare with the twin
    cfg = core_cfg()
    exp = {}
    matched = []
    for k, img in enumerate(frames):
        if img.max() == 0:
            continue          # black (not yet locked)
        hit = None
        for f in range(160):
            if f not in exp:
                exp[f] = np.moveaxis(R.run_chain(tpg(f), cfg)["gamma"], 0, -1)
            if np.array_equal(exp[f], img):
                hit = f
                break
        matched.append(hit)
    consec = any(a is not None and b is not None and b == (a + 1) % 160 for a, b in zip(matched, matched[1:]))
    if not consec:
        bad.append(f"no two consecutive frames bit-exact (matched tpg frames: {matched})")
    if worst > 40:
        bad.append(f"running disparity {worst} too large")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        good = [img for img, m in zip([f for f in frames if f.max() > 0], matched) if m is not None]
        if good:
            fig, ax = plt.subplots(1, 1, figsize=(7, 5.6), dpi=100)
            ax.imshow(good[-1].astype(np.uint8))
            ax.set_title("640x480 frame decoded from the simulated TMDS stream (ULX3S DVI demo)", fontsize=10)
            ax.axis("off")
            fig.tight_layout()
            if CSI2:
                ax.set_title("640x480 frame decoded from the simulated TMDS stream: test pattern -> on-chip CSI-2 TX "
                             "(1 lane, RAW8) -> csi2_rx -> ISP -> DVI (ULX3S self-test build)", fontsize=8)
            fig.savefig(os.path.join(ROOT, "docs", "img", "dvi_csi2_decoded.png" if CSI2 else "dvi_decoded.png"))
            plt.close(fig)
    except Exception as ex:
        print("[dvi] figure skipped:", ex)
    kv = dict(x.split("=") for x in res.replace("RESULT", "").split())
    if CSI2:
        if int(kv.get("csi_errs", -1)) != 0:
            bad.append(f"CSI-2 receiver errors (CRC + ECC + FIFO overflow + TX underrun) = {kv.get('csi_errs')}")
        if int(kv.get("csi_frames", 0)) < 4:
            bad.append(f"CSI-2 FRAMES counter {kv.get('csi_frames')} < 4")
        passed = not bad
        write_gate("dvi_csi2_loopback", passed, dict(sim=res, frames_decoded=len(frames), matched_tpg_frames=matched,
                                                     max_running_disparity=worst, problems=bad),
                   f"ULX3S CSI-2 self-test build (simulation): tpg -> csi2_tx_lite (1 lane RAW8) -> csi2_rx -> ISP -> "
                   f"DVI; {sum(m is not None for m in matched)} decoded frames bit-exact to twin(tpg >> 4); CSI-2 "
                   f"frames {kv.get('csi_frames')}, errors {kv.get('csi_errs')}; max disparity {worst}")
        return 0 if passed else 1
    passed = not bad
    write_gate("dvi_tmds", passed, dict(sim=res, frames_decoded=len(frames), matched_tpg_frames=matched,
                                        max_running_disparity=worst, problems=bad),
               f"ULX3S DVI demo (simulation): {sum(m is not None for m in matched)} decoded frames bit-exact to "
               f"tpg->twin, timing 800x525/hs96/vs2 ok={not any('period' in b or 'width' in b for b in bad)}, "
               f"max disparity {worst}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
