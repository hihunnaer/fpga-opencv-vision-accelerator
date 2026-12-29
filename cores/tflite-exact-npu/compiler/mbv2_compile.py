"""v2.1 compiler back end: MobileNetV2-class graphs with DRAM-resident tensors, a DMA engine and double buffering.

Memory model (docs/spec.md §3b). Every activation tensor and every layer's weight/parameter image lives in DRAM
(64-bit words; activations in the HWC8 word layout of ASRAM, a = q + 128). A layer is executed as a sequence of
*steps*; a step is one hardware compute descriptor plus the DMA descriptors that feed it:

  * spatial layers (CONV 3x3 stride 1/2, DW 3x3 stride 1/2, 1x1 PW, ADD) are cut into row bands; a band's input
    rows (plus the 3x3 halo) are DMA'd from DRAM into an ASRAM-A slot, the band is computed into an ASRAM-B slot
    and DMA'd back to DRAM. Per-band padding flags (top / bottom only on the first / last band) and the stride
    are descriptor fields, so a band is bit-identical to the same rows of the whole-tensor layer;
  * layers whose weights exceed half of WSRAM (4,096 words) or half of PSRAM (1,024 entries) are cut into
    N-tile chunks writing into one shared output slot (descriptor dst_stride = CGo of the whole layer);
  * the compute always reads bank A and writes bank B (or RESULT); DMA writes only A / WSRAM / PSRAM and reads
    only B, so DMA and compute never share an SRAM port.

Double buffering (db=True): A, B, WSRAM and PSRAM are split into two halves. While step i computes, the DMA engine
(in-order command queue, 4 entries + 1 in flight) fetches step i+1's input band and the next weight unit and
writes step i-1's output band back. A compute descriptor waits (wait_en / wait_n: "at most wait_n DMA commands
outstanding") only for the DMA commands it depends on (RAW on its inputs / weights, WAR on its output slot).
db=False: every compute waits for all DMA (no overlap), whole banks are one slot.

The tiled executor (Machine21) runs the emitted descriptor words, WSRAM/PSRAM/ASRAM and a DRAM array word by word;
it executes DMA commands either eagerly (at push) or lazily (as late as the waits allow) - both must agree with
int_ref, which shows the waits cover every hazard. The cycle model (program_timing) mirrors the sequencer and the
DMA engine + the harness DRAM model (fixed latency L cycles, one 8-byte beat every P cycles) cycle-exactly.
"""
from __future__ import annotations

import numpy as np

from compiler.emit import CompileError, _pack8, cg, pack_param
from compiler.tflite_graph import ELEMENTWISE_LUT_OPS as LUT_OPS
from compiler.vit_compile import VitMachine, layer_cycles_v2
from compiler import cycle_model
from golden import int_ref as R

ASRAM = 2048
WSRAM = 8192
PSRAM = 2048
DESC_DEPTH = 1024
QDEPTH = 4            # DMA command FIFO entries (outstanding <= QDEPTH + 1 with the one in flight)
BURST = 256           # max beats per AXI burst; bursts never cross a 256-word (2 KB) DRAM boundary
OPC = dict(CONV=0, PW=0, FC=2, DW=3, ADD=4, LUT=5, BIN=6, MEAN=7, DMA=10)
LUT_SLOTS21 = 32     # v2.2: vpu_lut slots (HARD_SWISH / LOGISTIC / TANH and scalar-constant MUL / ADD tables)
MEM = dict(A=0, B=1, W=2, P=3)

# (name, lsb, width, signed). Fields may overlap (different ops use different fields); pack21 refuses a
# descriptor that sets two overlapping fields.
FIELDS21 = [
    ("op", 0, 4, 0), ("pad", 4, 1, 0), ("relu", 5, 1, 0), ("src_bank", 6, 1, 0), ("dst", 7, 2, 0),
    ("round_mode", 9, 1, 0), ("packed", 10, 1, 0), ("wait_n", 11, 4, 0), ("ext", 15, 1, 0),
    ("H", 16, 8, 0), ("W", 24, 8, 0), ("Cin", 32, 12, 0), ("Cout", 44, 12, 0), ("zp_out", 56, 8, 1),
    ("act_min", 64, 8, 1), ("n_classes", 92, 5, 0), ("src_off", 97, 11, 0), ("dst_off", 108, 11, 0),
    ("src2_bank", 119, 1, 0),
    # v2.1 (lo bits 120..126, reserved = 0 in every earlier descriptor)
    ("v21", 120, 1, 0), ("stride2", 121, 1, 0), ("pad_t", 122, 1, 0), ("pad_b", 123, 1, 0),
    ("pad_l", 124, 1, 0), ("pad_r", 125, 1, 0), ("wait_en", 126, 1, 0),
    # v2.0 extension (hi half)
    ("w_base", 129, 13, 0), ("p_base", 142, 11, 0), ("src_stride", 153, 4, 0), ("dst_stride", 157, 4, 0),
    ("src2_off", 161, 11, 0), ("src2_mode", 172, 2, 0), ("sub_op", 174, 2, 0), ("act_kt_mod", 181, 4, 0),
    ("mean_axis", 195, 1, 0), ("lut_slot", 176, 5, 0),
    # v2.2: 5x5 depthwise and the high bit of each per-side pad (pad = 0..2)
    ("pad_val", 197, 8, 0), ("src_stride8", 205, 8, 0), ("k5", 250, 1, 0), ("pad_t2", 251, 1, 0), ("pad_b2", 252, 1, 0), ("pad_l2", 253, 1, 0), ("pad_r2", 254, 1, 0),
    # v2.1: wide destination stride (MAC layers with v21 = 1; 0 = CGo)
    ("dst_stride8", 214, 8, 0),
    # v2.1 DMA descriptor (op 10)
    ("dma_dram", 129, 24, 0), ("dma_sram", 153, 13, 0), ("dma_len", 166, 14, 0), ("dma_mem", 180, 2, 0),
    ("dma_dir", 182, 1, 0),
]
_FMASK = {n: ((1 << w) - 1) << lsb for n, lsb, w, _ in FIELDS21}


def pack21(d):
    v = 0
    used = 0
    for name, lsb, w, sg in FIELDS21:
        x = int(d.get(name, 0))
        if x == 0:
            continue
        lo, hi = (-(1 << (w - 1)), (1 << (w - 1)) - 1) if sg else (0, (1 << w) - 1)
        if not lo <= x <= hi:
            raise CompileError(f"descriptor field {name} = {x} outside [{lo}, {hi}]")
        if used & _FMASK[name]:
            raise CompileError(f"descriptor field {name} overlaps another field that is set")
        used |= _FMASK[name]
        v |= (x & ((1 << w) - 1)) << lsb
    return v


def unpack21(v):
    d = {}
    for name, lsb, w, sg in FIELDS21:
        x = (v >> lsb) & ((1 << w) - 1)
        if sg and x >= (1 << (w - 1)):
            x -= 1 << w
        d[name] = x
    return d


def _req(c, msg):
    if not c:
        raise CompileError(msg)


# =============================================================== graph -> model layers
def model_layers(G):
    """Lower the TFLite graph to model layers (kind CONV3 / DW / PW / ADD / MEAN / FC) with integer parameters.
    Refuses (CompileError) every op / attribute the hardware cannot execute bit-exactly."""
    T = G["tensors"]
    shp = {}       # tensor -> (H, W, C)
    alias = {}     # RESHAPE outputs -> source tensor
    tin = G["input"]
    s = T[tin]["shape"]
    _req(len(s) == 4 and s[0] == 1, "input must be [1, H, W, C]")
    shp[tin] = tuple(s[1:])
    _req(shp[tin][2] <= 8, "input channels must fit one HWC8 word (C <= 8)")
    ML = []

    def src(t):
        return alias.get(t, t)

    for P in G["ops"]:
        op = P["op"]
        if op in ("CONV_2D", "DEPTHWISE_CONV_2D", "FULLY_CONNECTED", "ADD"):
            _req(P["act_max"] == 127, f"op {P['idx']} {op}: upper activation clamp {P['act_max']} < 127 "
                                      "(the PPU clamps at 127 only)")
        if op in ("CONV_2D", "DEPTHWISE_CONV_2D"):
            x = src(P["x"])
            _req(x in shp, f"op {P['idx']}: input is not an activation tensor")
            H, W, C = shp[x]
            sh, sw = P["stride"]
            if op == "CONV_2D":
                Co, kh, kw, Ci = P["w"].shape
            else:
                Co, kh, kw = P["w"].shape
                Ci = Co
            _req(Ci == C, f"op {P['idx']}: channel mismatch")
            _req(sh == sw and sh in (1, 2), f"op {P['idx']}: stride {P['stride']} (1 or 2, square) only")
            _req(kh == kw and (kh in (1, 3) or (kh == 5 and op == "DEPTHWISE_CONV_2D")),
                 f"op {P['idx']}: kernel {kh}x{kw} (1x1, 3x3, or 5x5 depthwise) only")
            if kh in (3, 5):
                if P["padding"] == "SAME":
                    Ho, pt, pb = _same(H, kh, sh)
                    Wo, pl, pr = _same(W, kh, sh)
                else:
                    Ho, Wo, pt, pb, pl, pr = (H - kh) // sh + 1, (W - kh) // sw + 1, 0, 0, 0, 0
                _req(max(pt, pb, pl, pr) <= (kh - 1) // 2, f"{kh}x{kh} padding > {(kh - 1) // 2} per side")
                _req(Ho >= 1 and Wo >= 1, f"op {P['idx']}: empty output")
                # v2.2: out-of-bounds taps read pad_val = zp_in + 128 (TFLite pads with the input zero point)
                kind = "DW" if op == "DEPTHWISE_CONV_2D" else "CONV3"
                _req(H <= 255 and W <= 255, "H, W <= 255")
                L = dict(kind=kind, P=P, x=x, H=H, W=W, Cin=C, Cout=Co, Ho=Ho, Wo=Wo, s=sh, pads=(pt, pb, pl, pr), k=kh)
            else:
                _req(sh == 1 and op == "CONV_2D", f"op {P['idx']}: 1x1 layers must be stride-1 CONV_2D")
                L = dict(kind="PW", P=P, x=x, H=H, W=W, Cin=C, Cout=Co, Ho=H, Wo=W, s=1, pads=(0, 0, 0, 0))
            _req(np.all(np.asarray(P["shift"]) <= 0) and np.all(np.asarray(P["shift"]) >= -31),
                 f"op {P['idx']}: output shift outside [-31, 0]")
            _req(Co <= 2047 and C <= 2047, "channels <= 2047")
            o = P["out"]
            shp[o] = (L["Ho"], L["Wo"], Co)
            _req(tuple(P["out_shape"]) == (1,) + shp[o], f"op {P['idx']}: output shape")
            L["out"] = o
            ML.append(L)
        elif op == "ADD" and not any(T[t]["data"] is not None and T[t]["data"].size == 1 for t in (P["a"], P["b"])):
            # (an ADD with a scalar constant is a table layer, below; v2.2 review)
            a, b = src(P["a"]), src(P["b"])
            _req(a in shp and b in shp and shp[a] == shp[b], f"op {P['idx']}: ADD needs two activations of one shape")
            for e in (P["e1"], P["e2"]):
                _req(-27 <= e <= 0, "ADD input shift outside [-27, 0]")
            _req(-31 <= P["eo"] <= 0, "ADD output shift outside [-31, 0]")
            H, W, C = shp[a]
            shp[P["out"]] = (H, W, C)
            ML.append(dict(kind="ADD", P=P, x=a, x2=b, H=H, W=W, Cin=C, Cout=C, Ho=H, Wo=W, out=P["out"]))
        elif op == "MEAN":
            x = src(P["x"])
            _req(x in shp, "MEAN input")
            H, W, C = shp[x]
            _req(sorted(P["axes"]) == [1, 2], f"MEAN over axes {P['axes']} (global pool over H, W only)")
            _req(H <= 255 and W <= 255 and H * W < (1 << 16), "MEAN: H, W <= 255")   # v2.2: H x W walk
            M, sh = R.mean_multiplier(P["M"], P["shift"], H * W)
            _req(-31 <= sh <= 0, "MEAN output shift outside [-31, 0]")
            shp[P["out"]] = (1, 1, C)
            ML.append(dict(kind="MEAN", P=P, x=x, H=H, W=W, Cin=C, Cout=C, Ho=1, Wo=1, out=P["out"]))
        elif op in LUT_OPS or (op in ("ADD", "SUB", "MUL") and any(
                T[t]["data"] is not None and T[t]["data"].size == 1 for t in (P["a"], P["b"]))):
            # v2.2: int8 -> int8 elementwise table (HARD_SWISH / LOGISTIC / TANH read out of BUILTIN_REF; a scalar
            # constant ADD / SUB / MUL evaluated with int_ref AND read out of the interpreter, which must agree)
            from compiler.vit_compile import _lut_for
            xt = P["x"] if op in LUT_OPS else (P["a"] if T[P["b"]]["data"] is not None else P["b"])
            x = src(xt)
            _req(x in shp, f"op {P['idx']}: {op} input is not an activation tensor")
            H, W, C = shp[x]
            shp[P["out"]] = (H, W, C)
            ML.append(dict(kind="LUT", P=P, x=x, H=H, W=W, Cin=C, Cout=C, Ho=H, Wo=W, out=P["out"],
                           lut=np.asarray(_lut_for(G, P, xt), np.int64)))
        elif op == "MUL":
            # v2.2: squeeze-and-excite scale, x [1, H, W, C] * s [1, 1, 1, C] (BIN multiply, src2 mode 2)
            a, b = src(P["a"]), src(P["b"])
            _req(a in shp and b in shp, f"op {P['idx']}: MUL of two activations expected")
            if shp[a][:2] == (1, 1) and shp[b][:2] != (1, 1):
                a, b = b, a
                P = dict(P, off1=P["off2"], off2=P["off1"])
            _req(shp[b] == (1, 1, shp[a][2]), f"op {P['idx']}: MUL broadcast {shp[a]} x {shp[b]} (only [H,W,C] x [1,1,C])")
            _req(-31 <= P["shift"] <= 0, "MUL output shift outside [-31, 0]")
            _req(P["act_max"] == 127, "MUL upper activation clamp < 127")
            H, W, C = shp[a]
            shp[P["out"]] = (H, W, C)
            ML.append(dict(kind="SEMUL", P=P, x=a, x2=b, H=H, W=W, Cin=C, Cout=C, Ho=H, Wo=W, out=P["out"]))
        elif op == "RESHAPE":
            x = src(P["x"])
            _req(x in shp and int(np.prod(P["out_shape"])) == int(np.prod(shp[x])) and shp[x][0] * shp[x][1] == 1,
                 "RESHAPE only of a 1x1xC tensor (flatten)")
            alias[P["out"]] = x
        elif op == "FULLY_CONNECTED":
            x = src(P["x"])
            _req(x in shp and shp[x][0] * shp[x][1] == 1, "FC input must be 1x1xK")
            N, K = P["w"].shape
            _req(K == shp[x][2], "FC K mismatch")
            _req(_last_compute(G, P) and N <= 16, "FC only as the last op with <= 16 outputs (RESULT path)")
            _req(np.all(np.asarray(P["shift"]) <= 0) and np.all(np.asarray(P["shift"]) >= -31), "FC shift")
            ML.append(dict(kind="FC", P=P, x=x, H=1, W=1, Cin=K, Cout=N, Ho=1, Wo=1, out=P["out"],
                           round=R.VIT_ROUND["FULLY_CONNECTED"]))
        else:
            raise CompileError(f"op {P['idx']} {op} is not supported by the v2.1 compiler")
    # v2.2: a classifier written as a 1x1 CONV_2D on a 1x1 map (keras MobileNetV3) followed only by RESHAPE is the
    # RESULT layer: FC hardware path, CONV_2D's per-channel multipliers and CONV_2D rounding
    if ML and ML[-1]["kind"] == "PW" and ML[-1]["H"] * ML[-1]["W"] == 1 and _last_compute(G, ML[-1]["P"]) \
            and ML[-1]["Cout"] <= 16:
        ML[-1] = dict(ML[-1], kind="FC", round=R.VIT_ROUND["CONV_2D"])
    _req(ML and ML[-1]["kind"] == "FC", "the graph must end in FULLY_CONNECTED (logits -> RESULT)")
    return ML, shp


def _last_compute(G, P):
    """P is followed only by RESHAPE ops (static flatten) up to the model output."""
    ops = G["ops"]
    i = next(j for j, q in enumerate(ops) if q is P or q["idx"] == P["idx"])
    return all(q["op"] == "RESHAPE" for q in ops[i + 1:])


def _same(n, k, s):
    out = (n + s - 1) // s
    tot = max((out - 1) * s + k - n, 0)
    return out, tot // 2, tot - tot // 2


# =============================================================== weight / parameter images
def _bias_fold(P, wsum, zp_in):
    return np.asarray(P["bias"], np.int64) - (128 + int(zp_in)) * wsum


def layer_images(L):
    """(wsram words, psram entries, NT, KT) of a MAC layer, or ([], entries, 0, 0) for ADD / MEAN."""
    P = L["P"]
    k = L["kind"]
    if k == "ADD":
        ent = [pack_param(0, int(P["Mo"]), int(-P["eo"]))] * 8
        ent.append(pack_param(-128 + int(P["off1"]), int(P["M1"]), int(-P["e1"])))
        ent.append(pack_param(-128 + int(P["off2"]), int(P["M2"]), int(-P["e2"])))
        ent += [pack_param(0, 1 << 30, 0)] * 6
        return [], ent, 0, 0
    if k == "LUT":
        return [], [], 0, 0
    if k == "SEMUL":
        ent = [pack_param(0, int(P["M"]), int(-P["shift"]))] * 8
        ent.append(pack_param(-128 + int(P["off1"]), 0, 0))
        ent.append(pack_param(-128 + int(P["off2"]), 0, 0))
        ent += [pack_param(0, 1 << 30, 0)] * 6
        return [], ent, 0, 0
    if k == "MEAN":
        n = L["H"] * L["W"]
        M, sh = R.mean_multiplier(P["M"], P["shift"], n)
        return [], [pack_param(-n * (128 + int(P["zp_in"])), M, -sh)], 0, 0
    Cin, Cout = L["Cin"], L["Cout"]
    CGi, NT = cg(Cin), cg(Cout)
    w = np.asarray(P["w"], np.int64)
    if k == "CONV3":
        KT = 9 * CGi
        wp = np.zeros((NT * 8, 3, 3, CGi * 8), np.int64)
        wp[:Cout, :, :, :Cin] = w
        words = [_pack8(wp[nt * 8:nt * 8 + 8, ky, kx, c8 * 8 + r])
                 for nt in range(NT) for ky in range(3) for kx in range(3) for c8 in range(CGi) for r in range(8)]
        wsum = w.reshape(Cout, -1).sum(axis=1)
        zp_fold = L["P"]["zp_in"]          # v2.2: padded taps carry the zero point too (pad_val)
    elif k == "DW":
        kk = L.get("k", 3)
        KT = kk * kk
        wp = np.zeros((NT * 8, kk, kk), np.int64)
        wp[:Cout] = w
        words = []
        for nt in range(NT):
            for ky in range(kk):
                for kx in range(kk):
                    for r in range(8):
                        v = np.zeros(8, np.int64)
                        v[r] = wp[nt * 8 + r, ky, kx]
                        words.append(_pack8(v))
        wsum = w.reshape(Cout, -1).sum(axis=1)
        zp_fold = L["P"]["zp_in"]
    else:   # PW / FC: FC-style tiles
        wm = w.reshape(Cout, Cin)
        KT = CGi
        wp = np.zeros((NT * 8, KT * 8), np.int64)
        wp[:Cout, :Cin] = wm
        words = [_pack8(wp[nt * 8:nt * 8 + 8, kt * 8 + r]) for nt in range(NT) for kt in range(KT) for r in range(8)]
        wsum = wm.sum(axis=1)
        zp_fold = L["P"]["zp_in"]
    bias = _bias_fold(P, wsum, zp_fold)
    _req(np.all(np.abs(bias) + L.get("k", 3) ** 2 * Cin * 255 * 127 < (1 << 31)),
         "folded bias exceeds the s32 accumulator range")
    sh = np.asarray(P["shift"], np.int64)
    ent = [pack_param(int(bias[c]), int(P["M"][c]), int(-sh[c])) if c < Cout else pack_param(0, 1 << 30, 0)
           for c in range(NT * 8)]
    return words, ent, NT, KT


# =============================================================== program construction
class Program21:
    def __init__(self):
        self.dicts = []          # descriptor dicts (in program order)
        self.descs = []          # packed 256-bit descriptors
        self.dram = []           # (word address, np.uint64 array) initial DRAM contents (weights / params)
        self.dram_words = 0
        self.tensors = {}        # tflite tensor -> dict(dram, H, W, C, CG, words)
        self.model = []          # per model layer summary
        self.input = None
        self.cfg = {}
        self.lut = np.zeros((LUT_SLOTS21, 256), np.int64)   # v2.2: host-written table image (lut.hex)
        self.n_lut = 0
        self.exp = np.zeros((4, 256), np.int64)


def _alloc(P, n):
    a = P.dram_words
    P.dram_words += (n + 31) // 32 * 32
    return a


def compile_mbv2(G, db=True, capA=None, capB=None):
    """Compile a v21 graph. db: double buffering (two slots per memory); capA / capB: slot size override."""
    ML, shp = model_layers(G)
    P = Program21()
    P.cfg = dict(db=bool(db))
    half = 2 if db else 1
    capA = capA or ASRAM // half
    capB = capB or ASRAM // half
    wcap, pcap = WSRAM // half, PSRAM // half
    P.cfg.update(capA=capA, capB=capB, wcap=wcap, pcap=pcap)
    # ---- DRAM: activation tensors (HWC8 words), then weight / parameter images
    def tens(t):
        H, W, C = shp[t]
        if t not in P.tensors:
            n = H * W * cg(C)
            P.tensors[t] = dict(dram=_alloc(P, n), H=H, W=W, C=C, CG=cg(C), words=n)
        return P.tensors[t]
    P.input = tens(G["input"])
    for L in ML:
        tens(L["x"])
        if L["kind"] in ("ADD", "SEMUL"):
            tens(L["x2"])
        if L["kind"] != "FC":
            tens(L["out"])
    # ---- steps
    steps = []
    wunit = 0
    for li, L in enumerate(ML):
        k = L["kind"]
        words, ent, NT, KT = layer_images(L)
        # weight chunks (N-tile groups) that fit one WSRAM / PSRAM half
        chunks = []
        if k in ("CONV3", "DW", "PW", "FC"):
            per = max(1, min(wcap // (KT * 8), pcap // 8))
            _req(KT * 8 <= wcap, f"layer {li}: one N-tile of weights ({KT * 8} words) exceeds a WSRAM half")
            for nt0 in range(0, NT, per):
                nt1 = min(NT, nt0 + per)
                chunks.append((nt0, nt1))
            # v2.2: depthwise weights may be split into channel chunks (src_stride8 keeps the input pixel stride)
            # only the 1x1 (PW) path emits per-chunk Cout / dst_off / dst_stride8 (v2.1 review R1)
            _req(k not in ("CONV3", "FC") or len(chunks) == 1,
                 f"layer {li} ({k}): weights exceed a WSRAM / PSRAM half ({NT} N-tiles x {KT} K-tiles); "
                 "only 1x1 layers are split into weight chunks")
        else:
            chunks.append((0, 0))
        ti = P.tensors[L["x"]]
        to = P.tensors[L["out"]] if k != "FC" else None
        CGi = cg(L["Cin"])
        CGo = cg(L["Cout"])
        # ---- spatial bands (output rows)
        if k in ("MEAN", "FC") or len(chunks) > 1:
            in_words = ti["words"] * (2 if k == "ADD" else 1)
            out_words = to["words"] if to else 0
            cA, cB = (capA, capB) if (in_words <= capA and out_words <= capB) else (ASRAM, ASRAM)
            _req(in_words <= cA and out_words <= cB,
                 f"layer {li} ({k}): needs the whole tensor on chip ({in_words} / {out_words} words)")
            bands = [(0, L["Ho"])]
        else:
            cA, cB = capA, capB

            def fits(r):
                if k in ("CONV3", "DW"):
                    rin = min((r - 1) * L["s"] + L.get("k", 3), L["H"])
                else:
                    rin = r
                iw = rin * L["W"] * CGi * (2 if k == "ADD" else 1) + (CGi if k == "SEMUL" else 0)
                return iw <= cA and r * L["Wo"] * CGo <= cB
            r = 0
            while r < L["Ho"] and fits(r + 1):
                r += 1
            if r == 0:
                cA, cB = ASRAM, ASRAM
                while r < L["Ho"] and fits(r + 1):
                    r += 1
            _req(r >= 1, f"layer {li} ({k}): one output row does not fit the activation banks")
            bands = [(r0, min(L["Ho"], r0 + r)) for r0 in range(0, L["Ho"], r)]
        if k == "LUT":
            # v2.2: one table slot per distinct table (identical quantization -> identical table)
            hit = [i for i in range(P.n_lut) if np.array_equal(P.lut[i], L["lut"])]
            if hit:
                L["slot"] = hit[0]
            else:
                _req(P.n_lut < LUT_SLOTS21, f"layer {li}: more than {LUT_SLOTS21} distinct LUT tables")
                P.lut[P.n_lut] = L["lut"]
                L["slot"] = P.n_lut
                P.n_lut += 1
        wimg_cache = {}
        for ci, (nt0, nt1) in enumerate(chunks):
            # weight unit: DRAM images of this chunk
            if (nt0, nt1) not in wimg_cache:
                ww = np.asarray(words[nt0 * KT * 8:nt1 * KT * 8], np.uint64) if words else np.zeros(0, np.uint64)
                ee = ent[nt0 * 8:nt1 * 8] if NT else ent
                pw = np.zeros(2 * len(ee), np.uint64)
                for i, e in enumerate(ee):
                    pw[2 * i] = np.uint64(e & ((1 << 64) - 1))
                    pw[2 * i + 1] = np.uint64(e >> 64)
                wa = _alloc(P, len(ww)) if len(ww) else None
                pa = _alloc(P, len(pw))
                if wa is not None:
                    P.dram.append((wa, ww))
                P.dram.append((pa, pw))
                wimg_cache[(nt0, nt1)] = (wa, len(ww), pa, len(ee))
            wa, wn, pa, pn = wimg_cache[(nt0, nt1)]
            h = wunit % half
            if wn or pn:
                wunit += 1
            wbase, pbase = h * wcap, h * pcap
            wd = []
            if wn:
                wd.append(dict(dram=wa, mem="W", sram=wbase, len=wn))
            if pn:
                wd.append(dict(dram=pa, mem="P", sram=pbase, len=2 * pn))
            for bi, (r0, r1) in enumerate(bands):
                st = dict(layer=li, kind=k, w_dmas=wd if bi == 0 else [], wreg=(wbase, wn, pbase, pn), in_dmas=[],
                          out_dmas=[], first_of_layer=(ci == 0 and bi == 0))
                # slot choice: alternate per step within the layer when two slots exist
                sidx = len([s for s in steps if s["layer"] == li]) if len(chunks) == 1 else 0
                aoff = (sidx % (ASRAM // cA)) * cA
                boff = (sidx % (ASRAM // cB)) * cB
                d = dict(ext=1, src_bank=0, src_off=aoff, w_base=wbase, p_base=pbase, zp_out=L["P"].get("zp_out", 0),
                         act_min=L["P"].get("act_min", -128))
                if k in ("CONV3", "DW"):
                    s_ = L["s"]
                    pt, pb, pl, pr = L["pads"]
                    kk = L.get("k", 3)
                    lo = r0 * s_ - pt
                    hi = (r1 - 1) * s_ - pt + kk - 1
                    bt = -lo if lo < 0 else 0
                    bb = hi - (L["H"] - 1) if hi > L["H"] - 1 else 0
                    _req(bt <= pt and bb <= pb and max(bt, bb, pl, pr) <= 2, f"layer {li}: band padding")
                    ilo, ihi = max(lo, 0), min(hi, L["H"] - 1)
                    rows = ihi - ilo + 1
                    # per-side pad 0..2 = low bit (v2.1 field) + 2 x high bit (v2.2 field); k5: 5x5 depthwise
                    d.update(op=OPC[k if k == "DW" else "CONV"], v21=1, stride2=int(s_ == 2), pad_t=bt & 1,
                             pad_b=bb & 1, pad_l=pl & 1, pad_r=pr & 1, pad_t2=bt >> 1, pad_b2=bb >> 1,
                             pad_l2=pl >> 1, pad_r2=pr >> 1, k5=int(kk == 5), H=rows, W=L["W"], Cin=L["Cin"],
                             Cout=L["Cout"], dst=1, dst_off=boff, pad_val=128 + int(L["P"]["zp_in"]))
                    if len(chunks) > 1:
                        # v2.2 depthwise channel chunk: input group nt0.., output group nt0.., whole-layer strides
                        cc = (nt1 - nt0) * 8 if nt1 < NT else L["Cout"] - nt0 * 8
                        d.update(Cin=cc, Cout=cc, src_off=aoff + nt0, src_stride8=CGi, dst_off=boff + nt0,
                                 dst_stride8=CGo)
                    rowsw = L["W"] * CGi
                    if ci == 0:
                        st["in_dmas"].append(dict(dram=ti["dram"] + ilo * rowsw, mem="A", sram=aoff, len=rows * rowsw))
                    ow = (r1 - r0) * L["Wo"] * CGo
                    if ci == len(chunks) - 1:
                        st["out_dmas"].append(dict(dram=to["dram"] + r0 * L["Wo"] * CGo, mem="B", sram=boff, len=ow))
                    st["areg"], st["breg"] = (aoff, rows * rowsw), (boff, ow)
                elif k == "PW":
                    rowsw = L["W"] * CGi
                    rows = r1 - r0
                    d.update(op=OPC["PW"], packed=1, pad=1, H=rows, W=L["W"], Cin=L["Cin"], Cout=(nt1 - nt0) * 8
                             if nt1 < NT else L["Cout"] - nt0 * 8, dst=1, dst_off=boff + nt0)
                    if len(chunks) > 1:
                        d.update(v21=1, dst_stride8=CGo)
                    if ci == 0:
                        st["in_dmas"].append(dict(dram=ti["dram"] + r0 * rowsw, mem="A", sram=aoff, len=rows * rowsw))
                    ow = rows * L["Wo"] * CGo
                    if ci == len(chunks) - 1:
                        st["out_dmas"].append(dict(dram=to["dram"] + r0 * L["Wo"] * CGo, mem="B", sram=boff, len=ow))
                    st["areg"], st["breg"] = (aoff, rows * rowsw), (boff, ow)
                elif k == "ADD":
                    t2 = P.tensors[L["x2"]]
                    rowsw = L["W"] * CGi
                    rows = r1 - r0
                    n = rows * rowsw
                    d.update(op=OPC["ADD"], H=rows, W=L["W"], Cin=L["Cin"], Cout=L["Cin"], dst=1, dst_off=boff,
                             src2_bank=0, src2_off=aoff + n, src2_mode=0, sub_op=0)
                    st["in_dmas"].append(dict(dram=ti["dram"] + r0 * rowsw, mem="A", sram=aoff, len=n))
                    st["in_dmas"].append(dict(dram=t2["dram"] + r0 * rowsw, mem="A", sram=aoff + n, len=n))
                    st["out_dmas"].append(dict(dram=to["dram"] + r0 * rowsw, mem="B", sram=boff, len=n))
                    st["areg"], st["breg"] = (aoff, 2 * n), (boff, n)
                elif k in ("LUT", "SEMUL"):
                    # v2.2: elementwise table / squeeze-and-excite scale over a band of rows
                    rowsw = L["W"] * CGi
                    rows = r1 - r0
                    n = rows * rowsw
                    st["in_dmas"].append(dict(dram=ti["dram"] + r0 * rowsw, mem="A", sram=aoff, len=n))
                    if k == "LUT":
                        d.update(op=OPC["LUT"], lut_slot=L["slot"], H=rows, W=L["W"], Cin=L["Cin"], Cout=L["Cin"],
                                 dst=1, dst_off=boff)
                        st["areg"] = (aoff, n)
                    else:
                        t2 = P.tensors[L["x2"]]
                        d.update(op=OPC["BIN"], H=rows, W=L["W"], Cin=L["Cin"], Cout=L["Cin"], dst=1, dst_off=boff,
                                 src2_bank=0, src2_off=aoff + n, src2_mode=2, sub_op=2, act_min=L["P"]["act_min"])
                        st["in_dmas"].append(dict(dram=t2["dram"], mem="A", sram=aoff + n, len=CGi))
                        st["areg"] = (aoff, n + CGi)
                    st["out_dmas"].append(dict(dram=to["dram"] + r0 * rowsw, mem="B", sram=boff, len=n))
                    st["breg"] = (boff, n)
                elif k == "MEAN":
                    n = ti["words"]
                    _req(L["H"] <= 255 and L["W"] <= 255, f"layer {li}: MEAN over more than 255 rows or columns")
                    d.update(op=OPC["MEAN"], H=L["H"], W=L["W"], Cin=L["Cin"], Cout=L["Cin"], mean_axis=1, dst=1,
                             dst_off=boff, act_min=-128)
                    st["in_dmas"].append(dict(dram=ti["dram"], mem="A", sram=aoff, len=n))
                    st["out_dmas"].append(dict(dram=to["dram"], mem="B", sram=boff, len=CGi))
                    st["areg"], st["breg"] = (aoff, n), (boff, CGi)
                else:   # FC -> RESULT
                    n = ti["words"]
                    d.update(op=OPC["FC"], H=1, W=1, Cin=L["Cin"], Cout=L["Cout"], dst=2, n_classes=L["Cout"],
                             round_mode=L.get("round", R.VIT_ROUND["FULLY_CONNECTED"]), dst_off=0)
                    st["in_dmas"].append(dict(dram=ti["dram"], mem="A", sram=aoff, len=n))
                    st["areg"], st["breg"] = (aoff, n), (0, 0)
                if k == "PW" and ci > 0:
                    st["areg"] = (aoff, st["areg"][1])
                d["kind"] = k
                st["desc"] = d
                steps.append(st)
    # ---- emission with DMA scheduling and waits
    _emit_program(P, steps, db)
    _req(len(P.dicts) <= DESC_DEPTH, f"too many descriptors ({len(P.dicts)} > {DESC_DEPTH})")
    P.descs = [pack21(d) for d in P.dicts]
    for d, v in zip(P.dicts, P.descs):
        u = unpack21(v)
        assert all(u[n] == int(d.get(n, 0)) for n, *_ in FIELDS21 if d.get(n, 0)), d
    P.ML = ML
    P.steps = steps
    return P


def _regions_overlap(a, b):
    return a[0] == b[0] and a[1] < b[1] + b[2] and b[1] < a[1] + a[2]


def _emit_program(P, steps, db):
    dmas = []            # emitted DMA commands: dict + region (mem, start, len) and dir

    def emit_dma(x, layer):
        reg = (x["mem"], x["sram"], x["len"] if x["mem"] != "P" else x["len"] // 2)
        d = dict(op=OPC["DMA"], ext=1, dma_dram=x["dram"], dma_sram=x["sram"], dma_len=x["len"],
                 dma_mem=MEM[x["mem"]], dma_dir=1 if x["mem"] == "B" else 0, kind="DMA", layer=layer)
        _req(x["len"] >= 1 and x["len"] < (1 << 14), "DMA length")
        d["_reg"] = reg
        d["_idx"] = len(dmas)
        dmas.append(d)
        P.dicts.append(d)

    def compute_regions(st):
        r = [("A",) + st["areg"]]
        wb, wn, pb, pn = st["wreg"]
        if wn:
            r.append(("W", wb, wn))
        r.append(("P", pb, pn))
        w = [("B",) + st["breg"]] if st["breg"][1] else []
        return r, w

    emitted = set()

    def emit_list(i, key):
        if (i, key) in emitted:
            return
        emitted.add((i, key))
        for x in steps[i][key]:
            emit_dma(x, steps[i]["layer"])

    def next_wstep(i):
        for j in range(i + 1, len(steps)):
            if steps[j]["w_dmas"]:
                return j
        return None

    n = len(steps)
    if db:
        emit_list(0, "in_dmas")
        emit_list(0, "w_dmas")
    for i, st in enumerate(steps):
        reads, writes = compute_regions(st)
        if db:
            # prefetch: the next step's input band (same layer: its rows are already in DRAM) and the next
            # weight unit (the other WSRAM / PSRAM half is free once the previous unit's computes are done)
            if i + 1 < n and steps[i + 1]["layer"] == st["layer"]:
                nr = [("A", x["sram"], x["len"]) for x in steps[i + 1]["in_dmas"]]
                if not any(_regions_overlap(a, b) for a in nr for b in reads):
                    emit_list(i + 1, "in_dmas")
            j = next_wstep(i)
            if j is not None and (j, "w_dmas") not in emitted:
                nr = [(x["mem"], x["sram"], x["len"] if x["mem"] != "P" else x["len"] // 2) for x in steps[j]["w_dmas"]]
                if not any(_regions_overlap(a, b) for a in nr for b in reads):
                    emit_list(j, "w_dmas")
        emit_list(i, "in_dmas")
        emit_list(i, "w_dmas")
        # wait: RAW on everything the compute reads, WAR on its output region
        kmax = -1
        for d in dmas:
            if d["dma_dir"] == 0 and any(_regions_overlap(d["_reg"], r) for r in reads):
                kmax = max(kmax, d["_idx"])
            if d["dma_dir"] == 1 and any(_regions_overlap(d["_reg"], w) for w in writes):
                kmax = max(kmax, d["_idx"])
        cd = dict(st["desc"])
        cd["layer"] = st["layer"]
        if not db:
            kmax = len(dmas) - 1
        if kmax >= 0:
            wn = len(dmas) - 1 - kmax
            if wn <= QDEPTH:
                cd.update(wait_en=1, wait_n=wn)
        P.dicts.append(cd)
        emit_list(i, "out_dmas")
    P.n_dma = len(dmas)


# =============================================================== tiled executor
class Machine21(VitMachine):
    """Executes the emitted descriptors on ASRAM A/B, WSRAM, PSRAM and a DRAM array. lazy=True defers every DMA
    command until a wait (or a full command queue) forces it, eager executes it at the push."""

    def __init__(self, P, lazy=False):
        self.descs = [unpack21(v) for v in P.descs]
        self.wsram = [0] * WSRAM
        self.psram = [pack_param(0, 1 << 30, 0)] * PSRAM
        self.bank = [np.zeros((ASRAM, 8), np.int64), np.zeros((ASRAM, 8), np.int64)]
        self.dram = np.zeros(P.dram_words, np.uint64)
        for a, w in P.dram:
            self.dram[a:a + len(w)] = w
        self.P = P
        self.lut = P.lut
        self.lazy = lazy
        self.pending = []
        self.max_out = 0

    def load_input(self, img):
        t = self.P.input
        a = np.zeros((t["H"] * t["W"], 8), np.uint64)
        a[:, :t["C"]] = np.asarray(img, np.uint64).reshape(-1, t["C"])
        self.dram[t["dram"]:t["dram"] + t["words"]] = _lanes_to_u64(a)

    def tensor_u8(self, t):
        """HWC uint8 (a = q + 128) of a DRAM tensor."""
        x = self.P.tensors[t]
        w = _u64_to_lanes(self.dram[x["dram"]:x["dram"] + x["words"]])
        return w.reshape(x["H"], x["W"], x["CG"] * 8)[:, :, :x["C"]]

    def _do_dma(self, d):
        n, s, a = d["dma_len"], d["dma_sram"], d["dma_dram"]
        mem = d["dma_mem"]
        if d["dma_dir"] == 1:
            self.dram[a:a + n] = _lanes_to_u64(self.bank[mem][s:s + n].astype(np.uint64))
        elif mem in (0, 1):
            self.bank[mem][s:s + n] = _u64_to_lanes(self.dram[a:a + n]).astype(np.int64)
        elif mem == 2:
            self.wsram[s:s + n] = [int(v) for v in self.dram[a:a + n]]
        else:
            for i in range(n // 2):
                self.psram[s + i] = int(self.dram[a + 2 * i]) | ((int(self.dram[a + 2 * i + 1]) & 0xF) << 64)

    def _drain(self, keep):
        while len(self.pending) > keep:
            self._do_dma(self.pending.pop(0))

    def run_layer(self, li):
        d = dict(self.descs[li])
        if d["wait_en"]:
            self._drain(d["wait_n"])
        if d["op"] == OPC["DMA"]:
            if self.lazy:
                self._drain(QDEPTH)          # queue full: the oldest command completes first
                self.pending.append(d)
                self.max_out = max(self.max_out, len(self.pending))
            else:
                self._do_dma(d)
            return None
        if d["op"] in (0, 3) and not d["packed"]:
            return self._conv3(d)
        if d["v21"] and d["dst_stride8"]:
            d["dst_stride"] = d["dst_stride8"]
        elif not d["dst_stride"]:
            d["dst_stride"] = cg(d["Cout"])
        if d["op"] in (4, 6):
            return self._bin(d)
        if d["op"] == 5:
            return self._lut(d)
        if d["op"] == 7:
            return self._mean(d)
        return self._pw(d)

    def run(self, num_layers=None):
        res = None
        for li in range(len(self.descs[:num_layers])):
            r = self.run_layer(li)
            res = r if r is not None else res
        self._drain(0)
        return res

    def _conv3(self, d):
        """CONV 3x3 / DW 3x3 with per-side padding flags and stride (v21 fields)."""
        H, W, Cin, Cout = d["H"], d["W"], d["Cin"], d["Cout"]
        CGi, NT = cg(Cin), cg(Cout)
        s = 2 if d["stride2"] else 1
        pt, pb, pl, pr = (d["pad_t"] + 2 * d["pad_t2"], d["pad_b"] + 2 * d["pad_b2"], d["pad_l"] + 2 * d["pad_l2"],
                          d["pad_r"] + 2 * d["pad_r2"])
        kk = 5 if d["k5"] else 3
        Ho = (H + pt + pb - kk) // s + 1
        Wo = (W + pl + pr - kk) // s + 1
        pst = d["src_stride8"] if (d["v21"] and d["src_stride8"]) else CGi      # v2.2: words per source pixel
        rows_ = d["src_off"] + (np.arange(H * W)[:, None] * pst + np.arange(CGi)[None, :])
        x = self.bank[d["src_bank"]][rows_.reshape(-1)].reshape(H, W, CGi, 8)
        xp = np.full((H + pt + pb, W + pl + pr, CGi, 8), d["pad_val"], np.int64)   # v2.2: pad = zp_in + 128
        xp[pt:pt + H, pl:pl + W] = x
        dw = d["op"] == 3
        KT = kk * kk if dw else 9 * CGi
        tiles = np.stack([np.stack([self._w_tile(d["w_base"] + (nt * KT + kt) * 8) for kt in range(KT)])
                          for nt in range(NT)])                                   # (NT, KT, 8r, 8c)
        M = Ho * Wo
        dstr = d["dst_stride8"] if (d["v21"] and d["dst_stride8"]) else cg(Cout)
        ms = np.arange(M)
        for nt in range(NT):
            acc = np.zeros((M, 8), np.int64)
            for ky in range(kk):
                for kx in range(kk):
                    win = xp[ky:ky + s * (Ho - 1) + 1:s, kx:kx + s * (Wo - 1) + 1:s].reshape(M, CGi, 8)
                    if dw:
                        acc += win[:, nt, :] @ tiles[nt, ky * kk + kx]
                    else:
                        for c8 in range(CGi):
                            acc += win[:, c8, :] @ tiles[nt, (ky * 3 + kx) * CGi + c8]
            prm = [self._param_c(d["p_base"] + nt * 8 + c) for c in range(8)]
            q = R.ppu(acc, np.array([p[0] for p in prm])[None], np.array([p[1] for p in prm])[None],
                      np.array([p[2] for p in prm])[None], d["round_mode"], d["zp_out"], d["act_min"])
            self.bank[d["dst"]][d["dst_off"] + ms * dstr + nt] = q + 128
        return None

    def _param_c(self, p):
        from compiler.vit_compile import _param
        return _param(self.psram, p)


def _lanes_to_u64(a):
    a = np.asarray(a, np.uint64)
    v = np.zeros(a.shape[0], np.uint64)
    for c in range(8):
        v |= (a[:, c] & np.uint64(0xFF)) << np.uint64(8 * c)
    return v


def _u64_to_lanes(v):
    v = np.asarray(v, np.uint64)
    return np.stack([(v >> np.uint64(8 * c)) & np.uint64(0xFF) for c in range(8)], axis=1)


# =============================================================== cycle model (sequencer + DMA + DRAM)
LAT21 = dict(F_FETCH=4, DMA_POP=1, DMA_FIN=1, DMA_IDLE=1)


def compute_body_cycles(u, variant="B"):
    """Cycles of a compute descriptor after its 4 fetch cycles (no waits)."""
    op = u["op"]
    if op in (0, 3) and not u["packed"]:
        s = 2 if u["stride2"] else 1
        kk = 5 if u["k5"] else 3
        Ho = (u["H"] + u["pad_t"] + 2 * u["pad_t2"] + u["pad_b"] + 2 * u["pad_b2"] - kk) // s + 1
        Wo = (u["W"] + u["pad_l"] + 2 * u["pad_l2"] + u["pad_r"] + 2 * u["pad_r2"] - kk) // s + 1
        c = cycle_model.layer_cycles(dict(op="DW" if op == 3 else "CONV", H=Ho, W=Wo, Cin=u["Cin"], Cout=u["Cout"],
                                          pad=1, k=kk), variant=variant, cols=8)
    elif op == 0:
        c = cycle_model.layer_cycles(dict(op="CONV", H=u["H"], W=u["W"], Cin=u["Cin"], Cout=u["Cout"], pad=1, packed=1),
                                     variant=variant, cols=8)
    elif op == 2:
        c = cycle_model.layer_cycles(dict(op="FC", H=1, W=1, Cin=u["Cin"], Cout=u["Cout"]), variant=variant, cols=8)
    elif op == 4:
        c = cycle_model.layer_cycles(dict(op="ADD", H=u["H"], W=u["W"], Cin=u["Cin"]), variant=variant, cols=8)
    elif op in (5, 6, 7):
        # v2.2: LUT / BIN (squeeze-and-excite MUL) / MEAN on the VPU (compiler/vit_compile.py LAT_V2)
        c = layer_cycles_v2(dict(u, op=op), variant)
    else:
        raise ValueError(op)
    return c["total"] - LAT21["F_FETCH"], c


def dma_bursts(dram, n):
    out = []
    while n:
        b = min(n, BURST - dram % BURST)
        out.append(b)
        dram += b
        n -= b
    return out


def dma_duration(u, lat, ival):
    """Cycles from the engine's pop cycle p to the cycle the command's completion is visible (cnt decremented):
    returns fin - p where fin = cycle of S_FIN. Mirror of rtl/dma_engine.sv with the harness DRAM model."""
    t = 1                       # S_ADDR of the first burst at p + 1
    for b in dma_bursts(u["dma_dram"], u["dma_len"]):
        if u["dma_dir"] == 0:
            # AR handshake at t, beat k at t + lat + k*ival, last beat at e; next S_ADDR at e + 1
            t = t + lat + (b - 1) * ival + 1
        else:
            t = _write_burst(t, b, lat, ival)
    return t                    # S_FIN at p + t


def _write_burst(a, n, lat, ival):
    """Cycle-level mirror of the W path: AW handshake at a, S_WR from a+1 with a 4-entry read-ahead queue,
    DRAM accepts one W beat every ival cycles (first at a+1 or later), B response lat cycles after the last
    beat, S_ADDR / S_FIN at B + 1."""
    c = a + 1
    rd = 0          # SRAM reads issued
    infl = 0        # read issued in the previous cycle (data arrives this cycle)
    q = 0           # queue entries (registered)
    sent = 0
    w_ok = a + 1    # DRAM wready from this cycle on
    last = None
    while True:
        wvalid = q > 0
        fire = wvalid and c >= w_ok
        issue = rd < n and (q + infl) < 3
        # next state
        nq = q + (1 if infl else 0) - (1 if fire else 0)
        if fire:
            sent += 1
            w_ok = c + ival
            if sent == n:
                last = c
                break
        infl = 1 if issue else 0
        rd += 1 if issue else 0
        q = nq
        c += 1
    b = last + lat          # bvalid; bready = 1
    return b + 1


def program_timing(P, lat=8, ival=1, variant="B"):
    """Per-descriptor PERF_LAYER cycles (== RTL) for a fixed-latency DRAM: latency lat cycles, one beat per
    ival cycles. Returns (cycles list, details). lat >= 1 and ival >= 1: the harness DRAM answers a handshake at
    the earliest one cycle later, so lat = 0 behaves like lat = 1 on RTL (v2.1 review R3)."""
    if lat < 1 or ival < 1:
        raise ValueError(f"DRAM latency / beat interval must be >= 1 (got {lat}, {ival})")
    us = [unpack21(v) for v in P.descs]
    t = 0                      # start cycle of the current descriptor (S_LF0)
    pushes = []                # push cycle of each DMA command
    pops = []
    fins = []                  # completion visible at fin+1 (cnt decrements at the end of the S_FIN cycle)
    free = 0                   # first cycle the engine is in S_IDLE again
    out = []
    det = []

    def engine_until(cyc):
        """Schedule pops of pushed commands whose pop cycle is < cyc (lazy, in order)."""
        nonlocal free
        while len(pops) < len(pushes):
            k = len(pops)
            p = max(pushes[k] + 1, free)
            if p >= cyc:
                break
            pops.append(p)
            f = p + dma_duration(us_dma[k], lat, ival)
            fins.append(f)
            free = f + 1

    def cnt_at(c):
        """outstanding (registered) at cycle c: pushes at < c minus completions with fin < c."""
        engine_until(c + 1)
        return sum(1 for x in pushes if x < c) - sum(1 for f in fins if f < c)

    def fifo_at(c):
        engine_until(c + 1)
        return sum(1 for x in pushes if x < c) - sum(1 for p in pops if p < c)

    us_dma = []
    for u in us:
        lf3 = t + 3
        c = lf3
        if u["wait_en"]:
            while cnt_at(c) > u["wait_n"]:
                c += 1
        if u["op"] == OPC["DMA"]:
            while fifo_at(c) >= QDEPTH:
                c += 1
            us_dma.append(u)
            pushes.append(c)
            tot = c - t + 1
            det.append(dict(stall=c - lf3, body=0))
        else:
            body, _ = compute_body_cycles(u, variant)
            tot = (c - t + 1) + body
            det.append(dict(stall=c - lf3, body=body))
        out.append(tot)
        t += tot
    engine_until(1 << 60)
    return out, dict(det=det, pushes=pushes, pops=pops, fins=fins, total=t)
