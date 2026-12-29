"""jpeg_enc_top end-to-end on tiny images: program the core over AXI4-Lite (both
qtables, WIDTH, HEIGHT, CTRL), stream pixels over AXI4-Stream (TUSER on the first
pixel, TLAST on each line end) with random TVALID gaps and random m_axis TREADY,
and compare every output byte with the golden jpeg (taps['jpeg']) plus TLAST on the
final 0xD9 only.  Then read back BYTES_OUT / FRAMES / ID / STATUS.

The last two frames are streamed back-to-back in one pixel stream (the second SOF
waits for the first file's EOI), same geometry/tables, different content.
"""
import cocotb
from cocotb.triggers import FallingEdge, ReadOnly

from tbcommon import XVAL, Traffic, Results, golden, qt_q, qt_rand, run_stream, start, u, idle

REG = dict(ID=0x00, VERSION=0x04, CTRL=0x08, WIDTH=0x0C, HEIGHT=0x10, QTAB_SEL=0x14,
           QTAB_ADDR=0x18, QTAB_DATA=0x1C, STATUS=0x20, BYTES_OUT=0x24, FRAMES=0x30, ERRORS=0x34)

# list of jobs; each job = list of (content, w, h, color) frames sharing (w, h, color, qt)
JOBS = [
    ([('camera', 8, 8, False)], qt_q(75), 'q75'),
    ([('astronaut', 17, 23, True)], qt_q(90), 'q90'),
    ([('noise', 9, 1, True)], qt_rand(5), 'rqt5'),
    ([('noise', 1, 1, False)], qt_q(100), 'q100'),
    ([('chelsea', 7, 5, False)], qt_q(25), 'q25'),
    ([('rocket', 33, 9, True)], qt_rand(9, 'small'), 'rqt9s'),
    ([('camera', 64, 64, False)], qt_q(95), 'q95'),
    ([('checker', 16, 9, False), ('coffee', 16, 9, False)], qt_q(50), 'q50_b2b'),
]


async def axil_write(dut, addr, data):
    await FallingEdge(dut.clk)
    dut.s_axil_awaddr.value = addr
    dut.s_axil_wdata.value = data
    dut.s_axil_wstrb.value = 0xF
    dut.s_axil_awvalid.value = 1
    dut.s_axil_wvalid.value = 1
    dut.s_axil_bready.value = 1
    while True:
        await ReadOnly()
        if u(dut.s_axil_awready) and u(dut.s_axil_wready):
            break
        await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.s_axil_awvalid.value = 0
    dut.s_axil_wvalid.value = 0
    while True:
        await ReadOnly()
        if u(dut.s_axil_bvalid):
            break
        await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)


async def axil_read(dut, addr):
    await FallingEdge(dut.clk)
    dut.s_axil_araddr.value = addr
    dut.s_axil_arvalid.value = 1
    dut.s_axil_rready.value = 1
    while True:
        await ReadOnly()
        if u(dut.s_axil_arready):
            break
        await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.s_axil_arvalid.value = 0
    while True:
        await ReadOnly()
        if u(dut.s_axil_rvalid):
            v = u(dut.s_axil_rdata)
            break
        await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    return v


async def program(dut, w, h, color, qt):
    for t in range(2):
        await axil_write(dut, REG['QTAB_SEL'], t)
        await axil_write(dut, REG['QTAB_ADDR'], 0)
        for v in qt[t]:
            await axil_write(dut, REG['QTAB_DATA'], int(v))
    await axil_write(dut, REG['WIDTH'], w)
    await axil_write(dut, REG['HEIGHT'], h)
    await axil_write(dut, REG['CTRL'], 1 | (4 if color else 0))


@cocotb.test()
async def test_top_small(dut):
    res = Results('test_top_small', 'bytes')
    for sig in ('s_axil_awvalid', 's_axil_wvalid', 's_axil_bready', 's_axil_arvalid', 's_axil_rready',
                's_axis_tvalid', 's_axis_tuser', 's_axis_tlast', 'm_axis_tready'):
        getattr(dut, sig).value = 0
    dut.s_axil_awaddr.value = 0
    dut.s_axil_araddr.value = 0
    dut.s_axil_wdata.value = 0
    dut.s_axil_wstrb.value = 0
    dut.s_axis_tdata.value = 0
    await start(dut)
    reg_mism = reg_cmp = 0

    def chk(name, got, want):
        nonlocal reg_mism, reg_cmp
        reg_cmp += 1
        if got != want:
            reg_mism += 1
            res.err(dut._log, f'register {name}: got 0x{got:x} want 0x{want:x}')

    chk('ID', await axil_read(dut, REG['ID']), 0x4A504758)
    frames_done = 0
    for i, (frames, qt, label) in enumerate(JOBS):
        _, w, h, color = frames[0]
        await program(dut, w, h, color, qt)
        items, golds = [], []
        for content, fw, fh, fc in frames:
            img, taps = golden(content, fw, fh, fc, qt)
            golds.append(taps['jpeg'])
            for y in range(h):
                for x in range(w):
                    if color:
                        r, g, b = (int(c) for c in img[y, x])
                        px = g | (b << 8) | (r << 16)
                    else:
                        px = int(img[y, x])
                    items.append((px, int(x == 0 and y == 0), int(x == w - 1)))
        exp = [(int(k == len(j) - 1), b) for j in golds for k, b in enumerate(j)]
        tr = Traffic.pick(7000 + i, [0, 1, 2, 3, 5][i % 5])   # no 'full' profile here
        nfiles = len(frames)
        seen = [0]

        def drive(it):
            dut.s_axis_tdata.value = it[0]
            dut.s_axis_tuser.value = it[1]
            dut.s_axis_tlast.value = it[2]

        def read():
            last, d = u(dut.m_axis_tlast), u(dut.m_axis_tdata)
            return 'X' if XVAL in (last, d) else (last, d)

        def stop(o):
            seen[0] += o[0] == 1
            return seen[0] >= nfiles

        outs, extra, cyc, nin = await run_stream(dut, items, drive, dut.s_axis_tvalid, dut.s_axis_tready,
                                                 dut.m_axis_tvalid, dut.m_axis_tready, read, tr, stop=stop,
                                                 timeout=200 * len(exp) + 400 * len(items) + 20000, drain=64)
        mism = res.compare(dut._log, f'job {label}', outs, exp, extra, fmt=lambda k: f'byte {k} (tlast,byte)')
        if len(outs) > len(exp):
            mism += len(outs) - len(exp)
            res.err(dut._log, f'job {label}: {len(outs)} bytes, want {len(exp)}')
        if nin != len(items):
            mism += 1
            res.err(dut._log, f'job {label}: only {nin}/{len(items)} pixels accepted')
        frames_done += nfiles
        await idle(dut, 4)
        chk(f'BYTES_OUT[{label}]', await axil_read(dut, REG['BYTES_OUT']), len(golds[-1]))
        chk(f'FRAMES[{label}]', await axil_read(dut, REG['FRAMES']), frames_done)
        chk(f'STATUS[{label}]', await axil_read(dut, REG['STATUS']), 0)
        names = '+'.join(f'{c}_{fw}x{fh}' for c, fw, fh, _ in frames)
        res.case(f'{names}_{"c444" if color else "gray"}_{label}', len(exp), mism, cyc, tr,
                 files=nfiles, pixels=len(items))
    chk('ERRORS', await axil_read(dut, REG['ERRORS']), 0)
    res.notes['register_checks'] = reg_cmp
    res.notes['register_mismatches'] = reg_mism
    res.mismatches += reg_mism
    res.finish(dut._log)
