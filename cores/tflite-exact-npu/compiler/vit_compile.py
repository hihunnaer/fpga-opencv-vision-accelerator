"""v2.0 compiler back end for graph programs (Net-ViT): layout via index maps, 256-bit descriptors, images,
a tiled executor of the emitted binary images and the cycle model of the v2.0 ops (docs/spec.md §8).

Layout. Every activation lives in a *storage* tensor: R rows (tokens / pixels) x C channels in HWC8 words
(word = row*CG + ch//8, lane ch%8, a = q + 128). Each TFLite tensor is described by an *index map*: an integer
array of the tensor's shape whose entries are flat storage indices (row*CG*8 + ch). RESHAPE and TRANSPOSE only
rewrite the index map (no data movement, no descriptor). Each consuming op checks that the index map has the
strided pattern its hardware addressing supports and derives (offset, stride) from it.

Hardware layers (op code, low 128 bits = v1.4 format, bits 128..255 = v2.0 extension, zero for CNN programs):
  0 PW   1x1 MAC layer over R rows (FC per token, patch embedding after the patch loader, BATCH_MATMUL)
         ext: src_stride / dst_stride (words per row), act_kt_mod (activation K-tile index modulo: the
         zero-point correction tiles of BATCH_MATMUL re-read the same activation words)
  2 FC   M = 1 FC (classifier head -> RESULT)
  4 ADD  v1.4 residual ADD (same shapes)
  5 LUT  VPU elementwise int8 -> int8 table (GELU, RSQRT, ADD/MUL with a scalar constant)
  6 BIN  VPU ADD / SUB / MUL with broadcast of operand 2 (full, per-row lane 0, per-channel constant row)
  7 MEAN VPU reduction over the channels of each row, or over the rows of each channel
  8 SMAX VPU SOFTMAX over contiguous word-aligned channel segments (gemmlowp fixed point, exp table)
  9 WCOPY copy an activation operand from ASRAM into WSRAM weight tiles (straight or 8x8 transposed), append
        constant -zp_w tiles (row-sum zero-point correction on the array) and write per-column biases
        bias_j = (128 + zp_a) * (K*zp_w - sum_k q_w[j,k]) into PSRAM (column-sum zero-point correction)
"""
from __future__ import annotations

import numpy as np

from compiler.emit import ASRAM_DEPTH, CompileError, _pack8, cg, pack_param
from compiler.tflite_graph import parse_graph
from golden import int_ref as R

WSRAM_DEPTH_V2 = 8192
PSRAM_DEPTH_V2 = 2048
DESC_DEPTH_V2 = 128
LUT_SLOTS = 16

OPC = dict(PW=0, FC=2, ADD=4, LUT=5, BIN=6, MEAN=7, SMAX=8, WCOPY=9)
OPN = {v: k for k, v in OPC.items()}
DSTC = {"A": 0, "B": 1, "RESULT": 2}

# (name, lsb, width, signed)
FIELDS = [
    ("op", 0, 4, 0), ("pad", 4, 1, 0), ("relu", 5, 1, 0), ("src_bank", 6, 1, 0), ("dst", 7, 2, 0),
    ("round_mode", 9, 1, 0), ("packed", 10, 1, 0), ("H", 16, 8, 0), ("W", 24, 8, 0), ("Cin", 32, 12, 0),
    ("Cout", 44, 12, 0), ("zp_out", 56, 8, 1), ("act_min", 64, 8, 1), ("w_base_lo", 72, 12, 0),
    ("p_base_lo", 84, 7, 0), ("n_classes", 92, 5, 0), ("src_off", 97, 11, 0), ("dst_off", 108, 11, 0),
    ("src2_bank", 119, 1, 0),
    # ---- v2.0 extension
    ("ext", 15, 1, 0), ("w_base", 129, 13, 0), ("p_base", 142, 11, 0), ("src_stride", 153, 4, 0),
    ("dst_stride", 157, 4, 0), ("src2_off", 161, 11, 0), ("src2_mode", 172, 2, 0), ("sub_op", 174, 2, 0),
    ("lut_slot", 176, 5, 0), ("act_kt_mod", 181, 4, 0), ("seg_words", 185, 4, 0), ("seg_len", 189, 6, 0),
    ("mean_axis", 195, 1, 0), ("wc_transpose", 196, 1, 0), ("wc_zpa", 197, 9, 0), ("wc_negzw", 206, 8, 1),
    ("wc_K", 214, 8, 0), ("wc_N", 222, 8, 0), ("loader_mode", 230, 2, 0), ("patch", 232, 4, 0),
    ("p_tmpl", 236, 11, 0), ("exp_slot", 247, 2, 0),
    # descriptor 0 in patch-loader mode (a PW layer, WCOPY fields unused): image geometry for the loader
    ("img_h", 214, 8, 0), ("img_w", 222, 8, 0),
]
ALIASES = {"img_h": "wc_K", "img_w": "wc_N"}
EXP_SLOTS = 4


def pack_desc2(d):
    v = 0
    for name, lsb, w, sg in FIELDS:
        if name in ALIASES and d.get(ALIASES[name], 0) and d.get(name, 0):
            raise CompileError(f"descriptor fields {name} and {ALIASES[name]} overlap")
        x = int(d.get(name, 0))
        lo, hi = (-(1 << (w - 1)), (1 << (w - 1)) - 1) if sg else (0, (1 << w) - 1)
        if not lo <= x <= hi:
            raise CompileError(f"descriptor field {name} = {x} outside [{lo}, {hi}]")
        v |= (x & ((1 << w) - 1)) << lsb
    return v


def unpack_desc2(v):
    d = {}
    for name, lsb, w, sg in FIELDS:
        x = (v >> lsb) & ((1 << w) - 1)
        if sg and x >= (1 << (w - 1)):
            x -= 1 << w
        d[name] = x
    return d


def _req(c, msg):
    if not c:
        raise CompileError(msg)


class Storage:
    def __init__(self, sid, R_, C, const=None):
        self.sid, self.R, self.C, self.CG = sid, R_, C, cg(C)
        self.words = R_ * self.CG
        self.bank = None
        self.off = None
        self.const = const            # (R, C) int8 values for constant tensors (preloaded with the program)

    def base_map(self):
        return np.arange(self.R)[:, None] * self.CG * 8 + np.arange(self.C)[None, :]


def _rows_pattern(idx2):
    """idx2 (M, K) flat storage indices. Returns (word offset, row stride in words) if idx2[m, k] =
    base + m*stride*8 + k with base word aligned, else None."""
    M, K = idx2.shape
    base = int(idx2[0, 0])
    if base % 8:
        return None
    stride8 = int(idx2[1, 0] - idx2[0, 0]) if M > 1 else 0
    exp = base + np.arange(M)[:, None] * stride8 + np.arange(K)[None, :]
    if not np.array_equal(idx2, exp) or stride8 % 8:
        return None
    return base // 8, stride8 // 8


class VitProgram:
    def __init__(self):
        self.descs, self.dicts, self.wsram, self.psram = [], [], [], []
        self.lut = np.zeros((LUT_SLOTS, 256), np.int64)
        self.n_lut = 0
        self.exp = np.zeros((EXP_SLOTS, 256), np.int64)
        self.n_exp = 0
        self.consts = []          # (bank, off, words (n, 8) u8)
        self.layer_of_op = {}     # tflite op idx -> index of the hw layer that writes its output
        self.views = {}           # tflite tensor -> (sid, idx map)
        self.storages = {}


def compile_graph(G):
    T = G["tensors"]
    P = VitProgram()
    st = P.storages
    views = P.views
    nsid = [0]

    def new_storage(R_, C, const=None):
        s = Storage(nsid[0], R_, C, const)
        st[s.sid] = s
        nsid[0] += 1
        return s

    # ---- constant activation operands (broadcast ADD/MUL operands with more than one element)
    def const_view(t):
        if t in views:
            return views[t]
        data = T[t]["data"].astype(np.int64)
        shp = T[t]["shape"]
        C = shp[-1]
        R_ = int(np.prod(shp[:-1])) if len(shp) > 1 else 1
        s = new_storage(R_, C, const=data.reshape(R_, C))
        views[t] = (s.sid, s.base_map().reshape(shp) if len(shp) > 1 else s.base_map().reshape(-1))
        return views[t]

    # ---- pass 1: layouts and hardware layer list (abstract), liveness
    layers = []      # dicts: kind, reads [sid], writes sid, + fields
    tin = G["input"]
    first_reads = {}
    for P_ in G["ops"]:
        op = P_["op"]
        out = P_["out"]
        oshape = P_["out_shape"]
        if op == "CONV_2D":
            _req(P_["x"] == tin and len(layers) == 0, "CONV_2D only as the patch embedding on the image")
            w = P_["w"]
            Co, kh, kw, Ci = w.shape
            _req(kh == kw and P_["stride"] == (kh, kw) and Ci == 1, "patch embedding: PxP stride P, Cin = 1")
            Hi, Wi = G["input_hw"]
            _req(Hi % kh == 0 and Wi % kw == 0, "image size must be a multiple of the patch size")
            _req(kh <= 8, "patch size must be <= 8 (one ASRAM word per patch row)")
            Rr = (Hi // kh) * (Wi // kw)
            # patch loader layout: patch p, patch row ky -> word p*P + ky, lane kx (lanes >= P are 0), so the
            # loader writes one whole word per P pixels of an image row; tap (ky, kx) = channel ky*8 + kx
            K = kh * 8
            wp = np.zeros((Co, K), np.int64)
            for ky in range(kh):
                wp[:, ky * 8:ky * 8 + kw] = w[:, ky, :, 0]
            src = new_storage(Rr, K)
            o = new_storage(Rr, Co)
            layers.append(dict(kind="PW", src=src.sid, dst=o.sid, reads=[src.sid], P=P_, K=K, M=Rr,
                               src_stride=src.CG, w=wp, zp_in=-128, round_mode=0, loader=kh,
                               img=(Hi, Wi)))
            views[out] = (o.sid, o.base_map().reshape(oshape))
        elif op in ("RESHAPE", "TRANSPOSE"):
            sid, idx = views[P_["x"]]
            views[out] = (sid, idx.reshape(oshape) if op == "RESHAPE" else np.transpose(idx, P_["perm"]))
        elif op == "FULLY_CONNECTED":
            sid, idx = views[P_["x"]]
            K = P_["w"].shape[1]
            idx2 = idx.reshape(-1, K)
            pat = _rows_pattern(idx2)
            _req(pat is not None, f"op {P_['idx']}: FC input layout is not row-strided")
            Mr = idx2.shape[0]
            last = P_ is G["ops"][-1]
            o = None if (last and Mr == 1) else new_storage(Mr, P_["w"].shape[0])
            layers.append(dict(kind="FC" if o is None else "PW", src=sid, src_word=pat[0],
                               src_stride=pat[1] or cg(K), dst=None if o is None else o.sid, reads=[sid], P=P_, K=K,
                               M=Mr, w=P_["w"], zp_in=P_["zp_in"], round_mode=R.VIT_ROUND["FULLY_CONNECTED"]))
            if o is not None:
                views[out] = (o.sid, o.base_map().reshape(oshape))
        elif op == "BATCH_MATMUL":
            _req(not P_["adj_x"] and not P_["adj_y"], "BATCH_MATMUL adj_x / adj_y not supported")
            sa, ia = views[P_["a"]]
            sb, ib = views[P_["b"]]
            _req(ia.ndim == 4 and ia.shape[0] == 1, "BATCH_MATMUL: [1, heads, M, K] operands expected")
            Hh, Mr, K = ia.shape[1:]
            N = ib.shape[-1]
            _req(N % 8 == 0, "BATCH_MATMUL: N must be a multiple of 8 (head blocks are word aligned)")
            o = new_storage(Mr, Hh * N)
            for h in range(Hh):
                pa = _rows_pattern(ia[0, h])
                _req(pa is not None, "BATCH_MATMUL: activation operand layout")
                pb_s = _rows_pattern(ib[0, h])                 # b[k, n] = base + k*stride*8 + n: straight
                pb_t = _rows_pattern(ib[0, h].T)               # b[k, n] = base + n*stride*8 + k: transposed
                _req(pb_s is not None or pb_t is not None, "BATCH_MATMUL: weight operand layout")
                tr = pb_s is None
                pb = pb_t if tr else pb_s
                layers.append(dict(kind="WCOPY", src=sb, src_word=pb[0], src_stride=pb[1], transpose=int(tr),
                                   K=K, N=N, reads=[sb], P=P_, h=h))
                layers.append(dict(kind="MM", src=sa, src_word=pa[0], src_stride=pa[1] or cg(K), dst=o.sid,
                                   dst_word=h * N // 8, dst_stride=o.CG, reads=[sa], P=P_, K=K, N=N, M=Mr, h=h,
                                   last_head=h == Hh - 1))
            omap = np.zeros((1, Hh, Mr, N), np.int64)
            for h in range(Hh):
                omap[0, h] = np.arange(Mr)[:, None] * o.CG * 8 + h * N + np.arange(N)[None, :]
            views[out] = (o.sid, omap)
        elif op in ("GELU", "RSQRT") or (op in ("ADD", "SUB", "MUL") and any(
                T[t]["data"] is not None and T[t]["data"].size == 1 for t in (P_["a"], P_["b"]))):
            x = P_["x"] if op in ("GELU", "RSQRT") else (P_["a"] if T[P_["b"]]["data"] is not None else P_["b"])
            sid, idx = views[x]
            s = st[sid]
            o = new_storage(s.R, s.C)
            layers.append(dict(kind="LUT", src=sid, dst=o.sid, reads=[sid], P=P_, lut=_lut_for(G, P_, x)))
            views[out] = (o.sid, idx)
        elif op in ("ADD", "SUB", "MUL"):
            a, b = P_["a"], P_["b"]
            ta = views[a] if T[a]["data"] is None else const_view(a)
            tb = views[b] if T[b]["data"] is None else const_view(b)
            full_a = tuple(T[a]["shape"]) == tuple(oshape)
            swap = False
            if not full_a:
                _req(op != "SUB", "SUB with a broadcast first operand not supported")
                ta, tb, swap = tb, ta, True
            sa, ia = ta
            sb, ib = tb
            s = st[sa]
            ia_f = ia.reshape(oshape)
            _req(_rows_pattern(ia_f.reshape(-1, s.C)) == (0, s.CG),
                 "elementwise operand must be a whole storage tensor")
            # What the hardware reads for each output element (storage-local flat index into src2), per mode:
            # mode 0 word i (same element), mode 1 word row lane 0, mode 2 word (i % CG) i.e. the channel.
            # The operand's broadcast index map must equal that exactly, else the compiler refuses.
            try:
                ib_full = np.broadcast_to(ib, oshape)
            except ValueError:
                raise CompileError(f"op {P_['idx']}: unsupported broadcast {T[a]['shape']} x {T[b]['shape']}")
            row_of = ia_f // (s.CG * 8)
            chan_of = ia_f % (s.CG * 8)
            if tuple(ib.shape) == tuple(oshape) and np.array_equal(ib, ia_f) and st[sb].R == s.R and st[sb].C == s.C:
                mode = 0                                    # same layout, full shape
            elif np.array_equal(ib_full, row_of * 8):
                mode = 1                                    # one value per row (word = row, lane 0)
            elif np.array_equal(ib_full, chan_of) and st[sb].R == 1:
                mode = 2                                    # one constant row, broadcast over rows
            else:
                raise CompileError(f"op {P_['idx']}: unsupported broadcast {T[a]['shape']} x {T[b]['shape']}")
            o = new_storage(s.R, s.C)
            layers.append(dict(kind="ADD" if (op == "ADD" and mode == 0) else "BIN", src=sa, src2=sb, mode=mode,
                               dst=o.sid, reads=[sa, sb], P=P_, swap=swap, sub=op == "SUB", mul=op == "MUL"))
            views[out] = (o.sid, ia_f)
        elif op == "MEAN":
            sid, idx = views[P_["x"]]
            s = st[sid]
            _req(_rows_pattern(idx.reshape(-1, s.C)) == (0, s.CG), "MEAN input must be a whole storage tensor")
            ax = P_["axes"]
            nd = idx.ndim
            if ax == [nd - 1]:
                o = new_storage(s.R, 1)
                axis = 0
            elif ax == [nd - 2] and idx.shape[nd - 1] == s.C:
                o = new_storage(1, s.C)
                axis = 1
            else:
                raise CompileError(f"MEAN over axes {ax} not supported")
            layers.append(dict(kind="MEAN", src=sid, dst=o.sid, reads=[sid], P=P_, axis=axis))
            views[out] = (o.sid, o.base_map().reshape(oshape))
        elif op == "SOFTMAX":
            sid, idx = views[P_["x"]]
            s = st[sid]
            L = idx.shape[-1]
            seg2 = idx.reshape(-1, L)
            segs = np.sort(seg2[:, 0])
            _req(L % 8 == 0 and s.C % L == 0 and np.array_equal(seg2 - seg2[:, :1], np.tile(np.arange(L), (len(seg2), 1)))
                 and np.array_equal(segs, np.arange(len(segs)) * L),
                 "SOFTMAX segments must be word aligned, contiguous and tile the storage tensor")
            o = new_storage(s.R, s.C)
            layers.append(dict(kind="SMAX", src=sid, dst=o.sid, reads=[sid], P=P_, L=L, nseg=len(segs)))
            views[out] = (o.sid, idx)
        else:
            raise CompileError(f"op {op} not handled by the v2.0 compiler")
    # ---- liveness: last layer index reading each storage
    last_use = {}
    for li, L in enumerate(layers):
        for s in L["reads"]:
            last_use[s] = li
    # ---- placement (lowest free offset, other bank than the first input preferred)
    live = []   # (bank, off, words, sid)
    src0 = st[layers[0]["src"]]          # the image loader's region (bank A @ 0)
    src0.bank, src0.off = 0, 0
    live.append((0, 0, src0.words, src0.sid))
    for s in st.values():
        if s.const is not None:
            b, off = _place2(s.words, live, 1)
            s.bank, s.off = b, off
            live.append((b, off, s.words, s.sid))
            words = np.zeros((s.words, 8), np.int64)
            flat = np.zeros((s.R, s.CG * 8), np.int64)
            flat[:, :s.C] = s.const + 128
            words[:] = flat.reshape(-1, 8)
            P.consts.append((b, off, words))
    for li, L in enumerate(layers):
        if L.get("dst") is not None and st[L["dst"]].bank is None:
            s = st[L["dst"]]
            pref = 1 - st[L["src"]].bank
            b, off = _place2(s.words, live, pref)
            s.bank, s.off = b, off
            live.append((b, off, s.words, s.sid))
        live = [x for x in live if st[x[3]].const is not None or last_use.get(x[3], -1) > li
                or (L.get("dst") is not None and x[3] == L["dst"])]
    # ---- pass 2: emit
    P.sid_writer = {}
    for li, L in enumerate(layers):
        _emit(P, G, L, st)
        P.layer_of_op[L["P"]["idx"]] = len(P.dicts) - 1
        if L.get("dst") is not None:
            P.sid_writer[L["dst"]] = len(P.dicts) - 1
    _req(len(P.dicts) <= DESC_DEPTH_V2, f"too many layers ({len(P.dicts)} > {DESC_DEPTH_V2})")
    # WCOPY / BATCH_MATMUL scratch regions (one each, reused) are appended at the end of WSRAM / PSRAM
    for d in P.dicts:
        if d.get("_wscr"):
            d["w_base"] = len(P.wsram)
            d["p_base"] = len(P.psram)
        d["w_base_lo"] = d.get("w_base_lo", d.get("w_base", 0) & 0xFFF) if d["kind"] == "ADD" else d.get("w_base", 0) & 0xFFF
        d["p_base_lo"] = d.get("p_base", 0) & 0x7F
    wsz = max([d["_wwords"] for d in P.dicts if d.get("_wscr")] + [0])
    psz = max([d["_pwords"] for d in P.dicts if d.get("_wscr")] + [0])
    P.wscratch = (len(P.wsram), wsz)
    P.pscratch = (len(P.psram), psz)
    P.wsram += [0] * wsz
    P.psram += [pack_param(0, 1 << 30, 0)] * psz
    _req(len(P.wsram) <= WSRAM_DEPTH_V2, f"WSRAM overflow {len(P.wsram)}")
    _req(len(P.psram) <= PSRAM_DEPTH_V2, f"PSRAM overflow {len(P.psram)}")
    P.descs = [pack_desc2(d) for d in P.dicts]
    for d, v in zip(P.dicts, P.descs):
        u = unpack_desc2(v)
        rev = {b: a for a, b in ALIASES.items()}
        assert all(u[k] == int(d.get(k, 0)) or u[k] == int(d.get(ALIASES.get(k, rev.get(k, k)), 0))
                   for k, *_ in FIELDS)
    return P


def _place2(words, live, prefer):
    for b in (prefer, 1 - prefer):
        cands = sorted({0} | {o + n for (bb, o, n, _) in live if bb == b})
        for off in cands:
            if off + words <= ASRAM_DEPTH and not any(bb == b and off < o + n and o < off + words
                                                      for (bb, o, n, _) in live):
                return b, off
    raise CompileError(f"activation planning failed for {words} words")


def _lut_for(G, P_, x):
    """256-entry table of a single-input elementwise op: GELU/RSQRT read out of the interpreter; ADD/MUL with a
    scalar constant evaluated with int_ref arithmetic AND read out of the interpreter (must agree)."""
    from golden.tflite_oneop import read_lut
    from compiler.tflite_graph import ELEMENTWISE_LUT_OPS
    if P_["op"] in ELEMENTWISE_LUT_OPS:
        return P_["lut"]
    T = G["tensors"]
    q = np.arange(-128, 128, dtype=np.int64)
    other = P_["b"] if P_["a"] == x else P_["a"]
    c = np.full(256, int(T[other]["data"].reshape(-1)[0]), np.int64)
    a_, b_ = (q, c) if P_["a"] == x else (c, q)
    lut = R.g_mul(a_, b_, P_) if P_["op"] == "MUL" else R.g_addsub(a_, b_, P_, sub=P_["op"] == "SUB")
    ref = read_lut(G["blob"], P_["idx"])
    _req(np.array_equal(lut, ref), f"op {P_['idx']}: int_ref scalar-constant table != interpreter table")
    return lut


def _wtiles(wmat, NT, KT):
    """wmat (N, K) int -> FC-style tiles: tile (nt, kt) word r byte c = W[nt*8+c][kt*8+r]."""
    N, K = wmat.shape
    wp = np.zeros((NT * 8, KT * 8), np.int64)
    wp[:N, :K] = wmat
    return [_pack8(wp[nt * 8:nt * 8 + 8, kt * 8 + r]) for nt in range(NT) for kt in range(KT) for r in range(8)]


def _emit(P, G, L, st):
    k = L["kind"]
    Pp = L["P"]
    s_src = st[L["src"]]
    d = dict(ext=1, op=OPC[k if k != "MM" else "PW"], src_bank=s_src.bank, src_off=s_src.off + L.get("src_word", 0))
    if L.get("dst") is not None and k != "WCOPY":
        s_dst = st[L["dst"]]
        d.update(dst="AB"[s_dst.bank], dst_off=s_dst.off + L.get("dst_word", 0))
    d["dst"] = DSTC[d.get("dst", "A")] if k not in ("FC",) else DSTC["RESULT"]
    if k in ("PW", "FC"):
        w = np.asarray(L["w"], np.int64)
        N, K = w.shape
        KT, NT = cg(K), cg(N)
        bias = np.asarray(Pp["bias"], np.int64) - (128 + int(L["zp_in"])) * w.sum(axis=1)   # fold input offset
        _req(np.all(np.abs(bias) + K * 255 * 127 < (1 << 31)), "folded bias exceeds the s32 accumulator range")
        shifts = np.asarray(Pp["shift"], np.int64)
        _req(np.all(shifts <= 0) and np.all(shifts >= -31), "MAC output shift must be in [-31, 0]")
        d.update(w_base=len(P.wsram), p_base=len(P.psram), Cin=K, Cout=N, zp_out=Pp["zp_out"],
                 act_min=Pp["act_min"], round_mode=L["round_mode"], H=L["M"], W=1, pad=1, packed=1,
                 src_stride=L["src_stride"], dst_stride=0 if k == "FC" else st[L["dst"]].CG)
        if k == "FC":
            d.update(H=1, W=1, pad=0, packed=0, n_classes=N, dst_off=0)
            _req(N <= 16, "RESULT path supports <= 16 classes")
        if "loader" in L:
            d.update(loader_mode=2, patch=L["loader"], H=L["img"][0] // L["loader"], W=L["img"][1] // L["loader"],
                     img_h=L["img"][0], img_w=L["img"][1])
        P.wsram += _wtiles(w, NT, KT)
        for c in range(NT * 8):
            P.psram.append(pack_param(int(bias[c]), int(Pp["M"][c]), int(-shifts[c])) if c < N
                           else pack_param(0, 1 << 30, 0))
    elif k == "WCOPY":
        K, N = L["K"], L["N"]
        KT, NT = cg(K), cg(N)
        za = Pp["zp_a"]
        zw = Pp["zp_b"]
        _req(-127 <= -zw <= 127, "BATCH_MATMUL weight operand zero point -128 cannot be corrected with int8 tiles")
        _req(K % 8 == 0 and N % 8 == 0, "BATCH_MATMUL: K and N must be multiples of 8 (whole 8x8 tiles)")
        _req(-31 <= Pp["shift"] <= 0, "BATCH_MATMUL output shift must be in [-31, 0]")
        # PSRAM: NT*8 column entries (written by WCOPY at run time) + 1 template {B0, M, rs}
        d.update(src_stride=L["src_stride"], wc_transpose=L["transpose"], wc_zpa=128 + za, wc_negzw=-zw,
                 wc_K=K, wc_N=N, Cin=K, Cout=N, _wscr=1, _pscr=1, _pscr_off=0,
                 _wwords=NT * 2 * KT * 8, _pwords=NT * 8, p_tmpl=len(P.psram))
        P.psram.append(pack_param((128 + za) * K * zw, int(Pp["M"]), int(-Pp["shift"])))   # {B0, M, rs}
    elif k == "MM":
        K, N = L["K"], L["N"]
        KT, NT = cg(K), cg(N)
        d.update(Cin=16 * KT, Cout=N, zp_out=Pp["zp_out"], act_min=Pp["act_min"], round_mode=R.VIT_ROUND["BATCH_MATMUL"],
                 H=L["M"], W=1, pad=1, packed=1, src_stride=L["src_stride"], dst_stride=L["dst_stride"],
                 act_kt_mod=KT, _wscr=1, _pscr=1, _pscr_off=0, _wwords=0, _pwords=0)
    elif k == "LUT":
        _req(P.n_lut < LUT_SLOTS, "LUT slots exhausted")
        P.lut[P.n_lut] = L["lut"]
        d.update(lut_slot=P.n_lut, H=s_src.R, W=1, Cin=s_src.C, Cout=s_src.C)
        P.n_lut += 1
    elif k in ("ADD", "BIN"):
        s2 = st[L["src2"]]
        a_off, b_off = (Pp["off2"], Pp["off1"]) if L["swap"] else (Pp["off1"], Pp["off2"])
        d.update(H=s_src.R, W=1, Cin=s_src.C, Cout=s_src.C, zp_out=Pp["zp_out"], act_min=Pp["act_min"],
                 src2_bank=s2.bank, src2_off=s2.off, src2_mode=L["mode"], p_base=len(P.psram),
                 sub_op=2 if L["mul"] else (1 if L["sub"] else 0))
        if L["mul"]:
            _req(-31 <= Pp["shift"] <= 0, "MUL output shift must be in [-31, 0]")
            P.psram += [pack_param(0, int(Pp["M"]), int(-Pp["shift"]))] * 8
            P.psram.append(pack_param(-128 + int(a_off), 0, 0))
            P.psram.append(pack_param(-128 + int(b_off), 0, 0))
        else:
            M1, e1, M2, e2 = ((Pp["M2"], Pp["e2"], Pp["M1"], Pp["e1"]) if L["swap"]
                              else (Pp["M1"], Pp["e1"], Pp["M2"], Pp["e2"]))
            for e in (e1, e2):
                _req(-27 <= e <= 0, "ADD/SUB input shift outside [-27, 0]")
            _req(-31 <= Pp["eo"] <= 0, "ADD/SUB output shift outside [-31, 0]")
            P.psram += [pack_param(0, int(Pp["Mo"]), int(-Pp["eo"]))] * 8
            P.psram.append(pack_param(-128 + int(a_off), int(M1), int(-e1)))
            P.psram.append(pack_param(-128 + int(b_off), int(M2), int(-e2)))
        P.psram += [pack_param(0, 1 << 30, 0)] * 6
        if k == "ADD":     # v1.4 ADD descriptor: operand 2 offset also in w_base_lo
            d["w_base_lo"] = s2.off
    elif k == "MEAN":
        n = s_src.C if L["axis"] == 0 else s_src.R
        M, sh = R.mean_multiplier(Pp["M"], Pp["shift"], n)
        _req(-31 <= sh <= 0, "MEAN output shift must be in [-31, 0]")
        d.update(H=s_src.R, W=1, Cin=s_src.C, Cout=1 if L["axis"] == 0 else s_src.C, zp_out=Pp["zp_out"],
                 act_min=-128, mean_axis=L["axis"], p_base=len(P.psram))
        P.psram.append(pack_param(-n * (128 + int(Pp["zp_in"])), M, -sh))
    elif k == "SMAX":
        # exp(-idx) table (Q0.31) in the EXP RAM; entries below diff_min are 0, which makes the diff_min test
        # of the reference kernel implicit (an entry of 0 adds nothing to the sum and gives output -128)
        _req(P.n_exp < EXP_SLOTS, "EXP RAM slots exhausted")
        exp_tab, _ = R.softmax_exp_table(Pp)
        P.exp[P.n_exp] = exp_tab
        _req(L["L"] % 8 == 0 and 1 <= L["L"] // 8 <= 15, "SOFTMAX segment length must be 8..120, multiple of 8")
        # the segment length is seg_words * 8 everywhere (RTL and executor); seg_len is informational only (low 6 bits)
        d.update(H=s_src.R, W=1, Cin=s_src.C, Cout=s_src.C, exp_slot=P.n_exp, seg_words=L["L"] // 8,
                 seg_len=L["L"] & 63)
        P.n_exp += 1
    else:
        raise CompileError(k)
    d["kind"] = k
    P.dicts.append(d)


# =============================================================== tiled executor of the emitted images
def _s8(b):
    return np.where(b >= 128, b - 256, b)


def _param(psram, p):
    v = psram[p]
    bias = v & 0xFFFFFFFF
    bias = bias - (1 << 32) if bias >= (1 << 31) else bias
    return bias, (v >> 32) & 0x7FFFFFFF, (v >> 63) & 0x1F


class VitMachine:
    """Executes the emitted descriptor words / WSRAM / PSRAM / LUT / constant images word by word."""

    def __init__(self, P):
        self.descs = [unpack_desc2(v) for v in P.descs]
        self.wsram = list(P.wsram)
        self.psram = list(P.psram)
        self.lut = P.lut.copy()
        self.exp = P.exp.copy()
        self.bank = [np.zeros((ASRAM_DEPTH, 8), np.int64), np.zeros((ASRAM_DEPTH, 8), np.int64)]
        for b, off, words in P.consts:
            self.bank[b][off:off + len(words)] = words

    def load_image(self, img):
        d0 = self.descs[0]
        a = np.asarray(img, np.int64)
        if d0["loader_mode"] == 2:      # patch loader: patch p, patch row ky -> word p*P + ky, lane kx
            Pz = d0["patch"]
            H, W = d0["img_h"], d0["img_w"]
            assert a.shape == (H, W)
            pt = a.reshape(H // Pz, Pz, W // Pz, Pz).transpose(0, 2, 1, 3)        # (py, px, ky, kx)
            buf = np.zeros((H // Pz, W // Pz, Pz, 8), np.int64)
            buf[..., :Pz] = pt
            n = (H // Pz) * (W // Pz) * Pz
            self.bank[0][:n] = buf.reshape(-1, 8)
        else:
            raise ValueError("v2.0 graph programs use the patch loader")

    def run_layer(self, li):
        d = self.descs[li]
        op = OPN[d["op"]]
        return getattr(self, "_" + op.lower())(d) if op != "FC" else self._pw(d)

    def run(self, num_layers=None):
        res = None
        for li in range(len(self.descs[:num_layers])):
            r = self.run_layer(li)
            res = r if r is not None else res
        return res

    # ---- helpers
    def _src(self, d):
        return self.bank[d["src_bank"]]

    def _dst(self, d):
        return self.bank[d["dst"]]

    def _w_tile(self, addr):
        t = np.zeros((8, 8), np.int64)
        for r in range(8):
            v = self.wsram[addr + r]
            for c in range(8):
                t[r, c] = (v >> (8 * c)) & 0xFF
        return _s8(t)

    def _pw(self, d):
        """1x1 MAC layer (PW / FC / BATCH_MATMUL), the CONV loop nest with KT = CGi (Cin field) and strides."""
        M = d["H"] * d["W"]
        KT, NT = cg(d["Cin"]), cg(d["Cout"])
        src = self._src(d)
        sstr = d["src_stride"] or KT
        res = np.zeros(NT * 8, np.int64)
        ms = np.arange(M)
        for nt in range(NT):
            acc = np.zeros((M, 8), np.int64)
            for kt in range(KT):
                w = self._w_tile(d["w_base"] + (nt * KT + kt) * 8)
                ka = kt % d["act_kt_mod"] if d["act_kt_mod"] else kt
                act = src[d["src_off"] + ms * sstr + ka]
                psum = act @ w
                assert np.abs(psum).max(initial=0) < (1 << 19)
                acc = acc + psum
            assert np.abs(acc).max(initial=0) < (1 << 31)
            prm = [_param(self.psram, d["p_base"] + nt * 8 + c) for c in range(8)]
            bias = np.array([p[0] for p in prm])
            Mv = np.array([p[1] for p in prm])
            rs = np.array([p[2] for p in prm])
            q = R.ppu(acc, bias[None], Mv[None], rs[None], d["round_mode"], d["zp_out"], d["act_min"])
            if d["dst"] == 2:
                res[nt * 8:nt * 8 + 8] = q[0]
            else:
                self._dst(d)[d["dst_off"] + ms * d["dst_stride"] + nt] = q + 128
        return res[:d["Cout"]] if d["dst"] == 2 else None

    def _wcopy(self, d):
        K, N = d["wc_K"], d["wc_N"]
        KT, NT = cg(K), cg(N)
        src = self._src(d)
        q = np.zeros((NT * 8, KT * 8), np.int64)      # q[n, k] = int8 weight operand value
        for nt in range(NT):
            for kt in range(KT):
                for r in range(8):
                    k = kt * 8 + r
                    if d["wc_transpose"]:     # byte c from row n = nt*8+c, word kt, lane r
                        for c in range(8):
                            n = nt * 8 + c
                            if n < N and k < K:
                                q[n, k] = src[d["src_off"] + n * d["src_stride"] + kt][r] - 128
                    elif k < K:               # word of row k, group nt: straight copy
                        word = src[d["src_off"] + k * d["src_stride"] + nt] - 128
                        for c in range(8):
                            if nt * 8 + c < N:
                                q[nt * 8 + c, k] = word[c]
        kmask = (np.arange(KT * 8) < K).astype(np.int64)
        for nt in range(NT):
            for kt2 in range(2 * KT):
                for r in range(8):
                    if kt2 < KT:
                        vals = q[nt * 8:nt * 8 + 8, kt2 * 8 + r]
                    else:
                        k = (kt2 - KT) * 8 + r
                        vals = np.where(np.arange(nt * 8, nt * 8 + 8) < N, d["wc_negzw"] * kmask[k], 0)
                    v = 0
                    for c, x in enumerate(vals):
                        v |= (int(x) & 0xFF) << (8 * c)
                    self.wsram[d["w_base"] + (nt * 2 * KT + kt2) * 8 + r] = v
        B0, Mt, rst = _param(self.psram, d["p_tmpl"])
        sk = q.sum(axis=1)
        for j in range(NT * 8):
            bias = B0 - d["wc_zpa"] * int(sk[j]) if j < N else 0
            self.psram[d["p_base"] + j] = pack_param(int(bias), int(Mt), int(rst))
        return None

    def _lut(self, d):
        n = d["H"] * d["W"] * cg(d["Cin"])
        a = self._src(d)[d["src_off"]:d["src_off"] + n]
        self._dst(d)[d["dst_off"]:d["dst_off"] + n] = self.lut[d["lut_slot"]][a] + 128

    def _add(self, d):
        return self._bin(d)

    def _bin(self, d):
        Rr, CG = d["H"] * d["W"], cg(d["Cin"])
        n = Rr * CG
        a1 = self._src(d)[d["src_off"]:d["src_off"] + n]
        s2 = self.bank[d["src2_bank"]]
        i = np.arange(n)
        if d["src2_mode"] == 0:
            a2 = s2[d["src2_off"] + i]
        elif d["src2_mode"] == 1:
            a2 = np.repeat(s2[d["src2_off"] + i // CG][:, :1], 8, axis=1)
        else:
            a2 = s2[d["src2_off"] + i % CG]
        p = [_param(self.psram, d["p_base"] + k) for k in range(10)]
        v1 = a1 + p[8][0]          # = q1 - zp1
        v2 = a2 + p[9][0]
        if d["sub_op"] == 2:
            prod = v1 * v2
            q = R.ppu(prod, 0, p[0][1], p[0][2], 0, d["zp_out"], d["act_min"])
        else:
            s1 = R.mbqm(v1 << R.ADD_LEFT_SHIFT, p[8][1], -p[8][2], 0)
            s2v = R.mbqm(v2 << R.ADD_LEFT_SHIFT, p[9][1], -p[9][2], 0)
            raw = s1 - s2v if d["sub_op"] == 1 else s1 + s2v
            assert np.all(np.abs(raw) < (1 << 31))
            q = R.ppu(raw, 0, p[0][1], p[0][2], 0, d["zp_out"], d["act_min"])
        self._dst(d)[d["dst_off"]:d["dst_off"] + n] = q + 128

    def _mean(self, d):
        Rr, C, CG = d["H"] * d["W"], d["Cin"], cg(d["Cin"])
        x = self._src(d)[d["src_off"]:d["src_off"] + Rr * CG].reshape(Rr, CG * 8)[:, :C]
        bias, M, rs = _param(self.psram, d["p_base"])
        if d["mean_axis"] == 0:
            q = R.ppu(x.sum(axis=1), bias, M, rs, 0, d["zp_out"], -128)
            out = np.zeros((Rr, 8), np.int64)
            out[:, 0] = q + 128
            self._dst(d)[d["dst_off"]:d["dst_off"] + Rr] = out
        else:
            q = R.ppu(x.sum(axis=0), bias, M, rs, 0, d["zp_out"], -128)
            out = np.zeros(CG * 8, np.int64)
            out[:C] = q + 128
            self._dst(d)[d["dst_off"]:d["dst_off"] + CG] = out.reshape(CG, 8)

    def _smax(self, d):
        Rr, CG = d["H"] * d["W"], cg(d["Cin"])
        sw = d["seg_words"]
        x = self._src(d)[d["src_off"]:d["src_off"] + Rr * CG].reshape(-1, sw * 8)
        exp_tab = self.exp[d["exp_slot"]]
        idx = x.max(axis=1, keepdims=True) - x           # = -(q - max), in [0, 255]
        e = exp_tab[idx]                                 # 0 below diff_min
        s12 = R.rdpot(e, np.full_like(e, 12)).sum(axis=1, keepdims=True)
        recip, nbo = R.get_reciprocal(s12)
        y = R.rdpot(R._fmul(recip, e), nbo + 31 - 8) - 128
        q = np.clip(y, -128, 127)
        self._dst(d)[d["dst_off"]:d["dst_off"] + Rr * CG] = (q + 128).reshape(-1, 8)


# =============================================================== cycle model of the v2.0 layers
# mirror of rtl/sequencer.sv + rtl/vpu_core.sv (v2.0 states); every LAT = cycles from the last issue to the
# last write (inclusive), like POOL_LAT / ADD_LAT in compiler/cycle_model.py
LAT_V2 = dict(F_FETCH=4, LUT_LAT=5, BIN_PRO=16, BIN_ISSUE=2, BIN_LAT=17, MEAN_PRO=1, MEAN_LAT=12,
              SMAX_PRO=1, SMAX_GAP=1, SMAX_RECIP_WAIT=31, SMAX_OUT_PER_WORD=8, SMAX_LAT=11,
              WC_PRO=1, WC_READ=8, WC_WAIT=2, WC_WRITE=8, WC_PSRAM=8)


def layer_cycles_v2(d, variant="B"):
    """Per-layer cycles (== PERF_LAYER in the RTL). MAC layers (PW / FC / BATCH_MATMUL) use the CNN loop-nest
    model (compiler/cycle_model.py); the VPU / WCOPY layers the LAT_V2 constants above."""
    from compiler import cycle_model
    op = OPN[d["op"]]
    L = LAT_V2
    if op in ("PW", "FC"):
        r = cycle_model.layer_cycles(dict(op="CONV" if op == "PW" else "FC", H=d["H"], W=d["W"], Cin=d["Cin"],
                                          Cout=d["Cout"], pad=1, packed=1), variant=variant, cols=8)
        r["vpu"] = 0
        return r
    Rr, CG = d["H"] * d["W"], cg(d["Cin"])
    n = Rr * CG
    r = dict(total=L["F_FETCH"], mac_active=0, wload_stall=0, ppu=0, pool=0, vpu=0)
    if op == "LUT":
        c = n + L["LUT_LAT"]
    elif op in ("BIN", "ADD"):
        c = L["BIN_PRO"] + L["BIN_ISSUE"] * n + L["BIN_LAT"]
        r["wload_stall"] = L["BIN_PRO"]
    elif op == "MEAN":
        c = L["MEAN_PRO"] + n + L["MEAN_LAT"]
    elif op == "SMAX":
        sw = d["seg_words"]
        nseg = n // sw
        c = L["SMAX_PRO"] + nseg * (sw + L["SMAX_GAP"] + sw + L["SMAX_RECIP_WAIT"] + L["SMAX_OUT_PER_WORD"] * sw) \
            + L["SMAX_LAT"]
    elif op == "WCOPY":
        KT, NT = d["wc_K"] // 8, d["wc_N"] // 8
        c = L["WC_PRO"] + NT * (KT * (L["WC_READ"] + L["WC_WAIT"] + L["WC_WRITE"]) + KT * 8 + L["WC_PSRAM"])
    else:
        raise ValueError(op)
    r["total"] += c
    r["vpu"] = c
    return r


def useful_macs(dd, G):
    """useful (TFLite) MACs of a hardware layer, for utilization = MACs / (64 * cycles)."""
    k = dd["kind"]
    if k in ("PW", "FC"):
        if dd.get("loader_mode") == 2:      # patch embedding: P*P real taps of the P*8 lanes
            return dd["H"] * dd["W"] * dd["patch"] * dd["patch"] * dd["Cout"]
        return dd["H"] * dd["W"] * dd["Cin"] * dd["Cout"]
    if k == "MM":
        return dd["H"] * (dd["Cin"] // 2) * dd["Cout"]
    return 0
