"""cocotb tests for h264_cavlc_blk vs golden cavlc_block() (bit-exact)."""
import cocotb
from cocotb.triggers import FallingEdge

from tb_common import get_rng, setup_clock_reset, summary
import h264_golden as G
import cavlc_tables as T


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def nc_class_values(tab):
    """all nC values of a table class (tab 4 = chroma DC)."""
    return {0: [0, 1], 1: [2, 3], 2: [4, 5, 6, 7], 3: list(range(8, 17)), 4: [-1]}[tab]


def tab_of(nc):
    return 4 if nc == -1 else G.nc_table(nc)


def t1_of(coeffs):
    t1 = 0
    for c in reversed([c for c in coeffs if c != 0]):
        if abs(c) == 1 and t1 < 3:
            t1 += 1
        else:
            break
    return t1


def level_trace(rev_levels, t1, tc):
    """coverage only: (suffixLength, level, levelCode, prefix) per coded level
    (mirrors the spec; expected bits always come from the golden model)."""
    sl = 1 if (tc > 10 and t1 < 3) else 0
    out = []
    for i, lev in enumerate(rev_levels):
        lc = 2 * lev - 2 if lev > 0 else -2 * lev - 1
        if i == 0 and t1 < 3:
            lc -= 2
        if sl == 0:
            prefix = lc if lc < 14 else (14 if lc < 30 else 15)
        else:
            prefix = (lc >> sl) if lc < (15 << sl) else 15
        out.append((sl, lev, lc, prefix))
        sl = max(sl, 1)
        if abs(lev) > (3 << (sl - 1)) and sl < 6:
            sl += 1
    return out


class Coverage:
    def __init__(self):
        self.token = set()      # (tab, tc, t1)
        self.tz = set()         # (cdc, tc, tz)
        self.rb = set()         # (zlc, run)
        self.lvl = set()        # misc tags

    def add(self, coeffs, nc, max_num):
        nz = [i for i, c in enumerate(coeffs) if c != 0]
        tc = len(nz)
        t1 = t1_of(coeffs)
        self.token.add((tab_of(nc), tc, t1))
        if tc == 0:
            return
        tz = nz[-1] + 1 - tc
        if tc < max_num:
            self.tz.add((nc == -1, tc, tz))
        zl = tz if tc < max_num else 0
        pos = list(reversed(nz))
        for k in range(tc - 1):
            if zl <= 0:
                break
            run = pos[k] - pos[k + 1] - 1
            self.rb.add((min(zl, 7), run))
            zl -= run
        rev = [coeffs[i] for i in reversed(nz)]
        for sl, lev, lc, prefix in level_trace(rev[t1:], t1, tc):
            if prefix >= 14:
                self.lvl.add(('prefix', sl, prefix))
            if abs(lev) == 2063:
                self.lvl.add(('2063', sl, lev > 0))
            if 1 <= sl <= 5:
                thr = 3 << (sl - 1)
                if abs(lev) in (thr, thr + 1):
                    self.lvl.add(('inc', sl, abs(lev) - thr))
            if tc > 10:
                self.lvl.add(('tc>10', sl if sl < 2 else 2, t1 == 3))
        if tc in (10, 11) and t1 < 3 and tc > t1:
            self.lvl.add(('tc_boundary', tc))


def block_from(max_num, pos_desc, vals_desc):
    c = [0] * max_num
    for p, v in zip(pos_desc, vals_desc):
        assert v != 0
        c[p] = v
    return c


def rand_nonzero(rng, maxabs):
    return rng.choice((-1, 1)) * rng.randint(1, maxabs)


def make_tc_t1_block(rng, max_num, tc, t1, maxabs=20):
    """random block with exactly TotalCoeff=tc, TrailingOnes=t1."""
    if tc == 0:
        return [0] * max_num
    tz = rng.randint(0, max_num - tc)
    hi = tc + tz - 1
    pos = [hi] + sorted(rng.sample(range(hi), tc - 1), reverse=True)
    vals = []
    for k in range(tc):
        if k < t1:
            vals.append(rng.choice((-1, 1)))
        elif k == t1 and t1 < 3:
            vals.append(rng.choice((-1, 1)) * rng.randint(2, max(2, maxabs)))
        else:
            vals.append(rand_nonzero(rng, maxabs))
    c = block_from(max_num, pos, vals)
    assert t1_of(c) == t1
    return c


# ----------------------------------------------------------------------------
# driver: back-to-back blocks, random code_ready, everything sampled at the
# falling edge (registered DUT outputs are stable there)
# ----------------------------------------------------------------------------
async def run_blocks(dut, rng, blocks, ready_prob=0.7, gap_prob=0.2, cov=None):
    """blocks: list of (coeffs[max_num], nc, max_num). returns (blocks, codewords, mismatches)."""
    mism = 0
    ncodes = 0
    idx = 0
    cur = None
    got_bits = []
    cycles_idle = 0
    log = dut._log
    await FallingEdge(dut.clk)
    while True:
        dut.start.value = 0
        done = int(dut.done.value)
        busy = int(dut.busy.value)
        if done:
            if cur is None:
                mism += 1
                log.error('done without a block')
            else:
                coeffs, nc, max_num = cur
                codes, tc = G.cavlc_block(coeffs, nc, max_num)
                exp = ''.join(format(v, '0%db' % n) for n, v in codes)
                got = ''.join(got_bits)
                rtc = int(dut.total_coeff.value)
                if got != exp or rtc != tc:
                    mism += 1
                    if mism <= 10:
                        log.error('MISMATCH nc=%d max=%d coeffs=%s\n exp=%s tc=%d\n got=%s tc=%d',
                                  nc, max_num, coeffs, exp, tc, got, rtc)
                if cov is not None:
                    cov.add(coeffs, nc, max_num)
                cur = None
        if cur is None and idx == len(blocks) and not busy:
            break
        if not busy and cur is None and idx < len(blocks) and rng.random() >= gap_prob:
            coeffs, nc, max_num = blocks[idx]
            idx += 1
            packed = 0
            for k in range(16):
                v = coeffs[k] if k < max_num else rng.randint(-32768, 32767)   # ignored lanes: garbage
                packed |= (v & 0xFFFF) << (16 * k)
            dut.coefs.value = packed
            dut.nc.value = nc & 0x3F
            dut.max_num.value = max_num
            dut.start.value = 1
            cur = (coeffs, nc, max_num)
            got_bits = []
        r = 1 if rng.random() < ready_prob else 0
        dut.code_ready.value = r
        if int(dut.code_valid.value) and r:
            n = int(dut.code_len.value)
            b = int(dut.code_bits.value)
            ncodes += 1
            if not (1 <= n <= 32) or (b >> n) != 0 or cur is None:
                mism += 1
                log.error('bad codeword len=%d bits=%x cur=%s', n, b, cur)
            else:
                got_bits.append(format(b, '0%db' % n))
        cycles_idle = cycles_idle + 1 if busy else 0
        assert cycles_idle < 2000, 'DUT hang'
        await FallingEdge(dut.clk)
    return len(blocks), ncodes, mism


# ----------------------------------------------------------------------------
# tests
# ----------------------------------------------------------------------------
@cocotb.test()
async def test_exhaustive_coeff_token(dut):
    """every (TotalCoeff, TrailingOnes) of all 5 coeff_token tables, every nC value."""
    await setup_clock_reset(dut)
    rng = get_rng('token')
    blocks = []
    for tab in range(5):
        ncs = nc_class_values(tab)
        max_tc = 4 if tab == 4 else 16
        for tc in range(max_tc + 1):
            for t1 in range(min(3, tc) + 1):
                for rep in range(max(4, len(ncs))):
                    nc = ncs[rep % len(ncs)]
                    if tab == 4:
                        mn = 4
                    else:
                        mn = 16 if (tc == 16 or rep % 2 == 0) else 15
                    blocks.append((make_tc_t1_block(rng, mn, tc, t1, maxabs=rng.choice((3, 20, 2063))), nc, mn))
    cov = Coverage()
    nb, ncw, mism = await run_blocks(dut, rng, blocks, ready_prob=0.6, cov=cov)
    want = {(tab, i // 4, i % 4) for tab in range(4) for i, e in enumerate(T.COEFF_TOKEN[tab]) if e[0]} | \
           {(4, i // 4, i % 4) for i, e in enumerate(T.CHROMA_DC_COEFF_TOKEN) if e[0]}
    missing = want - cov.token
    summary(dut._log, 'cavlc_blk.coeff_token', nb, mism + len(missing),
            'codewords=%d entries=%d/%d' % (ncw, len(want & cov.token), len(want)))


@cocotb.test()
async def test_exhaustive_total_zeros(dut):
    """every total_zeros value for every TotalCoeff (4x4 max 15/16 and chroma DC)."""
    await setup_clock_reset(dut)
    rng = get_rng('tz')
    blocks = []
    for mn in (4, 15, 16):
        for tc in range(1, mn):
            for tz in range(0, mn - tc + 1):
                for rep in range(3):
                    hi = tc + tz - 1
                    pos = [hi] + sorted(rng.sample(range(hi), tc - 1), reverse=True)
                    vals = [rand_nonzero(rng, rng.choice((1, 3, 40))) for _ in range(tc)]
                    nc = -1 if mn == 4 else rng.randint(0, 16)
                    blocks.append((block_from(mn, pos, vals), nc, mn))
    cov = Coverage()
    nb, ncw, mism = await run_blocks(dut, rng, blocks, ready_prob=0.8, cov=cov)
    want = {(False, tc, tz) for tc in range(1, 16) for tz in range(len(T.TOTAL_ZEROS[tc - 1]))} | \
           {(True, tc, tz) for tc in range(1, 4) for tz in range(len(T.CHROMA_DC_TOTAL_ZEROS[tc - 1]))}
    missing = want - cov.tz
    summary(dut._log, 'cavlc_blk.total_zeros', nb, mism + len(missing),
            'codewords=%d entries=%d/%d' % (ncw, len(want & cov.tz), len(want)))


@cocotb.test()
async def test_exhaustive_run_before(dut):
    """every run_before entry for zerosLeft 1..6 and >6 (zerosLeft up to 14)."""
    await setup_clock_reset(dut)
    rng = get_rng('rb')
    blocks = []
    for zl in range(1, 15):
        for run in range(0, zl + 1):
            for rep in range(3):
                # two coefficients: a = zl+1 (so total_zeros = zl), b = a-run-1
                a = zl + 1
                b = a - run - 1
                extra = []
                if rep == 2 and b > 0:
                    # more coefficients below b: later run_befores with smaller zerosLeft
                    extra = sorted(rng.sample(range(b), rng.randint(1, b)), reverse=True)
                pos = [a, b] + extra
                vals = [rand_nonzero(rng, rng.choice((1, 5))) for _ in pos]
                mn = 16 if a == 15 else rng.choice((15, 16))
                blocks.append((block_from(mn, pos, vals), rng.randint(0, 16), mn))
    # chroma DC runs
    for _ in range(200):
        c = [rng.choice((0, 0, 1, -1, 2, -7)) for _ in range(4)]
        blocks.append((c, -1, 4))
    cov = Coverage()
    nb, ncw, mism = await run_blocks(dut, rng, blocks, ready_prob=0.5, cov=cov)
    want = {(zlc, run) for zlc in range(1, 8) for run in range(len(T.RUN_BEFORE[zlc - 1]))}
    missing = want - cov.rb
    summary(dut._log, 'cavlc_blk.run_before', nb, mism + len(missing),
            'codewords=%d entries=%d/%d' % (ncw, len(want & cov.rb), len(want)))


RAMP = {0: [], 1: [2], 2: [4], 3: [4, 7], 4: [4, 7, 13], 5: [4, 7, 13, 25], 6: [4, 7, 13, 25, 49]}


def lev_of_lc(lc):
    return lc // 2 + 1 if lc % 2 == 0 else -(lc + 1) // 2


@cocotb.test()
async def test_level_escapes(dut):
    """level_prefix 14/15 for every suffixLength 0..6, +-2063, suffixLength
    increment boundaries, initial suffixLength=1 rule (TotalCoeff>10, T1<3)."""
    await setup_clock_reset(dut)
    rng = get_rng('lvl')
    blocks = []

    def emit(rev, t1=0, mn=16, nc=None, fill_tc=None):
        """rev: values in reverse scan order (first T1 trailing ones if t1)."""
        tc = len(rev)
        if fill_tc is not None and fill_tc > tc:
            rev = rev + [rand_nonzero(rng, 3) for _ in range(fill_tc - tc)]
            tc = fill_tc
        if tc > mn:
            return
        hi = rng.randint(tc - 1, mn - 1)
        pos = [hi] + sorted(rng.sample(range(hi), tc - 1), reverse=True)
        c = block_from(mn, pos, rev)
        if t1_of(c) != t1:
            return
        blocks.append((c, rng.randint(0, 16) if nc is None else nc, mn))

    for s in range(7):
        thr = 15 << s if s else 14
        lcs = set(range(max(0, thr - 3), thr + 3)) | {4124, 4125}
        if s == 0:
            lcs |= set(range(0, 34))
        if s >= 1:
            ithr = 3 << (s - 1)
            for a in (ithr, ithr + 1):
                lcs |= {2 * a - 2, 2 * a - 1}
        for lc in sorted(lcs):
            for adj in (0, 2):
                L = lev_of_lc(lc + (adj if s == 0 else 0))
                if abs(L) > 2063:
                    continue
                for probe in ([], [5], [-100, 3], [2063]):
                    if s == 0:
                        if adj == 2:
                            if abs(L) == 1:
                                continue
                            emit([L] + probe)                 # first level, T1=0 -> levelCode-2
                        else:
                            emit([1, -1, 1, L] + probe, t1=3)  # T1=3 -> no adjustment
                            emit([1, -1, 1, L] + probe, t1=3, fill_tc=12)   # tc>10, T1=3: sL stays 0
                    else:
                        if adj:
                            continue
                        emit(RAMP[s] + [L] + probe)
                        if s == 1:
                            emit([L] + probe, fill_tc=11 + rng.randint(0, 5))   # initial sL=1
                            emit([-1, L] + probe, t1=1, fill_tc=12)
    # initial suffixLength boundary: TotalCoeff 10 (sL=0) vs 11 (sL=1), all T1 counts
    for tcb in (9, 10, 11, 12):
        for t1 in range(4):
            for L in (2, 3, 7, 8, -7, -8, 15, 16, -15, -16, 2063, -2063):
                emit([rng.choice((1, -1)) for _ in range(t1)] + [L], t1=t1, fill_tc=tcb)
    # explicit 2063 / -2063 everywhere
    for s in range(7):
        for L in (2063, -2063, 2062, -2062):
            emit(RAMP[s] + [L, L])
            emit(RAMP[s] + [1, L], t1=0) if s >= 2 else None
    # chroma DC escapes
    for L in (2063, -2063, 15, -15, 8, -8, 16, -16):
        for t1 in range(4):
            c = [L] + [rng.choice((1, -1)) for _ in range(t1)] + [0] * (3 - t1)
            c = c[:4]
            if t1_of(c) == min(t1, 3):
                blocks.append((c, -1, 4))
    cov = Coverage()
    nb, ncw, mism = await run_blocks(dut, rng, blocks, ready_prob=0.7, cov=cov)
    want = {('prefix', 0, 14)} | {('prefix', s, 15) for s in range(7)} | \
           {('2063', s, p) for s in range(7) for p in (False, True)} | \
           {('inc', s, d) for s in range(1, 6) for d in (0, 1)} | \
           {('tc>10', 1, False), ('tc>10', 0, True), ('tc_boundary', 10), ('tc_boundary', 11)}
    missing = want - cov.lvl
    if missing:
        dut._log.error('level coverage missing: %s', sorted(missing))
    summary(dut._log, 'cavlc_blk.level_escapes', nb, mism + len(missing),
            'codewords=%d cov=%d/%d' % (ncw, len(want & cov.lvl), len(want)))


def random_block(rng):
    kind = rng.choice(('sparse', 'dense', 'large', 'small', 'ones', 'mixed', 'empty', 'tail'))
    mn = rng.choice((4, 15, 16))
    nc = -1 if mn == 4 else rng.randint(0, 16)
    c = [0] * mn
    if kind == 'empty':
        return c, nc, mn
    density = {'sparse': 0.15, 'dense': 0.9, 'large': 0.5, 'small': 0.6, 'ones': 0.5,
               'mixed': rng.random(), 'tail': 0.3}[kind]
    for i in range(mn):
        if rng.random() < density:
            if kind == 'large':
                v = rng.randint(1, 2063)
            elif kind in ('small', 'sparse'):
                v = rng.randint(1, 3)
            elif kind == 'ones':
                v = 1
            elif kind == 'tail':
                v = rng.randint(1, 2063) if i < 3 else 1
            else:
                v = rng.choice((1, 1, 2, 3, rng.randint(1, 64), rng.randint(1, 2063)))
            c[i] = v * rng.choice((-1, 1))
    return c, nc, mn


@cocotb.test()
async def test_random_blocks(dut):
    """thousands of random blocks, mixed distributions, random back-pressure."""
    await setup_clock_reset(dut)
    rng = get_rng('rand')
    total_b = total_cw = total_m = 0
    cov = Coverage()
    for ready_prob, n in ((1.0, 1500), (0.7, 1500), (0.3, 1000), (0.9, 1000)):
        blocks = [random_block(rng) for _ in range(n)]
        nb, ncw, mism = await run_blocks(dut, rng, blocks, ready_prob=ready_prob,
                                         gap_prob=0.0 if ready_prob == 1.0 else 0.2, cov=cov)
        total_b += nb
        total_cw += ncw
        total_m += mism
    summary(dut._log, 'cavlc_blk.random', total_b, total_m,
            'codewords=%d token_cov=%d tz_cov=%d rb_cov=%d' % (total_cw, len(cov.token), len(cov.tz), len(cov.rb)))


@cocotb.test()
async def test_throughput(dut):
    """with code_ready=1: one codeword per cycle after a 6-cycle start latency
    (input register + 3 analysis stages + level prefetch) and 2 cycles per run_before
    codeword (S_RUNP prep) -- latency added for 50 MHz timing."""
    await setup_clock_reset(dut)
    rng = get_rng('tput')
    mism = 0
    n = 0
    for _ in range(200):
        c, nc, mn = random_block(rng)
        codes, _ = G.cavlc_block(c, nc, mn)
        # expected number of RTL codewords: token(+T1 signs) + levels + tz + runs
        nz = [i for i, v in enumerate(c) if v != 0]
        tc = len(nz)
        t1 = t1_of(c)
        n_exp = 1
        n_run = 0
        if tc:
            n_exp += tc - t1
            if tc < mn:
                n_exp += 1
                zl = nz[-1] + 1 - tc
                pos = list(reversed(nz))
                for k in range(tc - 1):
                    if zl <= 0:
                        break
                    zl -= pos[k] - pos[k + 1] - 1
                    n_exp += 1
                    n_run += 1
        packed = 0
        for k in range(mn):
            packed |= (c[k] & 0xFFFF) << (16 * k)
        dut.coefs.value = packed
        dut.nc.value = nc & 0x3F
        dut.max_num.value = mn
        dut.code_ready.value = 1
        dut.start.value = 1
        await FallingEdge(dut.clk)
        dut.start.value = 0
        cyc = 0
        while not int(dut.done.value):
            await FallingEdge(dut.clk)
            cyc += 1
        n += 1
        # cycles from start edge to done = 5 (input reg + ANA1 + ANA2 + ANA2B + ANA3)
        #   + n_exp codes + n_run (one S_RUNP per run_before code) + 1 (done reg)
        if cyc != n_exp + n_run + 5:
            mism += 1
            dut._log.error('throughput: %d codewords took %d cycles (coeffs=%s)', n_exp, cyc, c)
    summary(dut._log, 'cavlc_blk.throughput', n, mism)
