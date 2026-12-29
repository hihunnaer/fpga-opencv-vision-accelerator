#!/usr/bin/env python3
"""CSI-2 receiver verification (v2.0): end-to-end (G2), error injection (G3), CDC ratios.

Each run: RAW frames -> golden/csi2.py TX model (packets, lanes, D-PHY bursts, random bit
phase and lane skew) -> lanes.bin -> Verilator camera_isp_csi2_top (dual- or single-clock)
-> checks:
  * the receiver -> ISP stream (rx.bin) equals golden/csi2.rx_reference beat for beat
    (pixel, SOF, EOL), and its CSR counters equal the reference counters;
  * clean runs: the ISP output (isp.bin) equals the twin (golden/isp_ref.py) fed with the
    RAW frames directly, i.e. CSI-2 RX -> ISP == RAW -> ISP pixel for pixel;
  * no run may hit the watchdog.
Gates: csi2_e2e, csi2_errors (scripts call these via main()).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from multiprocessing import Pool

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in ("golden", "scripts", "tb/verilator"):
    sys.path.insert(0, os.path.join(ROOT, p))
import csi2 as C  # noqa: E402
import isp_ref as R  # noqa: E402
import run_bitexact as RB  # noqa: E402
from gate import synthetic_only, write_gate  # noqa: E402
from regmap_gen import ADDR  # noqa: E402

OUT = os.path.join(ROOT, "build", "csi2")
CSR = dict(ID=0x00, CTRL=0x04, VC=0x08, DT=0x0C, WIDTH=0x10, HEIGHT=0x14, STATUS=0x18, FRAME_NUM=0x1C)
CNT_ADDR = {n: 0x20 + 4 * i for i, n in enumerate(["packets", "ecc_corr", "ecc_bad", "crc_err", "unknown_dt",
                                                    "wc_err", "truncated", "frames", "vc_skip", "fifo_ovf",
                                                    "line_err", "skew_ovf", "emb"])}
EMB_INFO, EMB_DATA = 0x54, 0x60
LANE_CODE = {1: 0, 2: 1, 4: 2}


COV = False          # --cov: the --coverage-line build (each run leaves <run dir>/coverage.dat)


def exe(sync):
    return os.path.join(OUT, f"obj_cov_sync{sync}" if COV else f"obj_sync{sync}", "Vcamera_isp_csi2_top")


def isp_cfg(W, H, bits, phase=0, rng=None, full=True):
    c = R.default_cfg(W, H)
    c.update(RAW_BITS=bits, CFA_PHASE=phase)
    if rng is not None and full:
        c2 = RB.random_cfg(rng, W, H)
        for k in ("BL", "WB_GAIN", "CCM", "DPC_T", "DEMOSAIC_MODE", "CSC_MODE", "GAMMA", "BYPASS", "AF_WIN",
                  "AF_ZONE", "LSC_CX", "LSC_CY", "LSC_K"):
            if k in c2:
                c[k] = c2[k]
        c["BL"] = [min(int(b), (1 << bits) // 8) for b in c["BL"]]
    c["RAW_BITS"] = bits
    return c


def isp_cmds(cfg, gamma=True):
    v = RB.reg_values(cfg)
    out = [f"IW {ADDR[k]:x} {int(x) & 0xFFFFFFFF:x}" for k, x in v.items() if k != "CTRL"]
    if gamma:
        for i in range(3):
            out.append(f"IW {ADDR['GAMMA_SEL']:x} {i:x}")
            out.append(f"IW {ADDR['GAMMA_ADDR']:x} 0")
            out += [f"IW {ADDR['GAMMA_DATA']:x} {int(x):x}" for x in cfg["GAMMA"][i]]
    out.append(f"IW {ADDR['CTRL']:x} {v['CTRL']:x}")
    return out


def csi_cmds(lanes, vc, dt, W, H, vcx=False):
    # v2.6: with VCX off, VC[3:2] are written as ones: they must be ignored and read back as 0
    vw = vc if vcx else (vc | 0xC)
    return [f"CW {CSR['VC']:x} {vw:x}", f"CW {CSR['DT']:x} {dt:x}", f"CW {CSR['WIDTH']:x} {W:x}",
            f"CW {CSR['HEIGHT']:x} {H:x}", f"CW {CSR['CTRL']:x} {1 | (LANE_CODE[lanes] << 4) | (int(vcx) << 8):x}",
            "IDLE 16"]


CFG_READS = dict(r_ctrl=CSR["CTRL"], r_vc=CSR["VC"], r_dt=CSR["DT"], r_w=CSR["WIDTH"], r_h=CSR["HEIGHT"], r_unmapped=0x58)


def read_cmds():
    # v2.5: a write to an unmapped address (must change nothing), then read back the configuration
    # registers and an unmapped address (reads 0)
    out = ["CW 58 ffffffff"] + [f"CR {a:x} {n}" for n, a in CFG_READS.items()]
    out += [f"CR {a:x} {n}" for n, a in CNT_ADDR.items()]
    out += [f"CR {CSR['STATUS']:x} status", f"CR {CSR['FRAME_NUM']:x} frame_num", f"CR {CSR['ID']:x} id"]
    out += [f"CR {EMB_INFO:x} emb_info"] + [f"CR {EMB_DATA + 4 * i:x} emb_d{i}" for i in range(8)]
    return out


def blanking(W, ready_pct, pb, pc, isp=True):
    """Sensor blanking in byte clocks so that the ISP (1 px/clk at most, slowed by the output
    back-pressure) drains each line before the next one: the no-back-pressure rule."""
    rf = 1.0 if ready_pct == 0 else ready_pct / 100.0
    line = int(np.ceil((W / rf * 1.3 + 64) * pc / pb))
    frame = int(np.ceil(((6 * W + 800) / rf) * pc / pb)) if isp else line
    return line, frame


def run_case(spec):
    """spec: dict(name, frames [raw], bits, lanes, sync, pb, pc, ready, seed, errors {pkt_index: kind},
    truncate {pkt_index: n}, check_isp, vc, ls_le).  v2.6 (VCX mode, UNVERIFIED ECC columns): vcx (4-bit vc),
    other_vc (a second stream on that VC, interleaved packet by packet), swap_cols (the sender uses the
    opposite D24 / D25 column assignment)."""
    t0 = time.time()
    d = os.path.join(OUT, "runs", spec["name"])
    os.makedirs(d, exist_ok=True)
    rng = np.random.default_rng(spec["seed"])
    frames = spec["frames"]
    H, W = frames[0].shape
    bits, lanes, vc = spec["bits"], spec["lanes"], spec.get("vc", 0)
    vcx = bool(spec.get("vcx"))
    dt = C.RAW_DT[bits]
    pk, kinds = [], []
    emb = spec.get("emb") or [()] * len(frames)
    for f, raw in enumerate(frames):
        for p in C.frame_packets(raw, bits, vc=vc, frame_no=f + 1, ls_le=spec.get("ls_le", False), emb=emb[f],
                                 vcx=vcx):
            pk.append(p)
    if spec.get("swap_cols"):
        pk = [C.header_bytes(vc, p[0] & 0x3F, p[1] | (p[2] << 8), True, (0x3E, 0x3D)) + p[4:] for p in pk]
    # extra packets: other VC / embedded data (ignored), unknown DT
    for i, kind in sorted(spec.get("errors", {}).items()):
        if kind == "vc":
            h = pk[i][0] | (pk[i][1] << 8) | (pk[i][2] << 16)
            # VCX mode: a VC that differs only in VC[3:2]
            pk[i] = C.header_bytes(vc ^ (4 << (i & 1)) if vcx else (vc + 1) & 3, h & 0x3F, h >> 8, vcx) + pk[i][4:]
        else:
            pk[i] = C.inject(pk[i], kind, rng, vcx)
        kinds.append(kind)
    if not vcx:
        # default mode: ECC byte bits [7:6] must be ignored, so every header carries random values there
        # (own generator: the older run specifications are unchanged)
        r76 = np.random.default_rng(700000 + spec["seed"])
        pk = [p[:3] + [(p[3] & 0x3F) | (int(r76.integers(0, 4)) << 6)] + p[4:] for p in pk]
    line_g, frame_g = blanking(W, spec["ready"], spec["pb"], spec["pc"], spec.get("check_isp", True))
    if "line_gap_fixed" in spec:
        line_g = spec["line_gap_fixed"]
    frame_ends = set()
    k = 0
    for f, raw in enumerate(frames):
        k += len(C.frame_packets(raw, bits, ls_le=spec.get("ls_le", False), emb=emb[f]))
        frame_ends.add(k - 1)
    trunc = spec.get("truncate", {})
    if "other_vc" in spec:
        other = [p for f, raw in enumerate(frames)
                 for p in C.frame_packets(((1 << bits) - 1) - raw, bits, vc=spec["other_vc"], frame_no=100 + f,
                                          ls_le=spec.get("ls_le", False), emb=emb[f], vcx=vcx)]
        pk = [p for pair in zip(pk, other) for p in pair]
        frame_ends = {2 * i + 1 for i in frame_ends}
    trails = {}
    data, hs, phases = C.build_stream(pk, lanes, rng, skew_max=spec.get("skew", 3),
                                      line_gap=lambda i, p: frame_g if i in frame_ends else line_g,
                                      truncate=trunc, trail_out=trails)
    lanes_w = (data.astype(np.uint64) | (hs.astype(np.uint64) << np.uint64(32)))
    if spec.get("ce_gap"):
        # v2.5: lane_ce strobe (a PHY with 1:4 gearing delivers a word every 2nd clock): before each word
        # insert a clock with lane_ce = 0 ("alt": always; a float: with that probability), whose data is
        # random and whose hs mask repeats the previous word's -- the receiver must ignore it
        mode = spec["ce_gap"]
        ins = np.ones(len(lanes_w), bool) if mode == "alt" else (rng.random(len(lanes_w)) < float(mode))
        prev_hs = np.concatenate([np.zeros(1, np.uint64), (lanes_w[:-1] >> np.uint64(32)) & np.uint64(0xF)])
        junk = rng.integers(0, 1 << 32, len(lanes_w)).astype(np.uint64) | (prev_hs << np.uint64(32)) | np.uint64(1 << 36)
        out = np.empty(len(lanes_w) + int(ins.sum()), np.uint64)
        pos = np.arange(len(lanes_w)) + np.cumsum(ins)
        out[pos] = lanes_w
        out[pos[ins] - 1] = junk[ins]
        lanes_w = out
    lanes_w.tofile(os.path.join(d, "lanes.bin"))
    icfg = spec.get("isp_cfg") or isp_cfg(W, H, 12 if bits == 16 else bits)
    # STATUS write-1-to-clear (v2.5): a 0 write keeps the sticky bits, a 3 write clears both
    w1c = [f"CW {CSR['STATUS']:x} 0", f"CR {CSR['STATUS']:x} status_keep", f"CW {CSR['STATUS']:x} 3",
           f"CR {CSR['STATUS']:x} status_cleared"]
    cmds = (isp_cmds(icfg, gamma=spec.get("check_isp", True)) + csi_cmds(lanes, vc, dt, W, H, vcx) + ["GO", "WAIT"]
            + read_cmds() + w1c)
    with open(os.path.join(d, "cmds.txt"), "w") as fo:
        fo.write("\n".join(cmds) + "\n")
    max_cyc = int(len(data) * spec["pb"] / spec["pc"] * 3 + 400000 + 20 * W * H * len(frames))
    p = subprocess.run([exe(spec["sync"]), d, str(spec["pb"]), str(spec["pc"]), str(spec["ready"]), str(spec["seed"]),
                        str(max_cyc), str(8 * W + 2000)], capture_output=True, text=True, timeout=7200)
    res = dict(kv.split("=") for kv in p.stdout.split("RESULT", 1)[1].split()) if "RESULT" in p.stdout else {}
    problems = []
    if p.returncode != 0 or not res:
        problems.append(f"harness rc={p.returncode} {p.stderr[-300:]}")
        return dict(name=spec["name"], passed=False, problems=problems)
    if res.get("timeout") == "1":
        problems.append("watchdog: timeout")
    # reference
    bursts = C.bursts_from_packets(pk, truncate=trunc, lanes=lanes, trails=trails)
    caps = []
    ref_beats, ref_cnt, ref_fno = C.rx_reference(bursts, dict(vc=vc, dt=dt, width=W, height=H, vcx=vcx), emb_out=caps)
    rx = np.fromfile(os.path.join(d, "rx.bin"), np.uint32)
    got = [(int(w & 0xFFFF), int((w >> 16) & 1), int((w >> 17) & 1)) for w in rx]
    regs = {}
    for line in open(os.path.join(d, "regs.txt")):
        a, b = line.split()
        regs[a] = int(b)
    ovf = regs.get("fifo_ovf", 0)
    # v2.5: configuration read-back, unmapped address, STATUS write-1-to-clear
    exp_cfg = dict(r_ctrl=1 | (LANE_CODE[lanes] << 4) | (int(vcx) << 8), r_vc=vc, r_dt=dt, r_w=W, r_h=H, r_unmapped=0)
    for n, e in exp_cfg.items():
        if regs.get(n, -1) != e:
            problems.append(f"CSR read-back {n}: {regs.get(n, -1):#x} != {e:#x}")
    if regs.get("status_keep", -1) != regs.get("status", -2):
        problems.append(f"STATUS changed by a 0 write: {regs.get('status')} -> {regs.get('status_keep')}")
    if regs.get("status_cleared", -1) != 0:
        problems.append(f"STATUS not cleared by writing 3: {regs.get('status_cleared')}")
    if spec.get("allow_ovf") and ovf:
        # overflow run (FIFO sizing experiment): groups were dropped by design; only the counter,
        # the sticky status bit and the absence of a hang are checked
        if not (regs.get("status", 0) & 1):
            problems.append("fifo overflow counted but STATUS[0] not set")
        if res.get("timeout") == "1":
            problems.append("watchdog: timeout")
        return dict(name=spec["name"], passed=not problems, problems=problems, fifo_ovf=ovf, W=W, H=H,
                    line_gap=line_g, pb=spec["pb"], pc=spec["pc"], lanes=lanes, bits=bits,
                    rx_beats=len(got), wall_s=round(time.time() - t0, 1))
    if got != ref_beats:
        n = min(len(got), len(ref_beats))
        first = next((i for i in range(n) if got[i] != ref_beats[i]), n)
        problems.append(f"rx stream != reference: {len(got)} vs {len(ref_beats)} beats, first difference at {first}"
                        f" (got {got[first] if first < len(got) else None}, exp {ref_beats[first] if first < len(ref_beats) else None})")
    for n in C.CNT_NAMES + ["line_err"]:
        exp = ref_cnt.get(n, 0) if n != "fifo_ovf" else 0
        if n in regs and (regs[n] & 0xFFFF) != (exp & 0xFFFF):
            problems.append(f"counter {n}: {regs[n]} != {exp}")
    if regs.get("skew_ovf", 0):
        problems.append(f"lane skew FIFO overflow: {regs['skew_ovf']}")
    # embedded data window: the last capture (or nothing)
    if caps:
        c = caps[-1]
        exp_info = c["wc"] | (c["crc_ok"] << 16) | (c["trunc"] << 17) | (1 << 18)
        exp_words = [int.from_bytes(bytes(c["data"][4 * i:4 * i + 4]), "little") for i in range(8)]
    else:
        exp_info, exp_words = 0, [0] * 8
    if regs.get("emb_info", -1) != exp_info:
        problems.append(f"EMB_INFO {regs.get('emb_info', -1):#x} != {exp_info:#x}")
    got_words = [regs.get(f"emb_d{i}", -1) for i in range(8)]
    if got_words != exp_words:
        problems.append(f"EMB_DATA {[hex(x) for x in got_words]} != {[hex(x) for x in exp_words]}")
    if regs.get("id") != 0x43534932:
        problems.append("ID register")
    if frames and ref_cnt["frames"] and regs.get("frame_num", -1) != ref_fno:
        problems.append(f"FRAME_NUM {regs.get('frame_num')} != {ref_fno}")
    isp_ok = None
    if spec.get("check_isp", True):
        isp = np.fromfile(os.path.join(d, "isp.bin"), np.uint32)
        exp = []
        chk = frames[-1:] if spec.get("check_isp") == "last" else frames
        if spec.get("check_isp") == "last":
            isp = isp[-frames[-1].size:]
        for raw in chk:
            if bits == 16:          # YUV422 bypasses the ISP: m_axis = {8'h00, C, Y} = the source samples
                td = raw.reshape(-1).astype(np.uint32)
            else:
                td = R.run_chain(raw, icfg)["tdata"].reshape(-1).astype(np.uint32)
            idx = np.arange(td.size)
            exp.append(td | ((idx == 0).astype(np.uint32) << 24) | ((idx % W == W - 1).astype(np.uint32) << 25))
        exp = np.concatenate(exp)
        isp_ok = isp.size == exp.size and bool(np.array_equal(isp, exp))
        if not isp_ok:
            bad = int((isp[:min(isp.size, exp.size)] != exp[:min(isp.size, exp.size)]).sum())
            problems.append(f"ISP output != twin(RAW): {isp.size} vs {exp.size} beats, {bad} differ")
    return dict(name=spec["name"], passed=not problems, problems=problems, lanes=lanes, bits=bits, sync=spec["sync"],
                pb=spec["pb"], pc=spec["pc"], ready=spec["ready"], seed=spec["seed"], W=W, H=H, frames=len(frames),
                pixels=int(sum(f.size for f in frames)), rx_beats=len(got), counters=ref_cnt, errors=kinds,
                emb_lines=int(sum(len(e) for e in emb)), emb_captures=len(caps),
                truncated=len(trunc), phases=phases, isp_checked=spec.get("check_isp", True), isp_ok=isp_ok,
                fifo_ovf=ovf, line_gap=line_g,
                byte_cycles=int(res.get("byte_cycles", 0)), clk_cycles=int(res.get("clk_cycles", 0)),
                wall_s=round(time.time() - t0, 1))


def emb_lines(seed, n_frames, per_frame=None, max_len=80):
    """Embedded-data payloads (DT 0x12) per frame, from their own generator (the v2.0 run
    specifications are unchanged).  per_frame None: 0..2 lines, random per spec."""
    r = np.random.default_rng(900000 + seed)
    k = int(r.integers(0, 3)) if per_frame is None else per_frame
    return [[list(r.integers(0, 256, int(r.integers(1, max_len + 1)))) for _ in range(k)] for _ in range(n_frames)]


def synth_frames(rng, W, H, bits, n):
    if bits == 16:
        return yuv_frames(rng, W, H, n)
    return [RB.scene(rng, W, H, bits)[0] for _ in range(n)]


def yuv_frames(rng, W, H, n):
    """YUV422 8-bit test frames as {C, Y} samples (C alternates Cb / Cr): random luma, smooth
    random chroma, plus the extreme codes 0x00 / 0xFF somewhere in every frame."""
    out = []
    for _ in range(n):
        y = rng.integers(0, 256, (H, W))
        c = rng.integers(0, 256, (H, W))
        y.flat[int(rng.integers(0, y.size))] = 0
        y.flat[int(rng.integers(0, y.size))] = 255
        c.flat[int(rng.integers(0, c.size))] = 255
        out.append(((c << 8) | y).astype(np.int64))
    return out


def yuv_from_real(raw, cfg):
    """A realistic YUV422 frame: the ISP twin's YCbCr 4:2:2 output (CSC_MODE 2) of a real capture."""
    c = dict(cfg)
    c["CSC_MODE"] = 2
    td = R.run_chain(raw, c)["tdata"]
    return (np.asarray(td, np.int64) & 0xFFFF).reshape(raw.shape)


# clock setups: (name, byte period ps, clk period ps, sync build)
CLOCKS = [("b100_c74", 10000, 13468, 0), ("b125_c74", 8000, 13468, 0), ("b50_c74", 20000, 13468, 0),
          ("b74_c74_async", 13469, 13468, 0), ("single_clk", 13468, 13468, 1)]
PROFILES = [0, 90, 70, 50]          # ISP output TREADY %, 0 = always


def real_frames():
    """Real 12-bit captures (Infinite-ISP) if present: (name, raw, isp cfg)."""
    out = []
    if synthetic_only():
        return out
    import rtl_figures
    for js in ("icarus_real_indoor1_160x120_RGGB_x1800_y300", "real_outdoor4_640x480_GRBG_x481_y880",
               "real_cc_clean_640x480_RGGB_x560_y760", "real_indoor1_1920x1080_RGGB_x336_y454"):
        if not os.path.exists(os.path.join(RB.DATA_DIR, js + ".json")):
            continue
        meta, raw = rtl_figures.load(js)
        cfg = RB.data_cfg(meta)
        cfg["GAMMA"] = [R.srgb_gamma_lut()] * 3
        out.append((js, raw, cfg))
    return out


def e2e_specs():
    rng = np.random.default_rng(20250)
    specs = []
    k = 0
    # real captures: RAW12 as captured and RAW10 (>> 2, BL scaled) through every lane count
    for j, (name, raw, cfg) in enumerate(real_frames()):
        big = raw.shape[1] >= 1920
        for bits in ((12,) if big else (12, 10)):
            r = raw if bits == 12 else (raw >> 2)
            c = dict(cfg)
            c["RAW_BITS"] = bits
            if bits == 10:
                c["BL"] = [int(b) >> 2 for b in c["BL"]]
            lanes = 4 if big else (1, 2, 4)[(j + bits) % 3]
            ck = CLOCKS[(j + bits) % len(CLOCKS)] if not big else CLOCKS[0]
            prof = 0 if big else PROFILES[(j + bits) % len(PROFILES)]
            nf = 1 if big else 2
            k += 1
            specs.append(dict(name=f"real_{name[:24]}_r{bits}_l{lanes}_{ck[0]}_p{prof}", frames=[r] * nf, bits=bits,
                              lanes=lanes, sync=ck[3], pb=ck[1], pc=ck[2], ready=prof, seed=7000 + k, isp_cfg=c,
                              kind="real"))
    # synthetic: every lane count x RAW8/10/12 x clock setup, random ISP configuration
    sizes = {8: [(16, 8), (34, 9), (98, 30)], 10: [(16, 8), (68, 50), (160, 40)], 12: [(18, 6), (66, 50), (322, 41)]}
    for lanes in (1, 2, 4):
        for bits in (8, 10, 12):
            for ci, ck in enumerate(CLOCKS):
                k += 1
                W, H = sizes[bits][(lanes + ci) % 3]
                prof = PROFILES[(lanes + bits + ci) % len(PROFILES)]
                fr = synth_frames(rng, W, H, bits, 2)
                c = isp_cfg(W, H, bits, phase=int(rng.integers(0, 4)), rng=rng)
                specs.append(dict(name=f"syn_{W}x{H}_r{bits}_l{lanes}_{ck[0]}_p{prof}", frames=fr, bits=bits,
                                  lanes=lanes, sync=ck[3], pb=ck[1], pc=ck[2], ready=prof, seed=8000 + k, isp_cfg=c,
                                  skew=int(rng.integers(0, 5)), ls_le=bool(rng.random() < 0.3), kind="synthetic",
                                  emb=emb_lines(8000 + k, 2)))
    # YUV422 8-bit (DT 0x1E, v2.2): ISP bypass, every lane count x clock setup, back-pressure, plus one
    # realistic frame (a real capture's YCbCr 4:2:2 from the ISP twin)
    ysz = [(16, 6), (40, 12), (98, 20)]
    for lanes in (1, 2, 4):
        for ci, ck in enumerate(CLOCKS):
            k += 1
            W, H = ysz[(lanes + ci) % 3]
            prof = PROFILES[(lanes + ci) % len(PROFILES)]
            specs.append(dict(name=f"yuv_{W}x{H}_l{lanes}_{ck[0]}_p{prof}", frames=yuv_frames(rng, W, H, 2), bits=16,
                              lanes=lanes, sync=ck[3], pb=ck[1], pc=ck[2], ready=prof, seed=8000 + k,
                              skew=int(rng.integers(0, 5)), ls_le=bool(rng.random() < 0.3), kind="yuv",
                              emb=emb_lines(8000 + k, 2)))
    for name, raw, cfg in real_frames():
        if raw.shape == (480, 640):
            k += 1
            specs.append(dict(name=f"yuvreal_{name[:24]}_l4_b100_c74_p70", frames=[yuv_from_real(raw, cfg)], bits=16,
                              lanes=4, sync=0, pb=10000, pc=13468, ready=70, seed=8000 + k, kind="yuv"))
            break
    # lane_ce strobe (v2.5, found by csi2_coverage: never exercised before): a word every 2nd clock as with
    # the ECP5 IDDRX2F 1:4 front end ("alt"), and random gaps; every lane count, RAW10 / RAW12 / YUV422
    for lanes in (1, 2, 4):
        for mode, bits in (("alt", 10), (0.3, 12), (0.5, 16)):
            k += 1
            W, H = (32, 10) if bits != 16 else (24, 8)
            ck = CLOCKS[(lanes + k) % 3]
            specs.append(dict(name=f"ce_{mode}_r{bits}_l{lanes}_{ck[0]}", frames=synth_frames(rng, W, H, bits, 2),
                              bits=bits, lanes=lanes, sync=ck[3], pb=ck[1], pc=ck[2], ready=90, seed=8000 + k,
                              ce_gap=mode, skew=int(rng.integers(0, 4)), kind="ce",
                              isp_cfg=None if bits == 16 else isp_cfg(W, H, bits)))
    return specs


ERR_KINDS = ["hdr1", "hdr2", "payload", "dt", "wc", "trunc", "vc"]


def error_spec(seed):
    rng = np.random.default_rng(100000 + seed)
    bits = int(rng.choice([8, 10, 12]))
    if seed % 4 == 3:
        bits = 16                                         # YUV422 8-bit (v2.2)
    lanes = int(rng.choice([1, 2, 4]))
    W = {8: 12, 10: 16, 12: 14, 16: 12}[bits] + 4 * int(rng.integers(0, 3))
    H = int(rng.integers(3, 7))
    ck = CLOCKS[seed % len(CLOCKS)]
    fr = synth_frames(rng, W, H, bits, 3)
    emb = emb_lines(seed, 3, per_frame=seed % 3)          # 0, 1 or 2 embedded lines in every frame
    n_per = len(C.frame_packets(fr[0], bits, emb=emb[0]))
    errors, trunc = {}, {}
    for _ in range(int(rng.integers(1, 5))):
        i = int(rng.integers(0, 2 * n_per))              # first two frames only; the last frame is clean
        kind = ERR_KINDS[int(rng.integers(0, len(ERR_KINDS)))]
        is_line = 0 < (i % n_per) < n_per - 1             # long packet: embedded data or pixel line
        is_emb = 0 < (i % n_per) <= len(emb[0])
        if kind in ("payload", "dt", "wc") and not is_line:
            kind = "hdr1"
        if kind == "trunc":
            pay = len(emb[i // n_per][(i % n_per) - 1]) if is_emb else C.bytes_per_line(W, bits)
            pk_len = 4 + (pay + 2 if is_line else 0)
            trunc[i] = int(rng.integers(0, max(1, (pk_len + lanes - 1) // lanes)))
            continue
        if i in errors or i in trunc:
            continue
        errors[i] = kind
    c = isp_cfg(W, H, 12 if bits == 16 else bits)
    return dict(name=f"err_{seed:04d}", frames=fr, bits=bits, lanes=lanes, sync=ck[3], pb=ck[1], pc=ck[2],
                ready=int(rng.choice([0, 90, 70])), seed=seed, errors=errors, truncate=trunc, isp_cfg=c,
                check_isp="last", kind="errors", emb=emb)


def vcx_specs(n_err=1000):
    """v2.6 VCX mode (UNVERIFIED D24 / D25 ECC columns).  15 e2e runs (1/2/4 lanes x 5 clock setups,
    RAW8/10/12 + YUV422, back-pressure): two interleaved streams on different 4-bit VCs, differing only
    in VCX in 2 of 3 runs; 4 runs with a sender that uses the opposite column assignment; n_err error seeds
    (the v2.0 campaign with a 4-bit VC, 32 protected header bits, 'vc' errors that differ only in VCX)."""
    rng = np.random.default_rng(26000)
    specs = []
    for n, (lanes, ck) in enumerate((l, c) for l in (1, 2, 4) for c in CLOCKS):
        bits = (10, 12, 8, 16)[n % 4]
        W, H = 32, 10
        vc = (n + 1) % 16
        specs.append(dict(name=f"vcx_vc{vc}_r{bits}_l{lanes}_{ck[0]}", frames=synth_frames(rng, W, H, bits, 2), bits=bits,
                          lanes=lanes, sync=ck[3], pb=ck[1], pc=ck[2], ready=PROFILES[n % len(PROFILES)], seed=26000 + n,
                          vc=vc, vcx=True, other_vc=(vc ^ (4 * (1 + (n // 3) % 3))) if n % 3 else (vc + 1) % 16,
                          skew=int(rng.integers(0, 5)), emb=emb_lines(26000 + n, 2), kind="vcx",
                          isp_cfg=isp_cfg(W, H, 12 if bits == 16 else bits, phase=n % 4, rng=rng)))
    for vc in (1, 5, 9, 13):                              # VCX 0, 1, 2, 3
        specs.append(dict(name=f"vcxswap_vc{vc}", frames=synth_frames(rng, 32, 6, 10, 2), bits=10, lanes=2, sync=0,
                          pb=10000, pc=13468, ready=0, seed=26100 + vc, vc=vc, vcx=True, swap_cols=True, kind="vcxswap",
                          isp_cfg=isp_cfg(32, 6, 10), check_isp=vc in (1, 13)))
    for s in range(n_err):
        sp = error_spec(s)
        sp.update(name=f"errx_{s:04d}", vcx=True, vc=(5 * s + 3) % 16)
        specs.append(sp)
    return specs


# receiver-level mutants of rtl/csi2_packet.sv: (name, old, new, specs, minimum failing runs)
VCX_MUTANTS = [
    ("filter_ignores_vcx", "(!cfg_vcx || vxb == cfg_vc[3:2])", "1'b1",
     lambda: [s for s in vcx_specs(0) if s["kind"] == "vcx"], 10),
    # the default mode wrongly uses the 26-bit ECC: visible only if ECC byte bits [7:6] are non-zero
    ("default_uses_26bit_ecc", ".vcx_en(cfg_vcx)", ".vcx_en(1'b1)", lambda: [error_spec(s) for s in range(60)], 1),
]


def vcx_mutants(jobs):
    """Each mutant is built from a copy of rtl/ and must make some of its runs fail."""
    global OUT
    import shutil
    keep, res = OUT, {}
    try:
        for name, old, new, mk, need in VCX_MUTANTS:
            OUT = os.path.join(keep, "mut_" + name)
            rtl = os.path.join(OUT, "rtl")
            shutil.copytree(os.path.join(ROOT, "rtl"), rtl, dirs_exist_ok=True)
            src = open(os.path.join(rtl, "csi2_packet.sv")).read()
            assert old in src, (name, old)
            with open(os.path.join(rtl, "csi2_packet.sv"), "w") as f:
                f.write(src.replace(old, new))
            subprocess.run(["bash", os.path.join(ROOT, "tb", "csi2", "build.sh"), OUT], check=True,
                           stdout=subprocess.DEVNULL, env=dict(os.environ, CSI2_RTL=rtl))
            specs = mk()
            with Pool(jobs) as pool:
                recs = list(pool.imap_unordered(_run, specs))
            nf = sum(not r["passed"] for r in recs)
            res[name] = dict(runs=len(recs), failing=nf, killed=nf >= need)
            print(f"[vcx] mutant {name}: {nf}/{len(recs)} runs fail")
    finally:
        OUT = keep
    return res


def vcx_gate(jobs):
    specs = vcx_specs()
    t0 = time.time()
    with Pool(jobs) as pool:
        recs = list(pool.imap_unordered(_run, specs, chunksize=4))
    bad = [r for r in recs if not r["passed"]]
    for r in bad[:20]:
        print("[FAIL]", r["name"], r.get("problems"))
    ok_ = {r["name"]: r for r in recs if r["passed"]}
    e2e = [r for n, r in ok_.items() if n.startswith("vcx_")]
    err = [r for n, r in ok_.items() if n.startswith("errx_")]
    # opposite column assignment at the sender: accepted for VCX 0 / 3, everything dropped for VCX 1 / 2
    swap = {vc: ok_.get(f"vcxswap_vc{vc}", {}) for vc in (1, 5, 9, 13)}
    npk = 2 * (6 + 2)
    swap_ok = all(swap[v].get("rx_beats") == 2 * 32 * 6 and swap[v]["counters"]["ecc_bad"] == 0 for v in (1, 13)) and \
        all(swap[v].get("rx_beats") == 0 and swap[v]["counters"]["ecc_bad"] == npk for v in (5, 9))
    skipped = sum(r["counters"]["vc_skip"] for r in e2e)
    met = dict(wire_format_verified=False, e2e_runs=len(e2e), error_seeds=len(err), runs=len(recs), failed=[
        (r["name"], r.get("problems")) for r in bad[:10]], lanes=sorted({r["lanes"] for r in e2e}),
        clock_setups=len({(r["pb"], r["pc"], r["sync"]) for r in e2e}), raw_bits=sorted({r["bits"] for r in e2e}),
        ready_profiles=sorted({r["ready"] for r in e2e}), other_vc_packets_skipped=skipped, swapped_sender_ok=swap_ok,
        timeouts=sum(1 for r in recs if any("watchdog" in p for p in r.get("problems", []))),
        wall_s=round(time.time() - t0, 1))
    met["mutants"] = vcx_mutants(jobs)
    killed = sum(m["killed"] for m in met["mutants"].values())
    passed = not bad and len(e2e) == 15 and len(err) == 1000 and met["lanes"] == [1, 2, 4] and \
        met["clock_setups"] == 5 and skipped > 0 and swap_ok and killed == len(VCX_MUTANTS)
    write_gate("csi2_vcx", passed, met,
               f"VCX mode as built (D24 / D25 ECC columns INFERRED, wire format NOT VERIFIED against the CSI-2 "
               f"specification): {len(e2e)}/15 e2e runs with two interleaved 4-bit VCs bit-exact (lanes {met['lanes']}, "
               f"{met['clock_setups']} clock setups, {skipped} foreign packets skipped), {len(err)}/1000 error seeds == "
               f"reference, {met['timeouts']} hangs; sender with the opposite column assignment: VCX 0 / 3 received, "
               f"VCX 1 / 2 all counted in ECC_BAD: {swap_ok}; {killed}/{len(VCX_MUTANTS)} receiver mutants killed")
    return 0 if passed else 1


def _run(spec):
    try:
        return run_case(spec)
    except Exception as ex:      # a harness / model crash is a failure, not a hang
        return dict(name=spec["name"], passed=False, problems=[f"exception: {ex!r}"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--e2e", action="store_true")
    ap.add_argument("--errors", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--cdc", type=int, default=0)
    ap.add_argument("--fifo", action="store_true")
    ap.add_argument("--vcx", action="store_true", help="v2.6 VCX mode (UNVERIFIED format), gate csi2_vcx")
    ap.add_argument("--cov", action="store_true", help="line coverage of the receiver RTL (gate csi2_coverage)")
    a = ap.parse_args()
    if a.cov:
        return csi2_coverage(a.jobs, a.no_build)
    if not a.no_build:
        subprocess.run(["bash", os.path.join(ROOT, "tb", "csi2", "build.sh")], check=True, stdout=subprocess.DEVNULL)
    rc = 0
    if a.smoke:
        rng = np.random.default_rng(1)
        for lanes in (1, 2, 4):
            for bits in (10, 12, 8):
                r = run_case(dict(name=f"smoke_l{lanes}_r{bits}", frames=synth_frames(rng, 16, 8, bits, 2), bits=bits,
                                  lanes=lanes, sync=0, pb=10000, pc=13468, ready=0, seed=lanes * 10 + bits))
                print(r["name"], r["passed"], r.get("problems"), r.get("wall_s"))
    if a.e2e:
        specs = e2e_specs()
        t0 = time.time()
        with Pool(a.jobs) as pool:
            recs = list(pool.imap_unordered(_run, specs))
        recs.sort(key=lambda r: r["name"])
        for r in recs:
            print(f"[{'PASS' if r['passed'] else 'FAIL'}] {r['name']:<56} {r.get('wall_s', '')}  {r.get('problems', '')}")
        ok = [r for r in recs if r["passed"]]
        real = [r for r in ok if r["name"].startswith("real_")]
        met = dict(runs=len(recs), passed=len(ok), frames=sum(r.get("frames", 0) for r in ok),
                   pixels=sum(r.get("pixels", 0) for r in ok), real_runs=len(real),
                   lanes=sorted({r["lanes"] for r in ok}), raw_bits=sorted({r["bits"] for r in ok}),
                   clock_setups=sorted({f"{r['pb']}/{r['pc']}/sync{r['sync']}" for r in ok}),
                   ready_profiles=sorted({r["ready"] for r in ok}), seeds=len({r["seed"] for r in ok}),
                   bit_phases=sorted({p for r in ok for p in r.get("phases", [])}),
                   failed=[(r["name"], r.get("problems")) for r in recs if not r["passed"]][:10],
                   emb_lines=sum(r.get("emb_lines", 0) for r in ok), emb_runs=sum(1 for r in ok if r.get("emb_lines")),
                   emb_captures_checked=sum(1 for r in ok if r.get("emb_captures")),
                   wall_s=round(time.time() - t0, 1))
        yv = [r for r in ok if r["name"].startswith("yuv")]     # the YUV422 set (ce_* runs are counted below)
        ce = [r for r in ok if r["name"].startswith("ce_")]
        met.update(ce_runs=len(ce), ce_runs_total=sum(1 for r in recs if r["name"].startswith("ce_")),
                   ce_lanes=sorted({r["lanes"] for r in ce}))
        met.update(yuv_runs=len(yv), yuv_runs_total=sum(1 for r in recs if r["name"].startswith("yuv")),
                   yuv_pixels=sum(r.get("pixels", 0) for r in yv), yuv_bytes=2 * sum(r.get("pixels", 0) for r in yv),
                   yuv_lanes=sorted({r["lanes"] for r in yv}),
                   yuv_clock_setups=len({f"{r['pb']}/{r['pc']}/sync{r['sync']}" for r in yv}),
                   yuv_ready_profiles=sorted({r["ready"] for r in yv}),
                   yuv_real=sum(1 for r in yv if r["name"].startswith("yuvreal")))
        passed = (met["passed"] == met["runs"] and met["lanes"] == [1, 2, 4] and {10, 12} <= set(met["raw_bits"])
                  and len(met["clock_setups"]) >= 3 and met["seeds"] >= 5 and met["frames"] >= 8
                  and met["emb_runs"] >= 10
                  and met["yuv_runs"] == met["yuv_runs_total"] >= 15 and met["yuv_lanes"] == [1, 2, 4]
                  and met["yuv_clock_setups"] >= 3 and len(met["yuv_ready_profiles"]) >= 2
                  and met["ce_runs"] == met["ce_runs_total"] >= 9 and met["ce_lanes"] == [1, 2, 4])
        write_gate("csi2_e2e", passed, met,
                   f"sensor bytes -> TX model -> RTL CSI-2 RX -> ISP == RAW -> ISP on {met['passed']}/{met['runs']} runs "
                   f"({met['frames']} frames, {met['pixels']} px, {met['real_runs']} on real 12-bit captures); lanes "
                   f"{met['lanes']}, RAW{met['raw_bits']}, {len(met['clock_setups'])} clock setups, bit phases "
                   f"{met['bit_phases']}, ISP back-pressure {met['ready_profiles']}; {met['emb_lines']} embedded-data "
                   f"lines (DT 0x12) mixed into {met['emb_runs']} runs, CSR window == reference; YUV422 8-bit (ISP bypass): "
                   f"{met['yuv_runs']} runs, {met['yuv_bytes']} bytes byte-exact (lanes {met['yuv_lanes']}, "
                   f"{met['yuv_clock_setups']} clock setups, back-pressure {met['yuv_ready_profiles']}, "
                   f"{met['yuv_real']} realistic 640x480 frame); lane_ce strobe (1:4 PHY gearing / random gaps): "
                   f"{met['ce_runs']} runs; every run also checks CSR read-back and STATUS write-1-to-clear")
        with open(os.path.join(ROOT, "reports", "csi2_e2e.json"), "w") as f:
            json.dump(recs, f, indent=1, default=str)
        rc |= 0 if passed else 1
    if a.errors:
        specs = [error_spec(s) for s in range(a.errors)]
        t0 = time.time()
        with Pool(a.jobs) as pool:
            recs = list(pool.imap_unordered(_run, specs, chunksize=4))
        bad = [r for r in recs if not r["passed"]]
        for r in bad[:20]:
            print("[FAIL]", r["name"], r.get("problems"))
        tot = {}
        kinds = {}
        for r in recs:
            for n, v in r.get("counters", {}).items():
                tot[n] = tot.get(n, 0) + v
            for kd in r.get("errors", []):
                kinds[kd] = kinds.get(kd, 0) + 1
            kinds["trunc"] = kinds.get("trunc", 0) + r.get("truncated", 0)
        emb_err = 0
        for sp in specs:
            n_per = len(C.frame_packets(sp["frames"][0], sp["bits"], emb=sp["emb"][0]))
            ne = len(sp["emb"][0])
            emb_err += sum(1 for i in list(sp["errors"]) + list(sp["truncate"]) if 0 < i % n_per <= ne)
        met = dict(seeds=len(recs), passed=len(recs) - len(bad), injected=kinds, expected_counters_total=tot,
                   emb_lines=sum(r.get("emb_lines", 0) for r in recs if r["passed"]),
                   errors_in_emb_packets=emb_err,
                   emb_captures_checked=sum(1 for r in recs if r["passed"] and r.get("emb_captures")),
                   timeouts=sum(1 for r in recs if any("watchdog" in p for p in r.get("problems", []))),
                   recovery_checked=sum(1 for r in recs if r.get("isp_ok")), failed=[(r["name"], r.get("problems"))
                                                                                     for r in bad[:10]],
                   wall_s=round(time.time() - t0, 1))
        passed = not bad and len(recs) >= 1000 and (len(recs) < 1000 or met["errors_in_emb_packets"] >= 100)
        write_gate("csi2_errors", passed, met,
                   f"error injection: {met['passed']}/{met['seeds']} seeds; receiver stream, counters and embedded-data "
                   f"window == reference, 0 watchdog timeouts, last clean frame through the ISP bit-exact on "
                   f"{met['recovery_checked']}; injected {kinds}; {met['emb_lines']} embedded-data lines, "
                   f"{met['errors_in_emb_packets']} of the errors hit them")
        rc |= 0 if passed else 1
    if a.cdc:
        rng = np.random.default_rng(424242)
        specs = []
        for i in range(a.cdc):
            bits = int(rng.choice([8, 10, 12]))
            lanes = int(rng.choice([1, 2, 4]))
            W = {8: 24, 10: 32, 12: 30}[bits]
            pb = int(rng.integers(5000, 25001))           # byte clock 40..200 MHz
            pc = int(rng.integers(8000, 20001))           # ISP clock 50..125 MHz
            specs.append(dict(name=f"cdc_{i:03d}", frames=synth_frames(rng, W, 6, bits, 2), bits=bits, lanes=lanes,
                              sync=0, pb=pb, pc=pc, ready=int(rng.choice([0, 90, 60])), seed=50000 + i,
                              isp_cfg=isp_cfg(W, 6, bits), check_isp=True, kind="cdc", emb=emb_lines(50000 + i, 2)))
        with Pool(a.jobs) as pool:
            recs = list(pool.imap_unordered(_run, specs))
        bad = [r for r in recs if not r["passed"]]
        for r in bad[:10]:
            print("[FAIL]", r["name"], r.get("problems"))
        ratios = sorted(r["pc"] / r["pb"] for r in recs)
        met = dict(runs=len(recs), passed=len(recs) - len(bad), ratio_byte_over_isp_min=round(ratios[0], 3),
                   ratio_byte_over_isp_max=round(ratios[-1], 3), failed=[(r["name"], r.get("problems")) for r in bad[:5]])
        ok = not bad and len(recs) >= 50 and ratios[0] < 0.6 and ratios[-1] > 1.6
        write_gate("csi2_cdc", ok, met,
                   f"dual-clock simulation: {met['passed']}/{met['runs']} runs with random byte_clk / ISP clk periods "
                   f"(f_byte / f_isp {met['ratio_byte_over_isp_min']}..{met['ratio_byte_over_isp_max']}), receiver stream "
                   f"== reference and ISP output == twin(RAW); FIFO properties proven in csi2_formal")
        rc |= 0 if ok else 1
    if a.fifo:
        rc |= fifo_sizing(a.jobs)
    if a.vcx:
        rc |= vcx_gate(a.jobs)
    return rc


COV_TARGET = 95.0
COV_FILES = ("rtl/csi2_", "rtl/camera_isp_csi2_top.sv")


def csi2_coverage(jobs, no_build=False):
    """Gate csi2_coverage (v2.5): Verilator line coverage of the receiver RTL (rtl/csi2_*.sv and
    rtl/camera_isp_csi2_top.sv) over the e2e specs (1/2/4 lanes, RAW8/10/12, YUV422, embedded data,
    lane_ce, 5 clock setups incl. the single-clock build), the 1000 error-injection seeds, one
    FIFO-overflow run and the VCX mode (v2.6: 19 e2e runs + 100 error seeds), on a
    --coverage-line build.  Same point model and exclusions as the ISP gate (tb/verilator/coverage.py):
    v_line / v_branch points, `ifndef SYNTHESIS / `ifdef FORMAL code excluded, a point counts as hit if
    any instance hits it.  Writes reports/coverage/csi2_line_coverage.{json,txt}."""
    global COV
    import collections
    sys.path.insert(0, os.path.join(ROOT, "tb", "verilator"))
    import coverage as CV
    COV = True
    if not no_build:
        subprocess.run(["bash", os.path.join(ROOT, "tb", "csi2", "build.sh"), OUT, "--coverage-line"], check=True,
                       stdout=subprocess.DEVNULL)
    specs = e2e_specs() + [error_spec(s) for s in range(1000)] + vcx_specs(100)
    # one FIFO-overflow run (sticky STATUS[0], write-1-to-clear), as in the csi2_fifo gate
    rng = np.random.default_rng(7)
    specs.append(dict(name="fifo_ovf_w1c", frames=synth_frames(rng, 640, 8, 10, 1), bits=10, lanes=4, sync=0,
                      pb=10000, pc=13468, ready=0, seed=7, line_gap_fixed=4, allow_ovf=True,
                      isp_cfg=isp_cfg(640, 8, 10), check_isp=False, kind="fifo"))
    for sp in specs:
        sp["name"] = "cov_" + sp["name"]
    t0 = time.time()
    with Pool(jobs) as pool:
        recs = list(pool.imap_unordered(_run, specs, chunksize=2))
    bad = [r for r in recs if not r["passed"]]
    for r in bad[:10]:
        print("[FAIL]", r["name"], r.get("problems"))
    dats = sorted(os.path.join(OUT, "runs", sp["name"], "coverage.dat") for sp in specs)
    dats = [d for d in dats if os.path.exists(d)]
    merged = os.path.join(OUT, "coverage_merged.dat")
    # verilator_coverage merges in chunks (the argument list of 1068 files is long)
    part = []
    for i in range(0, len(dats), 200):
        p = os.path.join(OUT, f"coverage_part{i // 200}.dat")
        subprocess.call(["verilator_coverage", "--write", p] + dats[i:i + 200], stdout=subprocess.DEVNULL)
        part.append(p)
    subprocess.call(["verilator_coverage", "--write", merged] + part, stdout=subprocess.DEVNULL)
    outd = os.path.join(ROOT, "reports", "coverage")
    os.makedirs(outd, exist_ok=True)
    subprocess.call(["verilator_coverage", "--annotate", os.path.join(outd, "annotated_csi2"), "--annotate-min", "1",
                     merged], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    agg = collections.defaultdict(int)
    for (f, l, n, page, o, h), c in CV.parse(merged).items():
        agg[(f, l, n, page.split("/")[0], o)] += c
    exc, per, holes = {}, collections.defaultdict(lambda: [0, 0]), collections.defaultdict(list)
    for (f, l, n, page, o), c in sorted(agg.items()):
        rel = os.path.relpath(f, ROOT)
        if not rel.startswith(COV_FILES):
            continue
        if rel not in exc:
            exc[rel] = CV.excluded_lines(f)
        if l in exc[rel]:
            continue
        per[rel][1] += 1
        if c > 0:
            per[rel][0] += 1
        else:
            holes[rel].append(f"{l}:{o}")
    hit = sum(v[0] for v in per.values())
    tot = sum(v[1] for v in per.values())
    pct = 100.0 * hit / max(tot, 1)
    files = {k: dict(hit=v[0], total=v[1], pct=round(100.0 * v[0] / max(v[1], 1), 2), holes=holes[k])
             for k, v in sorted(per.items())}
    with open(os.path.join(outd, "csi2_line_coverage.json"), "w") as fp:
        json.dump(dict(pct=round(pct, 2), hit=hit, total=tot, runs=len(dats), files=files), fp, indent=1)
    lines = [f"CSI-2 receiver line coverage: {hit}/{tot} points = {pct:.2f} % over {len(dats)} runs"]
    for k, v in files.items():
        lines.append(f"  {k:<30} {v['hit']:>4}/{v['total']:<4} {v['pct']:6.2f} %  holes: {' '.join(v['holes'][:16])}")
    txt = "\n".join(lines)
    print(txt)
    with open(os.path.join(outd, "csi2_line_coverage.txt"), "w") as fp:
        fp.write(txt + "\n")
    ok = pct >= COV_TARGET and not bad and len(dats) == len(specs)
    write_gate("csi2_coverage", ok, dict(pct=round(pct, 2), hit=hit, total=tot, target=COV_TARGET, runs=len(dats),
                                         runs_failed=len(bad), per_file={k: v["pct"] for k, v in files.items()},
                                         holes={k: v["holes"] for k, v in files.items() if v["holes"]},
                                         wall_s=round(time.time() - t0, 1)),
               f"{pct:.2f} % of the CSI-2 receiver's line-coverage points ({hit}/{tot}, target {COV_TARGET} %) over "
               f"{len(dats)} runs (e2e + 1000 error seeds + FIFO overflow + 119 VCX-mode runs, all passing: {not bad})")
    return 0 if ok else 1


def fifo_sizing(jobs):
    """Measured FIFO requirement: RAW10, 4 lanes, byte clock 100 MHz, ISP 74.25 MHz, ISP always ready.
    Sweep the sensor line blanking and record FIFO overflows; compare with the model
      backlog per line d = W - T_line / T_isp  (pixels the ISP falls behind each line)
      overflow iff the backlog accumulated over the frame exceeds the FIFO (2048 px) plus the ISP's
      line-buffer slack."""
    pb, pc = 10000, 13468
    rng = np.random.default_rng(99)
    specs = []
    for W in (640, 1920):
        H = 12
        burst = (C.bytes_per_line(W, 10) + 6) / 4 + 12           # byte clocks per line burst (approx.)
        need = W * pc / pb - burst                               # line gap at which the ISP keeps up exactly
        for f in (0.0, 0.25, 0.5, 0.7, 0.85, 1.0, 1.1, 1.3):
            g = max(4, int(need * f))
            specs.append(dict(name=f"fifo_W{W}_g{g}", frames=synth_frames(rng, W, H, 10, 1), bits=10, lanes=4, sync=0,
                              pb=pb, pc=pc, ready=0, seed=int(W + g), line_gap_fixed=g, allow_ovf=True,
                              isp_cfg=isp_cfg(W, H, 10), check_isp=False, kind="fifo", f=f, need=need, burst=burst))
    with Pool(jobs) as pool:
        recs = list(pool.imap_unordered(_run, specs))
    recs.sort(key=lambda r: (r.get("W", 0), r.get("line_gap", 0)))
    rows = []
    for r, s in zip(recs, sorted(specs, key=lambda s: (s["frames"][0].shape[1], s["line_gap_fixed"]))):
        Wd = r.get("W")
        T_line = (s["burst"] + r.get("line_gap", 0)) * pb          # ps
        d = Wd - T_line / pc                                        # px behind per line
        rows.append(dict(W=Wd, line_gap_byte_clk=r.get("line_gap"), line_period_us=round(T_line / 1e6, 2),
                         isp_needs_us=round(Wd * pc / 1e6, 2), backlog_px_per_line=round(d, 1),
                         predicted_backlog_frame_px=round(max(0, d) * 12, 0), fifo_ovf=r.get("fifo_ovf", 0),
                         passed=r["passed"], problems=r.get("problems", [])))
    for x in rows:
        print(x)
    ok = all(x["passed"] for x in rows)
    # the model must separate the two outcomes: no overflow when the predicted backlog fits
    fits = [x for x in rows if x["predicted_backlog_frame_px"] <= 1500]
    over = [x for x in rows if x["predicted_backlog_frame_px"] >= 3000]
    ok &= all(x["fifo_ovf"] == 0 for x in fits) and all(x["fifo_ovf"] > 0 for x in over)
    write_gate("csi2_fifo", ok, dict(rows=rows, fifo_pixels=2048, clocks="byte 100 MHz, ISP 74.25 MHz",
                                     format="RAW10, 4 lanes, ISP always ready, 12 lines"),
               f"FIFO sizing measured: {sum(1 for x in rows if x['fifo_ovf'] == 0)}/{len(rows)} blanking settings without "
               f"overflow; overflow exactly where the backlog model predicts more than the 2048-px FIFO "
               f"({len(fits)} fit / {len(over)} overflow cases agree); no hang, sticky STATUS set on overflow")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
