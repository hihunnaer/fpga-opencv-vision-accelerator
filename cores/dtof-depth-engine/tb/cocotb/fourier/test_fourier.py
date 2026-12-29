"""cocotb tests of rtl/fourier_unit.sv standalone (Icarus, SIM_ASSERT) against the golden Fourier decode
(golden/dtof_ref.fourier_coefs / fourier_decode, spec §4.F).

The test bench plays dtof_top's role on the snoop interface: a beat is "accepted" (in_acc = 1) only
when the bench decides so, and a pixel's first beat only while first_ok = 1 (first_ok is sampled
before the edge, as dtof_top's TREADY gating does). in_l is the pixel's L on every beat; in_en /
in_tdet / in_mm / in_off / in_cs are driven with garbage except on the last beat (contract: taken
with the last beat). Random gaps between beats (also inside pixels) and random res_ready
back-pressure, including long stalls so that the in-flight limit (16 pixels) is reached.
Checked: one result per pixel in order, res_en == the pixel's FOURIER_EN, res_word == golden word
(0 for FOURIER_EN = 0), result held stable while res_valid && !res_ready, never more than 16
pixels in flight, and that the first-beat hold and the in-flight limit were actually exercised.
"""
from __future__ import annotations

import os
import random
import sys

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, ReadWrite, RisingEdge

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "golden"))
import dtof_ref  # noqa: E402


def u(sig):
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


def golden_word(p):
    t = np.array(p["tdc"], dtype=np.int64)
    L = p["L"]
    bins = t >> (10 - L) if t.size else np.zeros(0, np.int64)
    C, S, n = dtof_ref.fourier_coefs(np.zeros(t.size, np.int64), bins.astype(np.int64), 1, L)
    off = p["off"] - 0x10000 if p["off"] >= 0x8000 else p["off"]
    e = dtof_ref.Eff(1, 1, L, (0, 0, 0, 0), p["tdet"], p["mm"], off, p["cs"], 0, 0, 0, 1)
    return int(dtof_ref.fourier_decode(C, S, n, e)["word"][0])


def make_pixels(rng: random.Random, npx: int, heavy: bool, en_p: float = 0.6):
    nrng = np.random.default_rng(rng.getrandbits(32))
    px = []
    for i in range(npx):
        L = rng.choice([4, 4, 5, 6, 7, 8, 9, 10, 10])
        B = 1 << L
        en = rng.random() < en_p
        kind = rng.random()
        if heavy and i == npx // 2:
            n = heavy if isinstance(heavy, int) and not isinstance(heavy, bool) else rng.choice([8192, 8193])
            en = True
            tdc = [int(rng.randrange(1024))] * n
        elif kind < 0.25:
            tdc = []                                             # empty pixel (one beat, no photon)
        elif kind < 0.45:
            tdc = [int(x) for x in nrng.integers(0, 1024, rng.randrange(1, 4))]
        else:
            c = rng.uniform(0, B)
            ns, nb = rng.randrange(0, 120), rng.randrange(0, 60)
            sig = np.clip(np.round(nrng.normal(c, 1.0, ns)), 0, B - 1).astype(int) << (10 - L)
            tdc = [int(x) for x in np.concatenate([sig, nrng.integers(0, 1024, nb)])]
            rng.shuffle(tdc)
        p = dict(L=L, en=en, tdc=tdc, tdet=rng.choice([0, rng.randrange(1 << 20), rng.randrange(1 << 32)]),
                 mm=rng.randrange(1 << 16), off=rng.randrange(1 << 16), cs=rng.randrange(32))
        # beats: (photon, tdc); an empty pixel is one beat without photon; sometimes a photon-less tail
        beats = [(1, t) for t in tdc]
        if not beats or rng.random() < 0.1:
            beats.append((0, rng.randrange(1024)))
        p["beats"] = beats
        p["exp"] = golden_word(p) if en else 0
        px.append(p)
    return px


async def run(dut, seed, npx, gap, stall, heavy=False, en_p=0.6, block=0):
    rng = random.Random(seed)
    d = dut
    d.rst.value = 1
    for s in (d.in_acc, d.in_first, d.in_last, d.in_photon, d.in_tdc, d.in_l, d.in_en, d.in_tdet, d.in_mm,
              d.in_off, d.in_cs, d.res_ready):
        s.value = 0
    for _ in range(3):
        await RisingEdge(d.clk)
    d.rst.value = 0
    px = make_pixels(rng, npx, heavy, en_p)
    res = []
    st = dict(started=0, held=0, max_inflight=0, stall_mode=0.0, left=0)

    async def source():
        p = 0
        i = 0
        while p < npx:
            # inputs for the cycle that follows this edge; first_ok is a function of registers only,
            # so its value after the edge (ReadWrite) is the one that holds during that cycle
            await RisingEdge(d.clk)
            await ReadWrite()
            ok = u(d.first_ok)
            q = px[p]
            if gap and rng.random() < gap:
                d.in_acc.value = 0
                d.in_tdc.value = rng.randrange(1024)
                d.in_l.value = rng.randrange(16)
                continue
            if i == 0 and not ok:                    # first beat held while first_ok = 0
                d.in_acc.value = 0
                st["held"] += 1
                continue
            ph, t = q["beats"][i]
            last = i == len(q["beats"]) - 1
            d.in_acc.value = 1
            d.in_first.value = int(i == 0)
            d.in_last.value = int(last)
            d.in_photon.value = ph
            d.in_tdc.value = t
            d.in_l.value = q["L"]
            d.in_en.value = int(q["en"]) if last else rng.getrandbits(1)
            d.in_tdet.value = q["tdet"] if last else rng.getrandbits(32)
            d.in_mm.value = q["mm"] if last else rng.getrandbits(16)
            d.in_off.value = q["off"] if last else rng.getrandbits(16)
            d.in_cs.value = q["cs"] if last else rng.getrandbits(5)
            if i == 0:
                st["started"] += 1
            i += 1
            if last:
                p += 1
                i = 0
        await RisingEdge(d.clk)
        await ReadWrite()
        d.in_acc.value = 0

    cocotb.start_soon(source())
    prev = None
    cyc = 0
    while len(res) < npx:
        if st["left"] <= 0:
            st["stall_mode"] = rng.choice([0.0, stall, stall, 0.97]) if stall else 0.0
            st["left"] = rng.randrange(20, 3000)
        st["left"] -= 1
        r = int(not (rng.random() < st["stall_mode"])) if cyc >= block else 0
        d.res_ready.value = r
        await ReadOnly()
        v = u(d.res_valid)
        cur = (u(d.res_en), u(d.res_word)) if v else None
        if prev is not None:
            assert v and cur == prev, "result changed / dropped while stalled"
        prev = cur if (v and not r) else None
        if v and r:
            res.append(cur)
        inflight = st["started"] - len(res)
        st["max_inflight"] = max(st["max_inflight"], inflight)
        assert inflight <= 16, f"{inflight} pixels in flight (> 16)"
        await RisingEdge(d.clk)
        cyc += 1
        if cyc >= 4000 * npx + 200000:
            dd = {n: str(getattr(d, n).value) for n in ("st", "h0_busy", "rec_hold", "n_pend", "inflight", "a_v", "b_v",
                                                "c_v", "first_ok", "res_valid", "i_act", "i_k", "n_out", "m1_v", "mr_v", "m2_v", "r_v", "s_p", "h_l")}
            raise AssertionError(f"timeout: {len(res)}/{npx} results, started {st['started']}, state {dd}")
    d.in_acc.value = 0
    for p, (q, (en, w)) in enumerate(zip(px, res)):
        assert en == int(q["en"]), f"pixel {p}: res_en {en}, expected {int(q['en'])}"
        assert w == q["exp"], (f"pixel {p} (L={q['L']}, {len(q['tdc'])} photons, en={q['en']}): word "
                               f"{w:#010x}, expected {q['exp']:#010x}")
    d.res_ready.value = 1
    for _ in range(50):
        await RisingEdge(d.clk)
        assert not u(d.res_valid), "extra result"
    dut._log.info(f"seed {seed}: {npx} pixels checked ({sum(q['en'] for q in px)} Fourier), first-beat holds "
                  f"{st['held']} cycles, max in flight {st['max_inflight']}")
    return st


@cocotb.test()
async def test_full_speed(dut):
    """No gaps, no back-pressure (the decoder alone holds first beats)."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    st = await run(dut, 1, 80, 0.0, 0.0)
    assert st["held"] > 0, "first-beat hold never exercised"


@cocotb.test()
async def test_gaps_and_backpressure(dut):
    """Random beat gaps (also inside pixels) and result back-pressure; long stalls reach the
    16-pixel in-flight limit."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    mx = 0
    for s, (g, stl) in enumerate([(0.3, 0.5), (0.05, 0.9), (0.6, 0.2), (0.0, 0.95)]):
        st = await run(dut, 10 + s, 90, g, stl)
        mx = max(mx, st["max_inflight"])
        dut.rst.value = 1
        await RisingEdge(dut.clk)
    st = await run(dut, 14, 120, 0.0, 0.5, en_p=0.15, block=3000)    # results blocked: limit reached
    mx = max(mx, st["max_inflight"])
    assert mx == 16, f"in-flight limit not reached (max {mx})"


@cocotb.test()
async def test_overflow_boundary(dut):
    """8192 / 8193 photons in one pixel (accumulator envelope / overflow rule) among normal pixels, and
    16384 / 20000 / 65535 photons in one bin (photon counter saturated, s24 sums wrapped several times)."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for sd in (21, 22, 23, 24):                # both 8192 and 8193 occur among these seeds
        await run(dut, sd, 9, 0.1, 0.3, heavy=True)
        dut.rst.value = 1
        await RisingEdge(dut.clk)
    for sd, n in ((25, 16384), (26, 20000), (27, 65535)):   # far beyond the envelope (wrapped sums)
        await run(dut, sd, 5, 0.0, 0.2, heavy=n)
        dut.rst.value = 1
        await RisingEdge(dut.clk)
