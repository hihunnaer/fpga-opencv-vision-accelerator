"""cocotb tests for hist_unit (Icarus). Parameters come from HIST_* env vars (see run_hist.py)."""
import random

import cocotb

from hist_harness import Harness, Pixel, params, write_stats


def B_of(L):
    return 1 << L


def maxL():
    return params()[0]


def photons(bins):
    return [(1, b) for b in bins]


def px(bins, L=None, cfg=0, tail_photon=True):
    """Pixel from a bin list; the TLAST beat is the last photon (or an extra empty beat)."""
    L = maxL() if L is None else L
    beats = photons(bins)
    if not tail_photon or not beats:
        beats.append((0, 0))
    return Pixel(beats, L, cfg)


async def go(dut, pixels, name, seed=1, clock=True, **kw):
    h = Harness(dut, seed, clock)
    await h.reset()
    st = await h.run(pixels, **kw)
    write_stats(name, st)
    dut._log.info(f"{name}: {st}")
    return st


@cocotb.test()
async def test_same_bin_every_cycle(dut):
    L = maxL()
    B = B_of(L)
    pixels = [px([b] * n, cfg=b) for b, n in ((0, 1), (3, 2), (5, 3), (B - 1, 4 * B), (7, 300))]
    await go(dut, pixels, "same_bin_every_cycle")


@cocotb.test()
async def test_alternating_bins(dut):
    B = B_of(maxL())
    pixels = [px([3, 9] * 150), px([0, B - 1] * 77 + [0]), px([4, 4, 5, 5] * 60),
              px([2, 3] * 3)]
    await go(dut, pixels, "alternating_bins")


@cocotb.test()
async def test_adjacent_bins(dut):
    B = B_of(maxL())
    pixels = [px([i % B for i in range(5 * B)]), px([(B - 1 - i) % B for i in range(3 * B)]),
              px([(i // 2) % B for i in range(4 * B)])]
    await go(dut, pixels, "adjacent_bins")


@cocotb.test()
async def test_distance_patterns(dut):
    """Repeat distance 1,2,3 (H1/H2/H3) and mixtures, with and without gaps."""
    pats = [[7], [7, 8], [7, 8, 9], [7, 7, 8], [7, 8, 7, 9, 7], [1, 2, 1, 1, 2, 2], [6, 6, 6, 5]]
    pixels = [px(p * 61) for p in pats]
    st = await go(dut, pixels, "distance_patterns")
    assert st["throughput_unblocked"] == 1.0


@cocotb.test()
async def test_distance_patterns_gappy(dut):
    pats = [[7], [7, 8], [7, 8, 9], [7, 7, 8], [7, 8, 7, 9, 7]]
    await go(dut, [px(p * 50) for p in pats], "distance_patterns_gappy", seed=5, p_valid=0.6)


@cocotb.test()
async def test_back_to_back_pixels(dut):
    """Many short pixels back to back with sc_ready=1: checks swap/scan/clear and period bound."""
    rng = random.Random(11)
    B = B_of(maxL())
    pixels = []
    for i in range(40):
        n = rng.choice([1, 2, 3, 5, B // 2, B + 3])
        pixels.append(Pixel([(1, rng.randrange(B)) for _ in range(n)], maxL(), i))
    st = await go(dut, pixels, "back_to_back_pixels", check_period=True)
    assert st["blocked_cycles"] > 0


@cocotb.test()
async def test_backpressure_stalled_scan(dut):
    """Pixels end while the previous scan is stalled by a random sc_ready: no loss, in_ready drops."""
    rng = random.Random(3)
    B = B_of(maxL())
    pixels = [Pixel([(1, rng.randrange(B)) for _ in range(rng.randrange(1, 40))], maxL(), i)
              for i in range(30)]
    st = await go(dut, pixels, "backpressure_stalled_scan", p_ready=0.3)
    assert st["blocked_cycles"] > 0, "expected in_ready to drop"
    # long stall bursts
    st2 = await go(dut, pixels, "backpressure_bursty", seed=4, clock=False,
                   ready_fn=lambda c: (c // 37) % 3 == 0)
    assert st2["blocked_cycles"] > 0


@cocotb.test()
async def test_empty_pixels(dut):
    B = B_of(maxL())
    pixels = [Pixel.empty(maxL(), i) for i in range(6)]
    pixels += [px([1, 2, 3]), Pixel.empty(maxL(), 99), px([B - 1] * 10), Pixel.empty(maxL(), 7)]
    # pixel whose beats are all non-photon
    pixels.append(Pixel([(0, 0)] * 20, maxL(), 5))
    await go(dut, pixels, "empty_pixels", p_ready=0.7)


@cocotb.test()
async def test_small_L(dut):
    """L < LOG2B_P (and out-of-range in_l values clamped to [4, LOG2B_P])."""
    rng = random.Random(8)
    pixels = []
    for i in range(24):
        L = rng.randrange(4, maxL() + 1)
        n = rng.randrange(1, 3 * (1 << L))
        pixels.append(Pixel([(rng.getrandbits(1) | 1 if rng.random() < 0.9 else 0,
                              rng.randrange(1 << L)) for _ in range(n)], L, i))
    # clamping: in_l=0..3 -> 4, in_l=15 -> LOG2B_P
    pixels.append(Pixel([(1, 3), (1, 15)], 2, 1000))
    pixels.append(Pixel([(1, 3), (1, 15)], 15, 1001))
    await go(dut, pixels, "small_L", p_ready=0.8, check_period=False)


@cocotb.test()
async def test_l_switch_stale_bins(dut):
    """Full-L pixel filling high bins, then small-L pixels on the same bank: no stale counts."""
    B = B_of(maxL())
    full = px(list(range(B)) * 3)
    small = [px([1, 2, 3, 15], L=4) for _ in range(4)]
    await go(dut, [full] + small + [full] + small, "l_switch_stale_bins")


@cocotb.test()
@cocotb.parametrize(seed=[1, 2, 3, 4, 5, 6])
async def test_random(dut, seed):
    rng = random.Random(seed * 7919)
    pixels = []
    L0 = maxL()
    for i in range(14 if L0 >= 10 else 40):
        L = rng.choice([L0, L0, rng.randrange(4, L0 + 1)])
        B = 1 << L
        style = rng.randrange(4)
        n = rng.choice([1, rng.randrange(1, B), rng.randrange(B, 3 * B)])
        if style == 0:
            beats = [(int(rng.random() < 0.8), rng.randrange(B)) for _ in range(n)]
        elif style == 1:  # clustered peak (realistic)
            c = rng.randrange(B)
            beats = [(1, min(B - 1, max(0, c + rng.randrange(-3, 4)))) for _ in range(n)]
        elif style == 2:  # few hot bins
            hot = [rng.randrange(B) for _ in range(3)]
            beats = [(1, rng.choice(hot)) for _ in range(n)]
        else:
            beats = [(0, 0)]
        pixels.append(Pixel(beats, L, rng.getrandbits(params()[2])))
    await go(dut, pixels, f"random_s{seed}", seed=seed,
             p_valid=rng.choice([1.0, 0.9, 0.5]), p_ready=rng.choice([1.0, 0.8, 0.4]))


@cocotb.test()
async def test_forwarding_stress_throughput(dut):
    """Continuous valid, sc_ready=1, long pixels of hazard-dense patterns: 1 beat/clk."""
    rng = random.Random(77)
    B = B_of(maxL())
    pixels = []
    for i in range(8):
        n = 4 * B + rng.randrange(B)
        hot = [rng.randrange(B) for _ in range(3)]
        bins = []
        while len(bins) < n:
            k = rng.randrange(5)
            a, b, c = hot
            bins += [[a] * 4, [a, b] * 3, [a, b, c] * 2, [a, a + 1 if a + 1 < B else a],
                     [rng.randrange(B)]][k]
        pixels.append(px(bins[:n], cfg=i))
    st = await go(dut, pixels, "forwarding_stress_throughput", p_valid=1.0, p_ready=1.0,
                  check_period=True)
    assert st["throughput_unblocked"] == 1.0, st
    # long pixels (> B+16 beats) must never block when sc_ready=1
    assert st["blocked_cycles"] == 0, st


@cocotb.test()
async def test_saturation_small_counters(dut):
    """Meaningful with small CNT_W: saturation + forwarding (sat must stick, sat_pulse counted)."""
    cnt_w = params()[1]
    sat = (1 << cnt_w) - 1
    if sat > 4096:
        n = 300
    else:
        n = 3 * sat + 5
    pixels = [px([2] * n), px([2, 3] * n), px([2, 3, 4] * n), px([2] * (sat - 1) + [2]),
              px([5] * sat), px([5] * (sat + 1))]
    await go(dut, pixels, "saturation_small_counters")


@cocotb.test(skip=params()[:2] != (4, 16))
async def test_saturation_65k(dut):
    """>65,535 hits in one bin with CNT_W=16: Hc saturates at 65535, sat_pulse per extra hit."""
    n = 65535 + 4500
    beats = [(1, 5)] * n + [(1, 6)] * 3 + [(1, 5)] * 10 + [(1, 4)]
    pixels = [Pixel(beats, 4, 0xAB), px([5, 5, 6], L=4, cfg=1)]
    st = await go(dut, pixels, "saturation_65k")
    assert st["sat_pulses"] == n + 10 - 65535
