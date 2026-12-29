"""v2.0 random one-shot tests of the new layer types through the real sequencer (Verilator harness
--vit-oneshot-tests): LUT, BIN (ADD / SUB / MUL with the three operand-2 modes), MEAN (both axes), SOFTMAX,
BATCH_MATMUL (WCOPY straight / transposed + MAC layer with zero-point correction tiles) and strided 1x1 MAC
(FC per token with an arbitrary input zero point folded into the bias). Expected outputs come from the golden
per-op functions of golden/int_ref.py (the Net-ViT golden model, == TFLite BUILTIN_REF), not from the tiled
executor. Random shapes, quantization parameters, banks and offsets.

usage: python tb/gen_vit_oneshot.py OUTDIR [N_PER_KIND] [SEED]
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.emit import _pack8, cg, pack_param, write_hex  # noqa: E402
from compiler.vit_compile import OPC, layer_cycles_v2, pack_desc2, unpack_desc2  # noqa: E402
from golden import int_ref as R  # noqa: E402

ASRAM = 2048
I64 = np.int64


class Alloc:
    def __init__(self, rng):
        self.rng, self.regs = rng, []

    def get(self, words, bank=None):
        for _ in range(1000):
            b = int(self.rng.integers(0, 2)) if bank is None else bank
            off = int(self.rng.integers(0, ASRAM - words + 1))
            if not any(bb == b and off < o + n and o < off + words for bb, o, n in self.regs):
                self.regs.append((b, off, words))
                return b, off
        raise RuntimeError("no space")


def words_of(q, stride=None):
    """(R, C) q values -> (R*stride, 8) a-domain words (row stride in words, pad lanes random)."""
    Rr, C = q.shape
    G = cg(C)
    st = stride or G
    rng = np.random.default_rng(int(np.abs(q).sum()) + Rr * 7 + C)
    w = rng.integers(0, 256, (Rr, st * 8)).astype(I64)
    w[:, :C] = q + 128
    return w.reshape(-1, 8)


def rand_mult(rng, lo_sh=-20, hi_sh=0):
    return int(rng.integers(1 << 30, 1 << 31)), int(rng.integers(lo_sh, hi_sh + 1))


def gen(kind, rng):
    al = Alloc(rng)
    src = []              # (bank, off, words (n, 8))
    ws, ps, lut, expt = [], [], np.zeros((0, 256), I64), np.zeros((0, 256), I64)
    descs = []
    d0 = dict(ext=1)
    if kind == "LUT":
        Rr, C = int(rng.integers(1, 24)), int(rng.integers(1, 65))
        q = rng.integers(-128, 128, (Rr, C)).astype(I64)
        slot = int(rng.integers(0, 16))
        lut = rng.integers(-128, 128, (16, 256)).astype(I64)
        b, o = al.get(Rr * cg(C))
        src.append((b, o, words_of(q)))
        db, do = al.get(Rr * cg(C))
        d0.update(op=OPC["LUT"], src_bank=b, src_off=o, dst=db, dst_off=do, H=Rr, W=1, Cin=C, Cout=C, lut_slot=slot)
        exp, oshape = lut[slot][q + 128], (Rr, C)
        shape = dict(H=Rr, C=C, slot=slot)
    elif kind in ("ADD", "SUB", "MUL"):
        Rr, C = int(rng.integers(1, 24)), int(rng.integers(1, 65))
        mode = int(rng.integers(0, 3)) if kind != "SUB" or True else 0
        q1 = rng.integers(-128, 128, (Rr, C)).astype(I64)
        q2 = rng.integers(-128, 128, (Rr, C) if mode == 0 else ((Rr, 1) if mode == 1 else (1, C))).astype(I64)
        if rng.random() < 0.2:   # saturation / extremes
            q1 = rng.choice([-128, 127], q1.shape).astype(I64)
        zp1, zp2, zpo = (int(rng.integers(-128, 128)) for _ in range(3))
        relu = rng.random() < 0.3
        if kind == "MUL":
            M, sh = rand_mult(rng, -18, 0)
            P = dict(off1=-zp1, off2=-zp2, M=M, shift=sh, zp_out=zpo, act_min=max(zpo, -128) if relu else -128,
                     act_max=127)
            exp = R.g_mul(q1, q2, P)
            pent = [pack_param(0, M, -sh)] * 8 + [pack_param(-128 - zp1, 0, 0), pack_param(-128 - zp2, 0, 0)]
        else:
            M1, e1 = rand_mult(rng, -27, 0)
            M2, e2 = rand_mult(rng, -27, 0)
            Mo, eo = rand_mult(rng, -31, 0)
            if rng.random() < 0.5:   # converter-like
                e1, e2, eo = -int(rng.integers(0, 3)), -int(rng.integers(0, 3)), -int(rng.integers(16, 21))
            P = dict(off1=-zp1, off2=-zp2, M1=M1, e1=e1, M2=M2, e2=e2, Mo=Mo, eo=eo, zp_out=zpo,
                     act_min=max(zpo, -128) if relu else -128, act_max=127)
            exp = R.g_addsub(q1, q2, P, sub=kind == "SUB")
            pent = [pack_param(0, Mo, -eo)] * 8 + [pack_param(-128 - zp1, M1, -e1), pack_param(-128 - zp2, M2, -e2)]
        pent += [pack_param(0, 1 << 30, 0)] * 6
        ps += pent
        b1, o1 = al.get(Rr * cg(C))
        src.append((b1, o1, words_of(q1)))
        b2, o2 = al.get(q2.shape[0] * cg(q2.shape[1]))
        src.append((b2, o2, words_of(q2)))
        db, do = al.get(Rr * cg(C))
        d0.update(op=OPC["BIN"], src_bank=b1, src_off=o1, dst=db, dst_off=do, H=Rr, W=1, Cin=C, Cout=C,
                  zp_out=zpo, act_min=P["act_min"], src2_bank=b2, src2_off=o2, src2_mode=mode, p_base=0,
                  sub_op={"ADD": 0, "SUB": 1, "MUL": 2}[kind], relu=int(relu))
        oshape = (Rr, C)
        shape = dict(H=Rr, C=C, mode=mode)
    elif kind == "MEAN":
        axis = int(rng.integers(0, 2))
        Rr, C = int(rng.integers(1, 24)), int(rng.integers(1, 65))
        q = rng.integers(-128, 128, (Rr, C)).astype(I64)
        zpi, zpo = int(rng.integers(-128, 128)), int(rng.integers(-128, 128))
        n = C if axis == 0 else Rr
        while True:
            M, sh = rand_mult(rng, -6, 2)
            Mf, shf = R.mean_multiplier(M, sh, n)
            if -31 <= shf <= 0:
                break
        P = dict(axes=[2] if axis == 0 else [1], keep_dims=True, zp_in=zpi, zp_out=zpo, M=M, shift=sh)
        exp = R.g_mean(q[None], P)[0]
        ps.append(pack_param(-n * (128 + zpi), Mf, -shf))
        b, o = al.get(Rr * cg(C))
        src.append((b, o, words_of(q)))
        oshape = (Rr, 1) if axis == 0 else (1, C)
        db, do = al.get(oshape[0] * cg(oshape[1]))
        d0.update(op=OPC["MEAN"], src_bank=b, src_off=o, dst=db, dst_off=do, H=Rr, W=1, Cin=C,
                  Cout=1 if axis == 0 else C, zp_out=zpo, act_min=-128, mean_axis=axis, p_base=0)
        shape = dict(H=Rr, C=C, axis=axis)
    elif kind == "SMAX":
        Rr = int(rng.integers(1, 20))
        L = int(rng.choice(np.arange(8, 121, 8)))          # whole compiler range (seg_words 1..15)
        k = int(rng.integers(1, 120 // L + 1)) if L <= 40 else 1
        C = L * k
        q = rng.integers(-128, 128, (Rr, C)).astype(I64)
        if rng.random() < 0.3:
            q = (rng.integers(-3, 4, (Rr, C)) + int(rng.integers(-100, 100))).astype(I64)
        s = float(np.float32(rng.uniform(0.005, 0.4)))
        real = min(1.0 * s * (1 << 26), float((1 << 31) - 1))
        from compiler.tflite_graph import quantize_multiplier
        Mi, li = quantize_multiplier(real)
        max_in = 1.0 * 31 * (1 << 26) / (1 << li)
        P = dict(in_mult=Mi, in_lshift=li, diff_min=-int(np.floor(max_in)))
        exp = R.g_softmax(q.reshape(-1, L), P).reshape(Rr, C)
        slot = int(rng.integers(0, 4))
        expt = np.zeros((4, 256), I64)
        expt[slot] = R.softmax_exp_table(P)[0]
        b, o = al.get(Rr * cg(C))
        src.append((b, o, words_of(q)))
        db, do = al.get(Rr * cg(C))
        d0.update(op=OPC["SMAX"], src_bank=b, src_off=o, dst=db, dst_off=do, H=Rr, W=1, Cin=C, Cout=C,
                  exp_slot=slot, seg_words=L // 8, seg_len=L & 63)
        oshape = (Rr, C)
        shape = dict(H=Rr, C=C, L=L)
    elif kind == "MM":
        # K, N over the whole compiler range (multiples of 8 up to 120)
        Mr, K, N = int(rng.integers(1, 25)), int(rng.choice(np.arange(8, 121, 8))), int(rng.choice(np.arange(8, 121, 8)))
        tr = int(rng.integers(0, 2))
        qa = rng.integers(-128, 128, (Mr, K)).astype(I64)
        qb = rng.integers(-128, 128, (K, N)).astype(I64)
        za, zw, zo = int(rng.integers(-128, 128)), int(rng.integers(-127, 128)), int(rng.integers(-128, 128))
        M, sh = rand_mult(rng, -16, -6)
        P = dict(zp_a=za, zp_b=zw, adj_x=False, adj_y=False, M=M, shift=sh, zp_out=zo, act_min=-128, act_max=127)
        exp = R.g_batch_matmul(qa, qb, P)
        sa = min(cg(K) + int(rng.integers(0, 3)), 15)      # stride fields are 4 bits
        ba, oa = al.get(Mr * sa)
        src.append((ba, oa, words_of(qa, sa)))
        if tr:      # weight operand stored as rows n (N rows of K channels)
            sb = min(cg(K) + int(rng.integers(0, 3)), 15)
            bb, ob = al.get(N * sb)
            src.append((bb, ob, words_of(qb.T.copy(), sb)))
        else:       # rows k (K rows of N channels)
            sb = min(cg(N) + int(rng.integers(0, 3)), 15)
            bb, ob = al.get(K * sb)
            src.append((bb, ob, words_of(qb, sb)))
        KT, NT = K // 8, N // 8
        ds_ = min(cg(N) + int(rng.integers(0, 2)), 15)
        db, do = al.get(Mr * ds_)
        ptmpl = NT * 8
        ps += [pack_param(0, 1 << 30, 0)] * (NT * 8)
        ps.append(pack_param((128 + za) * K * zw, M, -sh))
        ws = [0] * (NT * 2 * KT * 8)
        descs.append(dict(ext=1, op=OPC["WCOPY"], src_bank=bb, src_off=ob, src_stride=sb, wc_transpose=tr,
                          wc_zpa=128 + za, wc_negzw=-zw, wc_K=K, wc_N=N, Cin=K, Cout=N, w_base=0, p_base=0,
                          p_tmpl=ptmpl))
        d0.update(op=OPC["PW"], src_bank=ba, src_off=oa, dst=db, dst_off=do, H=Mr, W=1, pad=1, packed=1,
                  Cin=16 * KT, Cout=N, zp_out=zo, act_min=-128, round_mode=0, w_base=0, p_base=0,
                  src_stride=sa, dst_stride=ds_, act_kt_mod=KT)
        oshape = (Mr, N)
        shape = dict(H=Mr, K=K, N=N, transposed=tr)
    elif kind == "PWS":     # strided 1x1 MAC = FC per token, input offset folded into the bias
        Mr, K, N = int(rng.integers(1, 25)), int(rng.integers(1, 65)), int(rng.integers(1, 41))
        q = rng.integers(-128, 128, (Mr, K)).astype(I64)
        w = rng.integers(-127, 128, (N, K)).astype(I64)
        zpi, zpo = int(rng.integers(-128, 128)), int(rng.integers(-128, 128))
        bias = rng.integers(-20000, 20000, N).astype(I64)
        Ms = rng.integers(1 << 30, 1 << 31, N).astype(I64)
        shs = -rng.integers(8, 20, N).astype(I64)
        P = dict(w=w, bias=bias, M=Ms, shift=shs, zp_in=zpi, zp_out=zpo, act_min=-128, act_max=127)
        exp = R.g_fc(q, P)
        sa = cg(K) + int(rng.integers(0, 3))
        b, o = al.get(Mr * sa)
        src.append((b, o, words_of(q, sa)))
        ds_ = cg(N) + int(rng.integers(0, 2))
        db, do = al.get(Mr * ds_)
        KT, NT = cg(K), cg(N)
        wp = np.zeros((NT * 8, KT * 8), I64)
        wp[:N, :K] = w
        ws = [_pack8(wp[nt * 8:nt * 8 + 8, kt * 8 + r]) for nt in range(NT) for kt in range(KT) for r in range(8)]
        fb = bias - (128 + zpi) * w.sum(axis=1)
        ps += [pack_param(int(fb[c]), int(Ms[c]), int(-shs[c])) if c < N else pack_param(0, 1 << 30, 0)
               for c in range(NT * 8)]
        d0.update(op=OPC["PW"], src_bank=b, src_off=o, dst=db, dst_off=do, H=Mr, W=1, pad=1, packed=1, Cin=K,
                  Cout=N, zp_out=zpo, act_min=-128, round_mode=1, w_base=0, p_base=0, src_stride=sa, dst_stride=ds_)
        oshape = (Mr, N)
        shape = dict(H=Mr, K=K, N=N)
    else:
        raise ValueError(kind)
    descs.append(d0)
    for d in descs:
        d["w_base_lo"] = d.get("w_base", 0) & 0xFFF
        d["p_base_lo"] = d.get("p_base", 0) & 0x7F
    packed = [pack_desc2(d) for d in descs]
    # expected dst region (valid lanes only)
    Rr, C = oshape
    st = d0.get("dst_stride") or cg(C)
    ew = np.zeros((Rr, st * 8), I64)
    mk = np.zeros((Rr, st * 8), I64)
    ew[:, :C] = np.asarray(exp).reshape(Rr, C) + 128
    mk[:, :C] = 255
    cyc = [layer_cycles_v2(unpack_desc2(v), os.environ.get("NPU_VARIANT", "B")) for v in packed]
    return dict(descs=packed, ws=ws, ps=ps, lut=lut, exp=expt, src=src, dst=(d0["dst"], d0["dst_off"]),
                ew=ew.reshape(-1, 8), mk=mk.reshape(-1, 8), cycles=cyc, kind=kind, shape=shape)


def main():
    out = sys.argv[1]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 40
    rng = np.random.default_rng(int(sys.argv[3]) if len(sys.argv) > 3 else 2000)
    os.makedirs(out, exist_ok=True)
    index = []
    t = 0
    for kind in ("LUT", "ADD", "SUB", "MUL", "MEAN", "SMAX", "MM", "PWS"):
        for _ in range(n):
            T = gen(kind, rng)
            d = os.path.join(out, f"test_{t:04d}")
            os.makedirs(d, exist_ok=True)
            write_hex(os.path.join(d, "desc.hex"), T["descs"], 64)
            write_hex(os.path.join(d, "wsram.hex"), T["ws"] or [0], 16)
            write_hex(os.path.join(d, "psram.hex"), T["ps"] or [pack_param(0, 1 << 30, 0)], 17)
            write_hex(os.path.join(d, "lut.hex"), [int(v) & 0xFF for v in T["lut"].reshape(-1)] or [0], 2)
            write_hex(os.path.join(d, "exp.hex"), [int(v) & 0xFFFFFFFF for v in T["exp"].reshape(-1)] or [0], 8)
            aw = []
            for b, o, w in T["src"]:
                for i, wv in enumerate(w):
                    v = 0
                    for c in range(8):
                        v |= int(wv[c]) << (8 * c)
                    aw += [(b << 12) | (o + i), v]
            write_hex(os.path.join(d, "asram.hex"), aw, 16)
            T["ew"].astype(np.uint8).tofile(os.path.join(d, "dst_expected.bin"))
            T["mk"].astype(np.uint8).tofile(os.path.join(d, "dst_mask.bin"))
            meta = dict(kind=kind, shape=T["shape"], num_layers=len(T["descs"]), dst_bank=int(T["dst"][0]),
                        dst_off=int(T["dst"][1]), layers=[dict(cycles=c) for c in T["cycles"]],
                        n_lut=int(len(T["lut"])) * 256, n_exp=int(len(T["exp"])) * 256)
            json.dump(meta, open(os.path.join(d, "meta.json"), "w"), indent=1)
            index.append(dict(test=t, kind=kind, **T["shape"]))
            t += 1
    json.dump(index, open(os.path.join(out, "index.json"), "w"), indent=1)
    print(f"vit oneshot: {t} tests in {out}")


if __name__ == "__main__":
    main()
