"""GEMM through mac_array_a + acc_unit: C[M,N] = A[M,K] (u8) x W[K,N] (s8), M,N,K in [1,96]
(incl. non-multiples of 8). Reference accumulators from golden/int_ref.fc(return_acc=True).
Pad lanes of A hold random garbage (their weights are zero, as the compiler guarantees)."""
import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

from common import ARRAY_LAT, build_schedule, int_ref, pack, unpack


async def reset(dut):
    Clock(dut.clk, 10, unit="ns").start()
    dut.rst.value = 1
    dut.ce.value = 1
    for s in ("act_valid", "act_in", "act_first", "act_last", "act_addr", "wl_valid", "wl_row",
              "wl_data", "w_swap"):
        getattr(dut, s).value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0


def ref_acc(A, Wt):
    """int32 accumulators via the golden reference (FC with identity-ish PPU, acc returned)."""
    N = Wt.shape[0]
    out = np.zeros((A.shape[0], N), dtype=np.int64)
    for m in range(A.shape[0]):
        _, acc = int_ref.fc(A[m], Wt, np.zeros(N, np.int64), np.full(N, 1 << 30, np.int64),
                            np.zeros(N, np.int64), 0, -128, return_acc=True)
        out[m] = acc
    return out


async def run_gemm(dut, A, Wt, rng, ce_prob):
    M, K = A.shape
    N = Wt.shape[0]
    KT = (K + 7) // 8
    NT = (N + 7) // 8
    got = np.full((M, NT * 8), -(1 << 40), dtype=np.int64)
    for nt in range(NT):
        tiles, acts, sides = [], [], []
        for kt in range(KT):
            w = np.zeros((8, 8), np.int64)
            for r in range(8):
                for c in range(8):
                    i, o = kt * 8 + r, nt * 8 + c
                    if i < K and o < N:
                        w[r, c] = Wt[o, i]
            tiles.append(w)
            a_t, s_t = [], []
            for m in range(M):
                lanes = [int(A[m, kt * 8 + r]) if kt * 8 + r < K else rng.randrange(256) for r in range(8)]
                a_t.append(lanes)
                s_t.append((kt == 0, kt == KT - 1, m))
            acts.append(a_t)
            sides.append(s_t)
        for c in build_schedule(tiles, acts, sides):
            while True:
                ce = 1 if rng.random() < ce_prob else 0
                dut.ce.value = ce
                dut.act_valid.value = 1 if c["act"] is not None else 0
                dut.act_in.value = pack(c["act"], 8) if c["act"] is not None else 0
                if c["side"] is not None:
                    dut.act_first.value = int(c["side"][0])
                    dut.act_last.value = int(c["side"][1])
                    dut.act_addr.value = c["side"][2]
                dut.wl_valid.value = 1 if c["wl"] is not None else 0
                if c["wl"] is not None:
                    dut.wl_row.value = c["wl"][0]
                    dut.wl_data.value = pack(c["wl"][1], 8)
                dut.w_swap.value = int(c["swap"])
                await ReadOnly()
                if ce and int(dut.out_valid.value):
                    m = dut.out_addr.value.to_unsigned()
                    got[m, nt * 8:(nt + 1) * 8] = unpack(dut.out_sum.value.to_unsigned(), 8, 32)
                await RisingEdge(dut.clk)
                if ce:
                    break
        # drain (ARRAY_LAT + 4 cycles: 8 for A) before the next N-tile reuses ACC addresses
        dut.act_valid.value = 0
        dut.wl_valid.value = 0
        dut.w_swap.value = 0
        for _ in range(ARRAY_LAT + 4):
            dut.ce.value = 1
            await ReadOnly()
            if int(dut.out_valid.value):
                m = dut.out_addr.value.to_unsigned()
                got[m, nt * 8:(nt + 1) * 8] = unpack(dut.out_sum.value.to_unsigned(), 8, 32)
            await RisingEdge(dut.clk)
    return got[:, :N]


@cocotb.test()
async def test_gemm_random(dut):
    await reset(dut)
    rng = random.Random(11)
    nrng = np.random.default_rng(12)
    shapes = [(1, 1, 1), (96, 96, 96), (1, 96, 1), (96, 1, 96), (9, 7, 13), (8, 8, 8), (17, 33, 65)]
    shapes += [(rng.randint(1, 96), rng.randint(1, 96), rng.randint(1, 96)) for _ in range(13)]
    total = 0
    for idx, (M, N, K) in enumerate(shapes):
        if idx % 3 == 0:
            A = nrng.choice([0, 255], (M, K))
            Wt = nrng.choice([-127, 127], (N, K))
        else:
            A = nrng.integers(0, 256, (M, K))
            Wt = nrng.integers(-127, 128, (N, K))
        got = await run_gemm(dut, A, Wt, rng, ce_prob=0.85 if idx % 2 else 1.0)
        exp = ref_acc(A, Wt)
        bad = np.argwhere(got != exp)
        assert bad.size == 0, f"GEMM M={M} N={N} K={K}: {len(bad)} mismatches, first {bad[:3]}"
        total += M * N
        dut._log.info("GEMM M=%d N=%d K=%d ok", M, N, K)
    dut._log.info("GEMM outputs checked: %d over %d shapes", total, len(shapes))
