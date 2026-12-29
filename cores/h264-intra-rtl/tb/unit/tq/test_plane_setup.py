"""h264_plane16_setup / h264_plane8_setup vs golden pred_luma16 / pred_chroma8 (plane).

Checks a, b, c against the plane setup formulas of the golden and, as a tie
to the golden function itself, rebuilds the predicted block from the RTL's
a/b/c and compares it with pred_luma16(PRED_P) / pred_chroma8(CPRED_P).
"""
import random

import cocotb

from tqutil import G, Checker, SEED, pack, settle, to_s


def setup16(top, left, tl):
    H = sum((x + 1) * (top[8 + x] - (top[6 - x] if x < 7 else tl)) for x in range(8))
    V = sum((y + 1) * (left[8 + y] - (left[6 - y] if y < 7 else tl)) for y in range(8))
    return 16 * (left[15] + top[15]), (5 * H + 32) >> 6, (5 * V + 32) >> 6


def setup8(top, left, tl):
    H = sum((x + 1) * (top[4 + x] - (top[2 - x] if x < 3 else tl)) for x in range(4))
    V = sum((y + 1) * (left[4 + y] - (left[2 - y] if y < 3 else tl)) for y in range(4))
    return 16 * (left[7] + top[7]), (34 * H + 32) >> 6, (34 * V + 32) >> 6


def patterns(n):
    p = [[0] * n, [255] * n,
         [round(255 * i / (n - 1)) for i in range(n)],            # ramp up
         [255 - round(255 * i / (n - 1)) for i in range(n)],      # ramp down
         [255 if i % 2 else 0 for i in range(n)], [0 if i % 2 else 255 for i in range(n)],
         [255 if i >= n // 2 else 0 for i in range(n)], [0 if i >= n // 2 else 255 for i in range(n)],
         [i for i in range(n)], [255 - i for i in range(n)]]
    for k in range(n):                                              # every single sample hot / cold
        x = [0] * n
        x[k] = 255
        p.append(x)
        x = [255] * n
        x[k] = 0
        p.append(x)
    return p


@cocotb.test()
async def plane_setup_vectors(dut):
    n = 16 if dut._name == "h264_plane16_setup" else 8
    setup = setup16 if n == 16 else setup8
    aw = len(dut.a)
    rng = random.Random(SEED + n)
    ck = Checker(dut, dut._name)
    vecs = []
    pats = patterns(n)
    for t in pats:                                    # all extreme pattern pairs
        for l in pats:
            vecs.append((t, l, rng.choice((0, 255))))
        for tl in (0, 128, 255):
            vecs.append((t, t[::-1], tl))
    for _ in range(20000):
        vecs.append(([rng.randint(0, 255) for _ in range(n)], [rng.randint(0, 255) for _ in range(n)],
                     rng.randint(0, 255)))
    bmax = 0
    for top, left, tl in vecs:
        dut.top.value = pack(top, 8)
        dut.left.value = pack(left, 8)
        dut.tl.value = tl
        await settle()
        a = dut.a.value.to_unsigned()
        b = to_s(dut.b.value.to_unsigned(), 12)
        c = to_s(dut.c.value.to_unsigned(), 12)
        exp = setup(top, left, tl)
        bmax = max(bmax, abs(exp[1]), abs(exp[2]))
        ck.eq((a, b, c), exp, (top, left, tl))
        assert a < (1 << aw)
    dut._log.info(f"max |b|,|c| reached: {bmax}")
    # tie to the golden prediction functions (subset: rebuild 256/64 samples)
    for top, left, tl in vecs[:3000]:
        dut.top.value = pack(top, 8)
        dut.left.value = pack(left, 8)
        dut.tl.value = tl
        await settle()
        a = dut.a.value.to_unsigned()
        b = to_s(dut.b.value.to_unsigned(), 12)
        c = to_s(dut.c.value.to_unsigned(), 12)
        if n == 16:
            pred = [G.clip255((a + b * (x - 7) + c * (y - 7) + 16) >> 5) for y in range(16) for x in range(16)]
            gold = G.pred_luma16(G.PRED_P, top, left, tl)
        else:
            pred = [G.clip255((a + b * (x - 3) + c * (y - 3) + 16) >> 5) for y in range(8) for x in range(8)]
            gold = G.pred_chroma8(G.CPRED_P, top, left, tl)
        ck.eq(pred, gold, ("pred", top, left, tl))
    ck.report()
