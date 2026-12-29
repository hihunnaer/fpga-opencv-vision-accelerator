"""Generate random-shape single-layer tests for the real sequencer (CTRL.ONESHOT mode).

usage: python tb/gen_oneshot.py OUTDIR [N=240] [SEED=1] [N_PACKED=40] [N_V14=40]
v1.4: N_V14 tests each of DEPTHWISE 3x3, 1x1 CONV (PW) and ADD with random base offsets,
banks (incl. same-bank source/destination at disjoint offsets, ADD operands in either bank).
Each OUTDIR/test_XXXX/ holds wsram/psram/desc hex, meta.json, src.hex (source bank words,
pad lanes filled with random garbage), dst_expected.bin and dst_mask.bin.
Expected values come from golden/int_ref.py and are cross-checked with the tiled executor.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.emit import cg, compile_layers, ntiles, pack_taps_image, tensor_to_words, write_hex, write_program_dir  # noqa: E402
from compiler.tiled_exec import Machine  # noqa: E402
from golden import int_ref  # noqa: E402


def rand_params(rng, n):
    big = rng.random() < 0.3                       # 30% of layers: |bias| up to 2^24 (review finding)
    bias = rng.integers(-(1 << (24 if big else 16)), 1 << (24 if big else 16), n)
    M = rng.integers(1 << 30, 1 << 31, n)
    M[:1] = rng.choice([1 << 30, (1 << 31) - 1])   # M extremes
    rs = rng.integers(0, 32 if rng.random() < 0.3 else 14, n)   # 30% of layers: rs up to 31
    return bias, M, rs


def make_case(rng, k):
    op = ["CONV", "CONV", "POOL", "FC"][k % 4]
    special = k < 12  # first cases: corner shapes
    while True:
        H, W = (int(rng.integers(1, 17)), int(rng.integers(1, 17)))
        Cin, Cout = int(rng.integers(1, 33)), int(rng.integers(1, 33))
        pad = int(rng.integers(0, 2))
        if special:
            H, W = [(1, 1), (3, 3), (16, 16), (2, 2), (1, 16), (16, 1)][k % 6]
            Cin, Cout = [(1, 1), (8, 8), (32, 32), (9, 7), (1, 32), (32, 1)][(k // 2) % 6]
            pad = 1 if k % 3 else 0
        if op == "CONV" and pad == 0 and (H < 3 or W < 3):
            if special:
                pad = 1
            else:
                continue
        if op == "POOL" and (H < 2 or W < 2):
            if special:
                H, W = max(H, 2), max(W, 2)
            else:
                continue
        if op == "FC" and H * W * Cin > 2047:
            continue
        if op == "FC":  # weight image must fit the 4096-word WSRAM: NT * KT * 8 words
            KT = H * W * cg(Cin) if (Cin % 8 and H * W > 1) else cg(H * W * Cin)
            if ntiles(Cout) * KT * 8 > 4096:
                continue
        break
    a = rng.integers(0, 256, (H, W, Cin))
    if k % 7 == 0:
        a[:] = rng.choice([0, 255], a.shape)  # extremes
    bank = int(rng.integers(0, 2))
    zp = int(rng.integers(-128, 128))
    relu = int(rng.integers(0, 2))
    act_min = zp if relu else -128
    if op == "CONV":
        w = rng.integers(-127, 128, (Cout, 3, 3, Cin))
        if k % 7 == 0:
            w[:] = rng.choice([-127, 127], w.shape)
        bias, M, rs = rand_params(rng, Cout)
        L = dict(op="CONV", H=H, W=W, Cin=Cin, Cout=Cout, pad=pad, w=w, bias=bias, M=M, rs=rs,
                 zp_out=zp, act_min=act_min, relu=relu)
        q = int_ref.conv3x3(a, w, bias, M, rs, pad, zp, act_min, 0)
        exp_t = int_ref.to_u8(q)
    elif op == "POOL":
        L = dict(op="POOL", H=H, W=W, Cin=Cin, Cout=Cin)
        exp_t = int_ref.maxpool2(a)
    else:
        K = H * W * Cin
        w = rng.integers(-127, 128, (Cout, K))
        bias, M, rs = rand_params(rng, Cout)
        L = dict(op="FC", H=1, W=1, Cin=K, Cout=Cout, w=w, bias=bias, M=M, rs=rs,
                 zp_out=zp, act_min=act_min, relu=relu)
        q = int_ref.fc(a.reshape(-1), w, bias, M, rs, zp, act_min, 1)
        exp_t = int_ref.to_u8(q).reshape(1, 1, -1)
    if op == "FC":
        P = _fc_prog(L, H, W, Cin, bank)
    else:
        P = compile_layers([L], H0=H, W0=W, input_bank="A" if bank == 0 else "B", result_last=False,
                           pack_taps=False)
    return op, a, bank, L, P, exp_t, (H, W, Cin, Cout, pad)


def make_packed_case(rng, k):
    """conv1 tap packing: CONV Cin = 1 from bank A with descriptor bit 10; the source bank holds
    the packed tap words the image loader would write (2 words per output pixel)."""
    corner = [(1, 1, 1), (1, 16, 1), (16, 1, 1), (3, 3, 0), (16, 16, 0), (3, 16, 0), (16, 16, 1), (2, 2, 1)]
    while True:
        H, W = int(rng.integers(1, 17)), int(rng.integers(1, 17))
        pad = int(rng.integers(0, 2))
        if k < len(corner):
            H, W, pad = corner[k]
        if pad or (H >= 3 and W >= 3):
            break
    Cout = int(rng.integers(1, 33)) if k >= 4 else [1, 8, 9, 32][k]
    a = rng.integers(0, 256, (H, W, 1))
    if k % 5 == 0:
        a[:] = rng.choice([0, 255], a.shape)
    zp = int(rng.integers(-128, 128))
    relu = int(rng.integers(0, 2))
    w = rng.integers(-127, 128, (Cout, 3, 3, 1))
    bias, M, rs = rand_params(rng, Cout)
    L = dict(op="CONV", H=H, W=W, Cin=1, Cout=Cout, pad=pad, w=w, bias=bias, M=M, rs=rs,
             zp_out=zp, act_min=zp if relu else -128, relu=relu)
    exp_t = int_ref.to_u8(int_ref.conv3x3(a, w, bias, M, rs, pad, zp, L["act_min"], 0))
    P = compile_layers([L], H0=H, W0=W, input_bank="A", result_last=False)
    assert P.geo[0]["packed"] == 1
    return a, L, P, exp_t, (H, W, 1, Cout, pad)


def _words(rng, a, lead):
    """HWC uint8 tensor -> 64-bit words with garbage pad lanes, preceded by `lead` garbage words."""
    words, mask = tensor_to_words(a)
    w8 = words.reshape(-1, 8).astype(np.int64)
    w8 = np.where(mask.reshape(-1, 8) != 0, w8, rng.integers(0, 256, w8.shape))
    w8 = np.concatenate([rng.integers(0, 256, (lead, 8)), w8])
    return w8, [int(sum(int(v) << (8 * i) for i, v in enumerate(row))) for row in w8]


def make_v14_case(rng, k):
    """k % 3: 0 = DW, 1 = PW, 2 = ADD. Returns op, L, inputs (bank, off, tensor) list, dst, expected."""
    op = ["DW", "PW", "ADD"][k % 3]
    while True:
        H, W = int(rng.integers(1, 17)), int(rng.integers(1, 17))
        C, Cout = int(rng.integers(1, 41)), int(rng.integers(1, 41))
        pad = int(rng.integers(0, 2))
        if k < 6:
            H, W, C, Cout, pad = [(1, 1, 1, 1, 1), (16, 16, 32, 32, 1), (3, 3, 9, 7, 0), (16, 1, 8, 40, 1),
                                  (1, 16, 40, 8, 1), (16, 16, 33, 33, 0)][k]
        if op == "DW" and not pad and (H < 3 or W < 3):
            continue
        break
    if op != "PW":
        Cout = C
    zp = int(rng.integers(-128, 128))
    relu = int(rng.integers(0, 2))
    act_min = zp if relu else -128
    a = rng.integers(0, 256, (H, W, C))
    if k % 7 == 0:
        a[:] = rng.choice([0, 255], a.shape)
    nsrc = H * W * cg(C)
    bank = int(rng.integers(0, 2))
    soff = int(rng.integers(0, 2048 - nsrc + 1)) if rng.random() < 0.5 else 0
    soff = min(soff, 300)
    inputs = [(bank, soff, a)]
    if op == "DW":
        w = rng.integers(-127, 128, (C, 3, 3))
        if k % 7 == 0:
            w[:] = rng.choice([-127, 127], w.shape)
        bias, M, rs = rand_params(rng, C)
        L = dict(op="DW", H=H, W=W, Cin=C, Cout=C, pad=pad, w=w, bias=bias, M=M, rs=rs,
                 zp_out=zp, act_min=act_min, relu=relu)
        exp_t = int_ref.to_u8(int_ref.dwconv3x3(a, w, bias, M, rs, pad, zp, act_min, int_ref.DW_ROUND_MODE))
    elif op == "PW":
        w = rng.integers(-127, 128, (Cout, C))
        bias, M, rs = rand_params(rng, Cout)
        L = dict(op="PW", H=H, W=W, Cin=C, Cout=Cout, w=w, bias=bias, M=M, rs=rs,
                 zp_out=zp, act_min=act_min, relu=relu)
        exp_t = int_ref.to_u8(int_ref.conv1x1(a, w, bias, M, rs, zp, act_min, 0))
    else:
        a2 = rng.integers(0, 256, (H, W, C))
        if k % 5 == 0:
            a2[:] = rng.choice([0, 255], a2.shape)
        b2 = int(rng.integers(0, 2))
        o2 = soff + nsrc + int(rng.integers(0, 50)) if b2 == bank else int(rng.integers(0, 200))
        inputs.append((b2, o2, a2))
        P_ = dict(off1=int(rng.integers(-127, 129)), M1=int(rng.integers(1 << 30, 1 << 31)), rs1=int(rng.integers(0, 28)),
                  off2=int(rng.integers(-127, 129)), M2=int(rng.integers(1 << 30, 1 << 31)), rs2=int(rng.integers(0, 28)),
                  Mo=int(rng.integers(1 << 30, 1 << 31)), rso=int(rng.integers(0, 32)), zp_out=zp, act_min=act_min)
        if k % 4 == 0:   # realistic scales: input shifts 0..3, output shift 16..20
            P_.update(rs1=int(rng.integers(0, 4)), rs2=int(rng.integers(0, 4)), rso=int(rng.integers(16, 21)))
        if k % 11 == 0:
            P_.update(M1=1 << 30, M2=(1 << 31) - 1)
        L = dict(op="ADD", H=H, W=W, Cin=C, Cout=C, in1=("t", -1), in2=("src2",), src2_loc=(b2, o2),
                 add=P_, zp_out=zp, act_min=act_min, relu=relu)
        exp_t = int_ref.to_u8(int_ref.add(a, a2, P_, int_ref.ADD_ROUND_MODE))
    nout = H * W * cg(Cout) if op != "DW" else exp_t.shape[0] * exp_t.shape[1] * cg(C)
    # destination: other bank (70%) or same bank as input 1 behind every source region
    regions = [(b, o, H * W * cg(C)) for (b, o, _) in inputs]
    if rng.random() < 0.7:
        dbank = 1 - bank
    else:
        dbank = bank
    used = [o + n for (b, o, n) in regions if b == dbank]
    doff = (max(used) if used else 0) + int(rng.integers(0, 40))
    if doff + nout > 2048:
        dbank, doff = 1 - bank, max([o + n for (b, o, n) in regions if b == 1 - bank] + [0])
    if doff + nout > 2048 or any(o + n > 2048 for (b, o, n) in regions):
        return make_v14_case(rng, k + 3 * 1000) if k < 6 else make_v14_case(rng, k)
    L.update(dst_bank=dbank, dst_off=doff, src_off=soff)
    return op, L, inputs, (dbank, doff), exp_t, (H, W, C, Cout, pad)


def main():
    out = sys.argv[1]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 240
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    npk = int(sys.argv[4]) if len(sys.argv) > 4 else 40
    nv14 = int(sys.argv[5]) if len(sys.argv) > 5 else 40
    rng = np.random.default_rng(seed)
    os.makedirs(out, exist_ok=True)
    summary = []
    for k in range(n):
        op, a, bank, L, P, exp_t, shp = make_case(rng, k)
        d = os.path.join(out, f"test_{k:04d}")
        os.makedirs(d, exist_ok=True)
        meta_layers = write_program_dir(P, d)
        words, mask = tensor_to_words(a)
        w8 = words.reshape(-1, 8).astype(np.int64)
        garbage = rng.integers(0, 256, w8.shape)
        w8 = np.where(mask.reshape(-1, 8) != 0, w8, garbage)  # pad lanes hold garbage
        src_words = [int(sum(int(v) << (8 * i) for i, v in enumerate(row))) for row in w8]
        write_hex(os.path.join(d, "src.hex"), src_words, 16)
        eb, em = tensor_to_words(exp_t)
        eb.tofile(os.path.join(d, "dst_expected.bin"))
        em.tofile(os.path.join(d, "dst_mask.bin"))
        # cross-check with the tiled executor on the same binary images
        m = Machine(P.descs, P.wsram, P.psram)
        m.bank[bank][:len(src_words)] = w8
        m.run()
        g = P.geo[0]
        got = m.bank[1 - bank][:len(eb) // 8].reshape(-1).astype(np.uint8)
        bad = int(np.count_nonzero((got != eb) & (em != 0)))
        assert bad == 0, f"tiled executor disagrees with int_ref on test {k}: {bad}"
        meta = dict(src_bank=bank, dst_bank=1 - bank, num_layers=1, src_words=len(src_words),
                    dst_words=len(eb) // 8, shape=dict(zip(["H", "W", "Cin", "Cout", "pad"], map(int, shp))),
                    op=op, layers=meta_layers)
        json.dump(meta, open(os.path.join(d, "meta.json"), "w"), indent=1)
        summary.append(dict(test=k, op=op, **meta["shape"], dst_words=meta["dst_words"]))
    # conv1 tap packing: extra one-shot tests (separate RNG stream: the cases above are unchanged)
    rngp = np.random.default_rng(1000 + seed)
    for kp in range(npk):
        k = n + kp
        a, L, P, exp_t, shp = make_packed_case(rngp, kp)
        d = os.path.join(out, f"test_{k:04d}")
        os.makedirs(d, exist_ok=True)
        meta_layers = write_program_dir(P, d)
        w8 = pack_taps_image(a[:, :, 0], shp[4])
        src_words = [int(sum(int(v) << (8 * i) for i, v in enumerate(row))) for row in w8]
        write_hex(os.path.join(d, "src.hex"), src_words, 16)
        eb, em = tensor_to_words(exp_t)
        eb.tofile(os.path.join(d, "dst_expected.bin"))
        em.tofile(os.path.join(d, "dst_mask.bin"))
        m = Machine(P.descs, P.wsram, P.psram)
        m.load_image(a[:, :, 0])
        assert np.array_equal(m.bank[0][:len(w8)], w8)
        m.run()
        got = m.bank[1][:len(eb) // 8].reshape(-1).astype(np.uint8)
        bad = int(np.count_nonzero((got != eb) & (em != 0)))
        assert bad == 0, f"tiled executor disagrees with int_ref on packed test {k}: {bad}"
        meta = dict(src_bank=0, dst_bank=1, num_layers=1, src_words=len(src_words),
                    dst_words=len(eb) // 8, shape=dict(zip(["H", "W", "Cin", "Cout", "pad"], map(int, shp))),
                    op="CONV", packed=1, layers=meta_layers)
        json.dump(meta, open(os.path.join(d, "meta.json"), "w"), indent=1)
        summary.append(dict(test=k, op="CONV_PACKED", **meta["shape"], dst_words=meta["dst_words"]))
    # v1.4: DEPTHWISE / 1x1 / ADD with offsets (separate RNG stream: the cases above are unchanged)
    rngv = np.random.default_rng(2000 + seed)
    for kv in range(3 * nv14):
        k = n + npk + kv
        op, L, inputs, (dbank, doff), exp_t, shp = make_v14_case(rngv, kv)
        H, W, C = shp[0], shp[1], shp[2]
        P = compile_layers([L], H0=H, W0=W, input_bank="AB"[inputs[0][0]], result_last=False, pack_taps=False)
        g = P.geo[0]
        assert (g["dst"], g["dst_off"], g["src_off"]) == ("AB"[dbank], doff, inputs[0][1]), (g, dbank, doff)
        d = os.path.join(out, f"test_{k:04d}")
        os.makedirs(d, exist_ok=True)
        meta_layers = write_program_dir(P, d)
        m = Machine(P.descs, P.wsram, P.psram)
        for j, (b, o, t) in enumerate(inputs):
            # src.hex: o garbage words + tensor (written at 0); src2.hex: tensor only (written at src2_off)
            w8, src_words = _words(rngv, t, o if j == 0 else 0)
            write_hex(os.path.join(d, "src.hex" if j == 0 else "src2.hex"), src_words, 16)
            base = 0 if j == 0 else o
            m.bank[b][base:base + len(w8)] = w8
        eb, em = tensor_to_words(exp_t)
        eb = np.concatenate([np.zeros(8 * doff, np.uint8), eb])
        em = np.concatenate([np.zeros(8 * doff, np.uint8), em])
        eb.tofile(os.path.join(d, "dst_expected.bin"))
        em.tofile(os.path.join(d, "dst_mask.bin"))
        m.run()
        got = m.bank[dbank][:len(eb) // 8].reshape(-1).astype(np.uint8)
        bad = int(np.count_nonzero((got != eb) & (em != 0)))
        assert bad == 0, f"tiled executor disagrees with int_ref on v1.4 test {k} ({op}): {bad}"
        meta = dict(src_bank=inputs[0][0], dst_bank=dbank, num_layers=1, src_words=inputs[0][1] + H * W * cg(C),
                    dst_words=len(eb) // 8, shape=dict(zip(["H", "W", "Cin", "Cout", "pad"], map(int, shp))),
                    op=op, layers=meta_layers, src_off=inputs[0][1], dst_off=doff)
        if op == "ADD":
            meta.update(src2_bank=inputs[1][0], src2_off=inputs[1][1])
        json.dump(meta, open(os.path.join(d, "meta.json"), "w"), indent=1)
        summary.append(dict(test=k, op=op, **meta["shape"], dst_words=meta["dst_words"], src_off=inputs[0][1],
                            dst_off=doff, same_bank=int(dbank == inputs[0][0])))
    json.dump(summary, open(os.path.join(out, "index.json"), "w"), indent=0)
    ops = [s["op"] for s in summary]
    print(f"generated {len(summary)} tests: CONV {ops.count('CONV')} POOL {ops.count('POOL')} FC {ops.count('FC')} "
          f"CONV_PACKED {ops.count('CONV_PACKED')} DW {ops.count('DW')} PW {ops.count('PW')} ADD {ops.count('ADD')}; "
          "tiled executor == int_ref on all")


def _fc_prog(L, H, W, Cin, bank):
    from compiler import emit
    P = emit.Program()
    words = emit.weight_tiles(L, (H, W, Cin) if (Cin % 8 and H * W > 1) else None)
    P.wsram = words
    Cout = int(L["Cout"])
    for c in range(ntiles(Cout) * emit.COLS):
        P.psram.append(emit.pack_param(int(L["bias"][c]), int(L["M"][c]), int(L["rs"][c])) if c < Cout
                       else emit.pack_param(0, 1 << 30, 0))
    K = H * W * cg(Cin) * 8 if (Cin % 8 and H * W > 1) else H * W * Cin
    d = dict(op="FC", pad=0, relu=int(L["relu"]), src_bank=bank, round_mode=1, H=1, W=1, Cin=K,
             Cout=Cout, zp_out=int(L["zp_out"]), act_min=int(L["act_min"]), w_base=0, p_base=0,
             n_classes=0, dst="B" if bank == 0 else "A", Ho=1, Wo=1, CGo=cg(Cout), Cout_real=Cout)
    P.descs.append(emit.pack_desc(d))
    P.geo.append(d)
    return P


if __name__ == "__main__":
    main()
