"""Compiler back end: memory planner + descriptor / weight / parameter emitters (docs/spec.md).

Input: integer layer dicts (from compiler.tflite_parser or synthetic random layers).
Output: Program(desc words, wsram words, psram words, per-layer geometry) and a
program directory for the Verilator harness.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

import numpy as np

WSRAM_DEPTH = 4096
# COLS (design-space sweep): output-channel lanes of the MAC array = PPU lanes = N-tile width.
# A WSRAM word holds one weight row of a tile (COLS bytes); PSRAM holds COLS entries per N-tile.
# Must match the RTL build (-DNPU_COLS); default 8 = the delivered configuration.
COLS = int(os.environ.get("NPU_COLS", "8"))
assert COLS in (4, 8, 16), f"NPU_COLS must be 4, 8 or 16 (got {COLS})"
PSRAM_DEPTH = 128
DESC_DEPTH = 16
ASRAM_DEPTH = 2048
ACC_DEPTH = 1024
OPC = {"CONV": 0, "POOL": 1, "FC": 2, "DW": 3, "ADD": 4, "PW": 0}   # PW = CONV in 1x1 mode (bit 10)
DST = {"A": 0, "B": 1, "RESULT": 2}


class CompileError(Exception):
    pass


def _req(c, msg):
    if not c:
        raise CompileError(msg)


def cg(c):
    return (c + 7) // 8


def ntiles(cout, cols=None):
    """number of N-tiles (COLS output channels each)"""
    cols = COLS if cols is None else cols
    return (int(cout) + cols - 1) // cols


@dataclass
class Program:
    descs: list = field(default_factory=list)       # python ints, 128 b
    wsram: list = field(default_factory=list)       # python ints, COLS*8 b
    psram: list = field(default_factory=list)       # python ints, 68 b
    geo: list = field(default_factory=list)         # per-layer dicts (decoded fields + geometry)


def out_geom(d):
    if d["op"] == "CONV":
        return (d["H"], d["W"]) if d["pad"] else (d["H"] - 2, d["W"] - 2)
    if d["op"] == "POOL":
        return d["H"] // 2, d["W"] // 2
    if d["op"] in ("ADD", "PW"):
        return d["H"], d["W"]
    if d["op"] == "DW":
        return (d["H"], d["W"]) if d["pad"] else (d["H"] - 2, d["W"] - 2)
    return 1, 1


def pack_desc(d):
    d = {k: (int(v) if not isinstance(v, str) else v) for k, v in d.items()}
    v = 0
    v |= OPC[d["op"]] & 0xF
    v |= (d["pad"] & 1) << 4
    v |= (d["relu"] & 1) << 5
    v |= (d["src_bank"] & 1) << 6
    v |= (DST[d["dst"]] & 3) << 7
    v |= (d["round_mode"] & 1) << 9
    v |= (d.get("packed", 0) & 1) << 10
    v |= (d["H"] & 0xFF) << 16
    v |= (d["W"] & 0xFF) << 24
    v |= (d["Cin"] & 0xFFF) << 32
    v |= (d["Cout"] & 0xFFF) << 44
    v |= (d["zp_out"] & 0xFF) << 56
    v |= (d["act_min"] & 0xFF) << 64
    v |= (d["w_base"] & 0xFFF) << 72
    v |= (d["p_base"] & 0x7F) << 84
    v |= (d["n_classes"] & 0x1F) << 92
    v |= (d.get("src_off", 0) & 0x7FF) << 97          # v1.4 base-address offsets
    v |= (d.get("dst_off", 0) & 0x7FF) << 108
    v |= (d.get("src2_bank", 0) & 1) << 119
    if d["op"] == "ADD":
        assert d["w_base"] == d.get("src2_off", 0)
    return v


def unpack_desc(v):
    s8 = lambda x: x - 256 if x >= 128 else x  # noqa: E731
    op = {0: "CONV", 1: "POOL", 2: "FC", 3: "DW", 4: "ADD"}[v & 0xF]
    return dict(op=op, pad=(v >> 4) & 1, relu=(v >> 5) & 1, src_bank=(v >> 6) & 1,
                dst={0: "A", 1: "B", 2: "RESULT"}[(v >> 7) & 3], round_mode=(v >> 9) & 1,
                packed=(v >> 10) & 1,
                H=(v >> 16) & 0xFF, W=(v >> 24) & 0xFF, Cin=(v >> 32) & 0xFFF, Cout=(v >> 44) & 0xFFF,
                zp_out=s8((v >> 56) & 0xFF), act_min=s8((v >> 64) & 0xFF), w_base=(v >> 72) & 0xFFF,
                p_base=(v >> 84) & 0x7F, n_classes=(v >> 92) & 0x1F,
                src_off=(v >> 97) & 0x7FF, dst_off=(v >> 108) & 0x7FF, src2_bank=(v >> 119) & 1,
                src2_off=(v >> 72) & 0x7FF)


PACK_W_MAX = 64   # image loader line buffers: 2 x 64 bytes


def can_pack_taps(L, li, H, W, C, bank):
    """conv1 tap packing (descriptor bit 10): first CONV layer, Cin = 1, input in bank A,
    W <= 64 (loader line buffer) and 2*Ho*Wo <= ASRAM depth."""
    if li != 0 or L["op"] != "CONV" or C != 1 or bank != 0 or W > PACK_W_MAX:
        return False
    pad = int(L.get("pad", 0))
    Ho, Wo = (H, W) if pad else (H - 2, W - 2)
    return Ho >= 1 and Wo >= 1 and 2 * Ho * Wo <= ASRAM_DEPTH


def pack_taps_image(img, pad):
    """(H, W) u8 image -> (Ho*Wo*2, 8) words written by the loader in packed-tap mode:
    word 2m lanes 0..7 = taps 0..7, word 2m+1 lane 0 = tap 8 (t = ky*3+kx), zero padding."""
    a = np.asarray(img, np.int64)
    H, W = a.shape
    p = 1 if pad else 0
    ap = np.pad(a, 1) if p else a
    Ho, Wo = (H, W) if p else (H - 2, W - 2)
    out = np.zeros((Ho * Wo * 2, 8), np.int64)
    taps = np.stack([ap[ky:ky + Ho, kx:kx + Wo] for ky in range(3) for kx in range(3)], -1).reshape(-1, 9)
    out[0::2, :] = taps[:, :8]
    out[1::2, 0] = taps[:, 8]
    return out


def weight_tiles(L, fc_src=None, packed=False):
    """Return list of COLS-byte words for a CONV/FC layer, in (nt, kt, r) order.
    packed: CONV with Cin = 1 repacked as a 1x1 layer with Cin = 9 (tap t = ky*3+kx -> lane t)."""
    w = np.asarray(L["w"], np.int64)
    Cout = w.shape[0]
    NT = ntiles(Cout)
    C8 = COLS
    words = []
    if L["op"] == "DW":
        # diagonal tiles: tile (nt, kt = ky*3+kx), word r, byte c = w[nt*8+c][ky][kx] if r == c
        _req(C8 == 8, "DEPTHWISE needs COLS = 8 (diagonal 8x8 tiles)")
        wp = np.zeros((NT * 8, 3, 3), np.int64)
        wp[:Cout] = w
        for nt in range(NT):
            for ky in range(3):
                for kx in range(3):
                    for r in range(8):
                        words.append(_pack8([wp[nt * 8 + c, ky, kx] if c == r else 0 for c in range(8)]))
        return words
    if L["op"] == "PW":
        # 1x1: FC-style tiles, kt = input channel group, word r = input lane
        Cin = w.shape[1]
        wp = np.zeros((NT * C8, cg(Cin) * 8), np.int64)
        wp[:Cout, :Cin] = w
        for nt in range(NT):
            for kt in range(cg(Cin)):
                for r in range(8):
                    words.append(_pack8(wp[nt * C8:nt * C8 + C8, kt * 8 + r]))
        return words
    if packed:
        wp = np.zeros((NT * C8, 16), np.int64)
        wp[:Cout, :9] = w.reshape(Cout, 9)
        for nt in range(NT):
            for kt in range(2):
                for r in range(8):
                    words.append(_pack8(wp[nt * C8:nt * C8 + C8, kt * 8 + r]))
    elif L["op"] == "CONV":
        Cin = w.shape[3]
        CGi = cg(Cin)
        wp = np.zeros((NT * C8, 3, 3, CGi * 8), np.int64)
        wp[:Cout, :, :, :Cin] = w
        for nt in range(NT):
            for ky in range(3):
                for kx in range(3):
                    for g in range(CGi):
                        for r in range(8):
                            words.append(_pack8(wp[nt * C8:nt * C8 + C8, ky, kx, g * 8 + r]))
    else:
        K = w.shape[1]
        if fc_src is not None:  # flattened HWC with C not a multiple of 8 -> padded lane layout
            sH, sW, sC = fc_src
            sCG = cg(sC)
            Kp = sH * sW * sCG * 8
            wp = np.zeros((NT * C8, Kp), np.int64)
            for p in range(sH * sW):
                for c in range(sC):
                    wp[:Cout, p * sCG * 8 + c] = w[:, p * sC + c]
        else:
            Kp = cg(K) * 8
            wp = np.zeros((NT * C8, Kp), np.int64)
            wp[:Cout, :K] = w
        KT = Kp // 8
        for nt in range(NT):
            for kt in range(KT):
                for r in range(8):
                    words.append(_pack8(wp[nt * C8:nt * C8 + C8, kt * 8 + r]))
    return words


def _pack8(vals):
    v = 0
    for c, x in enumerate(vals):
        x = int(x)
        _req(-127 <= x <= 127, "weight out of [-127,127]")
        v |= (x & 0xFF) << (8 * c)
    return v


def pack_param(bias, M, rs):
    _req(-(1 << 31) <= bias < (1 << 31), "bias must fit s32")
    _req(0 <= M < (1 << 31), "M must fit u31")
    _req(0 <= rs < 32, "rs must fit u5")
    return (bias & 0xFFFFFFFF) | (M << 32) | (rs << 63)


def _overlap(a0, n0, a1, n1):
    return a0 < a1 + n1 and a1 < a0 + n0


def _place(words, regions, prefer_bank):
    """lowest (bank, offset) for a tensor of `words` words that overlaps none of `regions`
    [(bank, off, words)]; banks tried in order prefer_bank, other bank."""
    for b in (prefer_bank, 1 - prefer_bank):
        cands = sorted({0} | {o + n for (bb, o, n) in regions if bb == b})
        for off in cands:
            if off + words <= ASRAM_DEPTH and not any(bb == b and _overlap(off, words, o, n)
                                                      for (bb, o, n) in regions):
                return b, off
    raise CompileError(f"activation memory planning failed: no {words}-word region free "
                       f"(live tensors {regions})")


def compile_layers(layers, H0=None, W0=None, input_bank="A", result_last=True, pack_taps=True):
    """layers: list of integer layer dicts (op CONV/PW/DW/POOL/ADD/FC). Returns Program.

    Activation memory planning (v1.4): every tensor gets (bank, word offset). A layer's output
    goes to the other bank than its (first) input at the lowest offset that overlaps neither the
    layer's own inputs nor any tensor still needed later (the residual of a pending ADD);
    otherwise the same bank at a free offset. Synthetic layers may pin "dst_bank" / "dst_off"
    (one-shot tests). The descriptor carries src_off / dst_off (and ADD's second operand)."""
    P = Program()
    _req(len(layers) <= DESC_DEPTH, f"too many layers ({len(layers)} > {DESC_DEPTH})")
    bank = 0 if input_bank == "A" else 1
    H = layers[0]["H"] if H0 is None else H0
    W = layers[0]["W"] if W0 is None else W0
    C = layers[0]["Cin"]
    from golden.int_ref import ADD_ROUND_MODE, DW_ROUND_MODE
    # tensor ids: real models carry tflite tensor indices ("in", "in1", "in2", "out_tensor");
    # synthetic chains get ("t", i)
    in0 = layers[0].get("in", ("t", -1))
    loc = {in0: (bank, int(layers[0].get("src_off", 0)), H * W * cg(C))}
    shape = {in0: (H, W, C)}
    prev = in0
    for li, L in enumerate(layers):
        op = L["op"]
        _req(op in OPC, f"layer {li}: op {op} outside the supported op set")
        _req(not (li == 0 and op == "FC" and (H * W > 1)),
             "FC as the first layer on a 2-D image is not supported (the image loader writes HWC8 with C=1)")
        # full programs (result_last): descriptor 0 drives the image loader, whose C = 1 image
        # cannot feed PW / ADD (and bit 10 on descriptor 0 would select packed taps)
        _req(not (result_last and li == 0 and op in ("PW", "ADD", "DW")),
             f"layer 0 cannot be {op} (the image loader writes a C = 1 image)")
        last = li == len(layers) - 1
        tin = L.get("in1", L.get("in", prev)) if op == "ADD" else L.get("in", prev)
        _req(tin in loc, f"layer {li}: input tensor {tin} is not available")
        H, W, C = shape[tin]
        bank, soff, _ = loc[tin]
        d = dict(op=op, pad=int(L.get("pad", 0)), relu=int(L.get("relu", 0)), src_bank=bank,
                 round_mode=1 if op == "FC" else 0, H=H, W=W, Cin=C, zp_out=0, act_min=-128,
                 w_base=0, p_base=0, n_classes=0, src_off=soff, dst_off=0, src2_bank=0, src2_off=0)
        reads = [loc[tin]]
        if op == "PW":
            d["pad"] = 1                       # 1x1 mode: SAME geometry, no padding words
            d["packed"] = 1
        if op == "DW":
            d["round_mode"] = DW_ROUND_MODE
            _req(COLS == 8, "DEPTHWISE needs COLS = 8")
        if op == "FC":
            d["H"], d["W"] = 1, 1
            src_words = H * W * cg(C)
            d["Cin"] = src_words * 8 if (C % 8) and H * W > 1 else H * W * C
            fc_src = (H, W, C) if (C % 8) and H * W > 1 else None
            _req(L["w"].shape[1] == H * W * C, "FC input size mismatch")
        if op == "ADD":
            _req(COLS == 8, "ADD needs COLS = 8")
            t2 = L.get("in2")
            if t2 not in loc and "src2_loc" in L:      # synthetic one-shot ADD: pinned operand 2
                b2_, o2_ = L["src2_loc"]
                loc[t2] = (int(b2_), int(o2_), H * W * cg(C))
                shape[t2] = (H, W, C)
            _req(t2 in loc and shape[t2] == (H, W, C), f"layer {li}: ADD operands must have equal shapes")
            b2, o2, n2 = loc[t2]
            reads.append(loc[t2])
            P_ = L["add"]
            d.update(round_mode=ADD_ROUND_MODE, Cout=C, zp_out=int(P_["zp_out"]), act_min=int(P_["act_min"]),
                     src2_bank=b2, src2_off=o2, w_base=o2)
            for k in ("rs1", "rs2"):
                _req(0 <= int(P_[k]) <= 27, f"layer {li}: ADD input shift {P_[k]} outside [0, 27]")
            _req(0 <= int(P_["rso"]) <= 31, f"layer {li}: ADD output shift outside [0, 31]")
            for k in ("off1", "off2"):
                _req(-127 <= int(P_[k]) <= 128, "ADD input zero point range")
            d["p_base"] = len(P.psram)
            P.psram += [pack_param(0, int(P_["Mo"]), int(P_["rso"]))] * 8
            P.psram.append(pack_param(-128 + int(P_["off1"]), int(P_["M1"]), int(P_["rs1"])))
            P.psram.append(pack_param(-128 + int(P_["off2"]), int(P_["M2"]), int(P_["rs2"])))
            P.psram += [pack_param(0, 1 << 30, 0)] * 6
            _req(len(P.psram) <= PSRAM_DEPTH, f"PSRAM overflow: {len(P.psram)} > {PSRAM_DEPTH}")
            Cout = C
        elif op in ("CONV", "FC", "DW", "PW"):
            Cout = int(L["Cout"])
            d["Cout"] = Cout
            d["zp_out"] = int(L["zp_out"])
            d["act_min"] = int(L["act_min"])
            _req(-128 <= d["zp_out"] <= 127 and -128 <= d["act_min"] <= 127, "zp/act_min range")
            if op == "CONV":
                _req(L["w"].shape[1:] == (3, 3, C), "conv weight shape")
            if op == "DW":
                _req(Cout == C and L["w"].shape == (C, 3, 3), "depthwise weight shape (C, 3, 3)")
            if op == "PW":
                _req(L["w"].shape == (Cout, C), "pointwise weight shape (Cout, Cin)")
            pk = op == "CONV" and pack_taps and soff == 0 and can_pack_taps(L, li, H, W, C, bank)
            if pk:
                d["packed"] = 1
                d["Cin"] = 9
            words = weight_tiles(L, fc_src if op == "FC" else None, packed=pk)
            d["w_base"] = len(P.wsram)
            P.wsram += words
            _req(len(P.wsram) <= WSRAM_DEPTH, f"WSRAM overflow: {len(P.wsram)} > {WSRAM_DEPTH} words")
            K = {"CONV": 9 * C, "DW": 9, "PW": C}.get(op, d["Cin"])
            bmax = int(np.abs(np.asarray(L["bias"], np.int64)).max())
            _req(bmax + K * 255 * 127 < (1 << 31),
                 f"layer {li}: |bias| + K*255*127 may overflow the s32 accumulator (TFLite contract)")
            d["p_base"] = len(P.psram)
            for c in range(ntiles(Cout) * COLS):  # pad channels get a benign entry so pad lanes are deterministic
                if c < Cout:
                    P.psram.append(pack_param(int(L["bias"][c]), int(L["M"][c]), int(L["rs"][c])))
                else:
                    P.psram.append(pack_param(0, 1 << 30, 0))
            _req(len(P.psram) <= PSRAM_DEPTH, f"PSRAM overflow: {len(P.psram)} > {PSRAM_DEPTH}")
        else:
            Cout = C
            d["Cout"] = C
        Ho, Wo = out_geom(d)
        _req(Ho >= 1 and Wo >= 1, f"layer {li}: empty output")
        _req(d["H"] <= 255 and d["W"] <= 255 and d["Cin"] <= 2047 and Cout <= 255,
             "descriptor field range (H, W <= 255, Cin <= 2047, Cout <= 255)")
        src_words = d["H"] * d["W"] * cg(d["Cin"]) if op != "FC" else cg(d["Cin"])
        if d.get("packed") and op == "CONV":
            src_words = Ho * Wo * 2
            _req(d["W"] <= PACK_W_MAX, "packed taps need W <= 64")
        _req(soff + src_words <= ASRAM_DEPTH, f"layer {li}: source tensor {src_words} words > ASRAM")
        out_words = Ho * Wo * cg(Cout)
        tout = L.get("out_tensor", ("t", li))
        if op == "FC" and last and result_last:
            _req(Cout <= 16, "RESULT path supports <= 16 classes")
            d["dst"] = "RESULT"
            d["n_classes"] = Cout
        else:
            _req(out_words <= ASRAM_DEPTH, f"layer {li}: output tensor exceeds ASRAM bank")
            if "dst_bank" in L:
                db, doff = int(L["dst_bank"]), int(L.get("dst_off", 0))
            else:
                later = set()
                for L2 in layers[li + 1:]:
                    later |= {L2.get(k) for k in ("in", "in1", "in2") if L2.get(k) is not None}
                live = [loc[t] for t in later if t in loc and t != tout] + reads
                db, doff = _place(out_words, live, 1 - bank)
            d["dst"] = "AB"[db]
            d["dst_off"] = doff
            loc[tout] = (db, doff, out_words)
            shape[tout] = (Ho, Wo, Cout)
        d["Ho"], d["Wo"], d["CGo"] = Ho, Wo, cg(Cout)
        d["Cout_real"] = Cout
        d["packed"] = int(d.get("packed", 0))
        d = {k: (int(v) if not isinstance(v, str) else v) for k, v in d.items()}
        P.descs.append(pack_desc(d))
        P.geo.append(d)
        assert unpack_desc(P.descs[-1])["Cout"] == Cout
        prev = tout
    return P


def model_cycles(P):
    from compiler import cycle_model  # must import: a missing model would silently disable perf checks
    out = []
    for d in P.geo:
        out.append(cycle_model.layer_cycles(dict(op="CONV" if d["op"] == "PW" else d["op"], H=d["H"], W=d["W"], Cin=d["Cin"],
                                                 Cout=d["Cout"], pad=d["pad"], dst=d["dst"],
                                                 n_classes=d["n_classes"], packed=d.get("packed", 0)),
                                            variant=os.environ.get("NPU_VARIANT", "A"), cols=COLS))
    return out


def write_hex(path, words, digits):
    with open(path, "w") as f:
        for w in words:
            f.write(f"{w:0{digits}x}\n")


def write_program_dir(P, outdir):
    os.makedirs(outdir, exist_ok=True)
    write_hex(os.path.join(outdir, "wsram.hex"), P.wsram, 2 * COLS)
    write_hex(os.path.join(outdir, "psram.hex"), P.psram, 17)
    write_hex(os.path.join(outdir, "desc.hex"), P.descs, 32)
    cyc = model_cycles(P)
    meta_layers = []
    for d, c in zip(P.geo, cyc):
        m = {k: d.get(k, 0) for k in ("op", "H", "W", "Cin", "Cout", "pad", "dst", "Ho", "Wo", "CGo",
                                      "src_bank", "w_base", "p_base", "n_classes", "zp_out", "act_min",
                                      "src_off", "dst_off", "src2_bank", "src2_off")}
        m["packed"] = int(d.get("packed", 0))
        m["cycles"] = c
        meta_layers.append(m)
    return meta_layers


def tensor_to_words(a_u8_hwc):
    """HWC uint8-domain tensor -> (words x 8) uint8 array in HWC8 layout + lane mask."""
    a = np.asarray(a_u8_hwc, np.int64)
    H, W, C = a.shape
    G = cg(C)
    buf = np.zeros((H * W * G * 8,), np.uint8)
    mask = np.zeros_like(buf)
    flat = np.zeros((H, W, G * 8), np.int64)
    flat[:, :, :C] = a
    mflat = np.zeros((H, W, G * 8), np.uint8)
    mflat[:, :, :C] = 0xFF
    buf[:] = flat.reshape(-1).astype(np.uint8)
    mask[:] = mflat.reshape(-1)
    return buf, mask
