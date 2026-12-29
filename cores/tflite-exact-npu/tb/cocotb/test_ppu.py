"""PPU: >= 100k random (acc, bias, M, rs, mode, zp_out, act_min) tuples against
golden/int_ref.ppu, 8 lanes x 1 vector per clock. Includes exact .5 ties for both rounding
stages (SRDHM and RDPOT, and the single-rounding shift), saturation on both sides, M and rs
extremes and the full s32 range of x = acc + bias."""
import os

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

from common import int_ref, pack, unpack

LAT = 8
N_VEC = int(os.environ.get("PPU_VECTORS", "131072"))
I64 = np.int64


def gen_vectors(rng, n):
    """Returns dict of int64 arrays (acc, bias, M, rs, mode, zp, amin) and a category tag."""
    cat = rng.integers(0, 8, n)
    mode = rng.integers(0, 2, n).astype(I64)
    M = rng.integers(1 << 30, 1 << 31, n).astype(I64)
    rs = rng.integers(0, 32, n).astype(I64)
    small_rs = rng.integers(0, 12, n).astype(I64)
    rs = np.where(rng.random(n) < 0.7, small_rs, rs)
    zp = rng.integers(-128, 128, n).astype(I64)
    relu = rng.integers(0, 2, n)
    amin = np.where(relu == 1, zp, -128).astype(I64)
    # x = acc + bias must stay in s32 (spec: fits s32 for all legal programs)
    x = rng.integers(-(1 << 31), 1 << 31, n).astype(I64)
    # category 1: moderate accumulators (typical layer values)
    x = np.where(cat == 1, rng.integers(-(1 << 20), 1 << 20, n), x)
    # category 2: tiny values near zero
    x = np.where(cat == 2, rng.integers(-64, 65, n), x)
    # category 3: exact SRDHM tie (M = 2^30, x odd -> p / 2^31 = k + 0.5) and RDPOT ties
    k = rng.integers(-(1 << 20), 1 << 20, n).astype(I64)
    tie_rdpot = 2 * ((k << rs.clip(0, 10)) + np.where(rs > 0, I64(1) << (rs.clip(1, 11) - 1), 0))
    tie_srdhm = 2 * k + 1
    x = np.where(cat == 3, np.where(rng.random(n) < 0.5, tie_srdhm, tie_rdpot), x)
    M = np.where(cat == 3, I64(1 << 30), M)
    rs = np.where(cat == 3, rs.clip(0, 10), rs)
    # category 4: single-rounding exact ties: x * 2^30 = (2j+1) * 2^(30+rs) -> x = (2j+1) << rs
    j = rng.integers(-(1 << 14), 1 << 14, n).astype(I64)
    rs4 = rng.integers(0, 16, n).astype(I64)
    x = np.where(cat == 4, (2 * j + 1) << rs4, x)
    M = np.where(cat == 4, I64(1 << 30), M)
    rs = np.where(cat == 4, rs4, rs)
    mode = np.where(cat == 4, rng.integers(0, 2, n), mode).astype(I64)
    # category 5: saturation both sides (large |x|, large M, rs 0)
    x = np.where(cat == 5, np.where(rng.random(n) < 0.5, I64(-(1 << 31)), I64((1 << 31) - 1)) -
                 rng.integers(0, 1000, n) * np.sign(rng.integers(-1, 2, n)), x)
    rs = np.where(cat == 5, 0, rs)
    # category 6: M extremes
    M = np.where(cat == 6, np.where(rng.random(n) < 0.5, I64(1 << 30), I64((1 << 31) - 1)), M)
    x = np.clip(x, -(1 << 31), (1 << 31) - 1)
    # split x into acc + bias (both s32, bias moderate)
    bias = rng.integers(-(1 << 24), 1 << 24, n).astype(I64)
    bias = np.where(cat == 7, rng.integers(-(1 << 31), 1 << 31, n), bias)
    acc = x - bias
    over = (acc > (1 << 31) - 1) | (acc < -(1 << 31))
    bias = np.where(over, 0, bias)
    acc = np.where(over, x, acc)
    return dict(acc=acc, bias=bias, M=M, rs=rs, mode=mode, zp=zp, amin=amin), cat


@cocotb.test()
async def test_ppu_random(dut):
    Clock(dut.clk, 10, unit="ns").start()
    dut.rst.value = 1
    dut.ce.value = 1
    dut.in_valid.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    rng = np.random.default_rng(2024)
    v, cat = gen_vectors(rng, N_VEC)
    exp = int_ref.ppu(v["acc"], v["bias"], v["M"], v["rs"], v["mode"], v["zp"], v["amin"])
    n_clk = N_VEC // 8
    # pre-pack per clock
    words = []
    for t in range(n_clk):
        s = slice(8 * t, 8 * t + 8)
        words.append((pack(v["acc"][s], 32), pack(v["bias"][s], 32), pack(v["M"][s], 31),
                      pack(v["rs"][s], 5), pack(v["mode"][s], 1), pack(v["zp"][s], 8),
                      pack(v["amin"][s], 8)))
    got = []
    t = 0
    stall_rng = np.random.default_rng(5)
    while len(got) < n_clk:
        ce = 1 if stall_rng.random() < 0.95 else 0
        dut.ce.value = ce
        if t < n_clk:
            a, b, m, r, md, z, am = words[t]
            dut.in_valid.value = 1
            dut.acc.value = a
            dut.bias.value = b
            dut.mult.value = m
            dut.rs.value = r
            dut.mode.value = md
            dut.zp_out.value = z
            dut.act_min.value = am
        else:
            dut.in_valid.value = 0
        await ReadOnly()
        if ce and int(dut.out_valid.value):
            got.append((dut.q_s8.value.to_unsigned(), dut.q_u8.value.to_unsigned()))
        await RisingEdge(dut.clk)
        if ce and t < n_clk:
            t += 1
    bad = 0
    for i, (qs, qu) in enumerate(got):
        q = unpack(qs, 8, 8)
        u = unpack(qu, 8, 8, signed=False)
        e = exp[8 * i:8 * i + 8]
        for l in range(8):
            if q[l] != e[l] or u[l] != e[l] + 128:
                bad += 1
                if bad < 10:
                    k = 8 * i + l
                    dut._log.error("vec %d cat %d: acc=%d bias=%d M=%d rs=%d mode=%d zp=%d amin=%d got %d exp %d",
                                   k, cat[k], v["acc"][k], v["bias"][k], v["M"][k], v["rs"][k], v["mode"][k],
                                   v["zp"][k], v["amin"][k], q[l], e[l])
    sat_hi = int(np.sum(exp == 127))
    sat_lo = int(np.sum((exp == v["amin"]) & (v["amin"] == -128)))
    dut._log.info("PPU vectors: %d, mismatches: %d, ties(cat3/4): %d, outputs at 127: %d, at -128: %d",
                  N_VEC, bad, int(np.sum((cat == 3) | (cat == 4))), sat_hi, sat_lo)
    assert bad == 0
