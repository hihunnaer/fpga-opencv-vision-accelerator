"""Generate the streamdet top level for one folding factor F.

usage (from the repository root):
  python3 python/streamdet/gen_rtl.py --model model/streamdet_int.npz --F 4 [--max-w 128]
                                      [--out rtl/generated/F4]
  python3 python/streamdet/gen_rtl.py --random-seed 1 --F 16 --out rtl/generated/F16_rand1

Outputs in <out>/:
  streamdet_top.sv       module `streamdet_top`, ports exactly docs/contract.md §7
  l{1..5}_w.hex          weight ROMs     (romfmt.write_weight_rom)
  l{1..5}_q.hex          requant params  (romfmt.write_qparam_rom)
  params.json            per-layer folding, MACs, FIFO depths, ROM sizes, packet version ("pkt"),
                         head channels ("head_channels")
Packet format (docs/contract.md §4.4): --pkt 2 (default, v2.2: sub-cell centre offset + version field) or
--pkt 1 (legacy v1; the nano variant picks v1 for a 12-channel and v2 for a 14-channel model). A 12-channel model (no offset head) in a v2 top sends
the cell-centre offset code 4.
ROM paths inside the RTL are RELATIVE TO THE REPO ROOT (all tools run from the repo root).

Inter-layer FIFO depths come from the analytic model in docs/fifo_sizing.md (fifo_depths()).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from streamdet import golden, romfmt  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


# ----------------------------------------------------------------------------- analysis
def layer_table(F: int, cin0: int = 1, nhead: int = golden.HEAD_V2):
    """cin0: input channels of L1 (1 = grey; 2 = PCB reference + test, golden.PCB_LAYERS, docs/pcb.md).
    nhead: head channels (14 = with centre offset, v2.2; 12 = models exported before v2.2)."""
    rows = []
    base = golden.LAYERS[:-1] + [golden.LAYERS[-1][:2] + (nhead,) + golden.LAYERS[-1][3:]]
    layers = base if cin0 == 1 else [(base[0][0], cin0) + tuple(base[0][2:])] + base[1:]
    for i, (name, cin, cout, k, pool, kind) in enumerate(layers):
        T = romfmt.layer_intervals(F)[i]
        simd, pe, fold = romfmt.fold_params(cin, cout, T)
        rows.append(dict(name=name, cin=cin, cout=cout, k=k, pool=pool, out_kind=kind,
                         interval=T, simd=simd, pe=pe, p=simd * pe, fold=fold,
                         util=fold / T, macs_per_clk=pe * simd * k * k,
                         rom_depth=fold, rom_width=pe * simd * k * k * 4,
                         rom_bits=fold * pe * simd * k * k * 4,
                         qrom_depth=cout, qrom_width=64))
    return rows


MIN_W = 16   # smallest legal image width (contract §4.1): least line-buffer slack
MAX_H = 512  # largest legal image height (contract §4.1): Hg <= 64 fits the 6-bit cell_y


def boundary_model(fold_prod: int, fold_cons: int, w_cons: int, pooled: bool, k_cons: int):
    """Peak line-buffer demand of the consumer conv for one row burst (docs/fifo_sizing.md).

    pooled boundary: the producer conv emits its row at worst at 1 pixel / fold_prod clocks
    (it runs at its fold rate whenever it has a backlog, e.g. the last row of every frame);
    the pool forwards every 2nd pixel of every 2nd row -> W' pixels at 1 / (2*fold_prod).
    During that burst the consumer serves 1 pixel / fold_cons, so the write-ahead grows by
        W' * (1 - a),  a = 2*fold_prod / fold_cons   (>= 0)
    on top of the fetch threshold W'+1 (+1 column in flight). The 3-slot line buffer accepts
    while D <= 2W'-1; anything above must wait in the FIFO.
    """
    if k_cons == 1:                      # conv1x1: 1-entry hold, freed every fold_cons
        excess = 0 if fold_cons <= fold_prod else 1
        return dict(a=None, peak_D=1, cap_D=1, excess=excess)
    a = (2 * fold_prod if pooled else fold_prod) / fold_cons
    peak = w_cons + 2 + math.ceil(w_cons * max(0.0, 1.0 - a))
    cap = 2 * w_cons - 1
    return dict(a=a, peak_D=peak, cap_D=cap, excess=max(0, peak - cap))


def fifo_depths(F: int, max_w: int, cin0: int = 1, nhead: int = golden.HEAD_V2):
    """Analytic inter-layer FIFO depths: depth = 2 + excess(W'_min) where excess is the
    number of words the consumer line buffer cannot take at the peak of the worst burst
    (smallest image width -> least slack). 2 = one word in flight + one word of margin, it
    also makes the FIFO a register slice (no combinational ready chain across layers)."""
    t = layer_table(F, cin0, nhead)
    out = {}
    for src, dst in [(0, 1), (1, 2), (2, 3), (3, 4)]:
        pooled = t[src]["pool"]
        w_min = MIN_W >> dst
        w_max = max_w >> dst
        m = boundary_model(t[src]["fold"], t[dst]["fold"], w_min, pooled, t[dst]["k"])
        m_big = boundary_model(t[src]["fold"], t[dst]["fold"], w_max, pooled, t[dst]["k"])
        out[f"L{src + 1}->L{dst + 1}"] = dict(
            depth=2 + m["excess"],
            expected_max_level=dict(at_min_w=1 + m["excess"], at_max_w=1 + m_big["excess"]),
            producer_fold=t[src]["fold"], producer_interval=t[src]["interval"],
            consumer_fold=t[dst]["fold"], consumer_interval=t[dst]["interval"],
            pooled=pooled, burst_ratio_a=m["a"],
            consumer_w_min=w_min, peak_D_at_min_w=m["peak_D"], linebuf_cap_at_min_w=m["cap_D"],
            consumer_w_max=w_max, peak_D_at_max_w=m_big["peak_D"], linebuf_cap_at_max_w=m_big["cap_D"])
    return out


def det_fifo_depth(max_w: int):
    wg = max_w // 8
    per_row = math.ceil(wg / 2)
    return max(16, 1 << math.ceil(math.log2(per_row + 1))), per_row


# ----------------------------------------------------------------------------- video overlay sizing
LAT_CONST_PX = 256   # pipeline latency not proportional to W, in input pixels (docs/overlay.md §5)


def input_rows_for_grid_row(K: int) -> int:
    """Last input row the dataflow needs before sd_peak can finish grid row K (docs/overlay.md §5):
    the peak decides row K while it processes head row K+1; every 3x3 conv needs the next row of
    its input before it emits a row (docs/design-decisions.md §3) and every 2x2 pool needs both rows."""
    r = K + 1                                  # head row K+1 (L5 is 1x1: same row)
    for (name, cin, cout, k, pool, kind) in reversed(golden.LAYERS):
        if pool:
            r = 2 * r + 1
        if k == 3:
            r += 1
    return r


def overlay_sizing(F: int, max_w: int, hmax_half: int):
    """Analytic delay-line depth and record-ring depth of sd_overlay (docs/overlay.md §5, §6)."""
    assert 1 <= hmax_half <= 63, "HMAX_HALF must fit the 6-bit half-size fields of the ring"
    A = input_rows_for_grid_row(0)             # 30: grid row K needs input rows <= 8K + A
    assert all(input_rows_for_grid_row(k) == 8 * k + A for k in range(8))
    t = layer_table(F)
    l4_row_lines = (t[3]["interval"] // golden.STRIDE) / F   # head row compute time in input lines
    # row y may be emitted once grid rows <= K(y) = floor((y + HMAX) / 8) are complete (v2.2: a box centre of
    # grid row K lies anywhere in 8K..8K+7, sub-cell offset; it was floor((y + HMAX - 4) / 8) with the fixed
    # cell centre 8K+4) (rows K >= Hg-2 complete only with the end-of-frame record)
    rows_min = max(hmax_half + A + 1, hmax_half + 16)          # deadlock freedom (timing free)
    rows_nostall = hmax_half + A + 1 + math.ceil(l4_row_lines) + 2   # + L4 row + 2 rows slack
    d_min = rows_min * max_w
    d_nostall = rows_nostall * max_w + LAT_CONST_PX
    depth = max(d_min, d_nostall)
    # ring: records that can be live at once (between the painter's row and the newest decided
    # row, which is at most `depth` input pixels ahead), worst case over all legal widths
    worst = 0
    for W in range(MIN_W, max_w + 1, 8):
        wg = W // 8
        ahead_rows = math.ceil((hmax_half + 8 + depth / W) / 8) + 2   # grid rows spanned (centre in 8K..8K+7)
        frames = math.ceil(ahead_rows / 2) + 1                       # frames have >= 2 grid rows
        dets = math.ceil(wg / 2) * (2 * math.ceil(ahead_rows / 2) + 1)  # 3x3 NMS: <= 1 per 2x2 cells (+ frame seams)
        worst = max(worst, dets + frames)
    ring_aw = max(4, math.ceil(math.log2(worst)))
    return dict(hmax_half=hmax_half, input_rows_needed_for_grid_row_K=f"8K+{A}",
                l4_row_lines=l4_row_lines, lat_const_px=LAT_CONST_PX,
                dl_rows_deadlock_free=rows_min, dl_rows_no_stall=rows_nostall,
                dl_depth_min=d_min, dl_depth_no_stall=d_nostall, dl_depth=depth,
                dl_bits=depth * 9, frame_bits_max_w_x_max_h=max_w * MAX_H * 8,
                frame_bits_max_w_sq=max_w * max_w * 8,
                ring_live_records_bound=worst, ring_aw=ring_aw, ring_depth=1 << ring_aw,
                ring_bits=(1 << ring_aw) * 35, row_bank_bits=2 * max_w * 5)


# ----------------------------------------------------------------------------- nano (iCE40 UP5K)
# docs/nano.md. Architecture comes from the integer model (`arch`, golden.layers_of); the options
# below are implementation knobs that only matter on a LUT-RAM-less, 5k-LUT device.
NANO_DEFAULTS = dict(
    engine="serial",  # "serial": sd_nano_conv (1 MAC/clk per layer) + sd_nano_peak (docs/nano.md §3);
                      # "std": the full design's sd_conv3x3/sd_conv1x1 + sd_peak (measured: does not fit)
    F=None,         # serial: smallest multiple of 8 with NSTEP + 12 <= T for every layer; std: 16
    odepth=2,       # std: min conv output FIFO (FFs on iCE40: no LUT-RAM); raised to the in-flight bound
    det_depth=2,    # detection output FIFO (back-pressure is lossless, depth only buffers TREADY gaps)
    rq_low=16,      # requant split: a[15:0]*M0 is a 16u x 16u product = one SB_MAC16
    fifos="none",   # inter-layer FIFOs: "none" = pool/conv output register feeds the next conv directly
)
SERIAL_OVERHEAD = 14   # sd_nano_conv: clocks per conv pixel beyond NSTEP (pipeline drain, pool RMW, handover)


def nano_min_F(layers, engine):
    if engine != "serial":
        return 16
    F = 8
    while any(cout * cin * k * k + SERIAL_OVERHEAD > T
              for (_n, cin, cout, k, _p, _kd), T in zip(layers, intervals_of(F, layers))):
        F += 8
    return F


def intervals_of(F: int, layers):
    """Input pixel interval T_l = F * 4^(pools before layer l) (contract §5, any architecture)."""
    out, t = [], F
    for L in layers:
        out.append(t)
        t *= 4 ** int(L[4])            # pool = number of 2x2 pools after the layer
    return out


def nano_layer_table(F: int, layers):
    rows = []
    for (name, cin, cout, k, pool, kind), T in zip(layers, intervals_of(F, layers)):
        simd, pe, fold = romfmt.fold_params(cin, cout, T)
        rows.append(dict(name=name, cin=cin, cout=cout, k=k, pool=pool, out_kind=kind,
                         interval=T, simd=simd, pe=pe, p=simd * pe, fold=fold,
                         util=fold / T, macs_per_clk=pe * simd * k * k,
                         rom_depth=fold, rom_width=pe * simd * k * k * 4,
                         rom_bits=fold * pe * simd * k * k * 4,
                         qrom_depth=cout, qrom_width=64))
    return rows


def nano_fifo_depths(t, max_w: int):
    """fifo_depths() for an arbitrary layer chain (same analytic model, docs/fifo_sizing.md)."""
    out, shift = {}, 0
    for src in range(len(t) - 1):
        dst = src + 1
        npool = int(t[src]["pool"])
        shift += npool
        pooled = npool > 0
        w_min, w_max = max(1, MIN_W >> shift), max_w >> shift
        # n chained pools forward one pixel per 2^n producer pixels of every 2^n-th row: the burst
        # rate is that of a single pool with a 2^(n-1) times slower producer
        fp = t[src]["fold"] * (2 ** (npool - 1) if npool else 1)
        m = boundary_model(fp, t[dst]["fold"], w_min, pooled, t[dst]["k"])
        m_big = boundary_model(fp, t[dst]["fold"], w_max, pooled, t[dst]["k"])
        out[f"L{src + 1}->L{dst + 1}"] = dict(
            depth=2 + m["excess"],
            expected_max_level=dict(at_min_w=1 + m["excess"], at_max_w=1 + m_big["excess"]),
            producer_fold=t[src]["fold"], consumer_fold=t[dst]["fold"], pooled=pooled,
            consumer_w_min=w_min, consumer_w_max=w_max)
    return out


def bias_bits(model, i, layers):
    """Smallest BIASW (<= 32) such that every bias of layer i fits BIASW-bit two's complement, and
    never below the accumulator bound (the core takes ACCW = max(BIASW, SUMB) + 1)."""
    b = np.asarray(model[f"b{i}"], np.int64)
    need = 2
    while not np.all((b >= -(1 << (need - 1))) & (b < (1 << (need - 1)))):
        need += 1
    assert need <= 32
    return need


def gen_nano(model: dict, F: int, max_w: int, out_dir: Path, source: str, opts: dict, pkt: int | None = None):
    layers = golden.layers_of(model)
    n = len(layers)
    nh = int(layers[-1][2])
    # packet: v1 for a 12-channel head (the committed nano model up to v2.1), v2 for a 14-channel head
    pkt = pkt or (golden.PKT_V2 if nh >= golden.HEAD_V2 else golden.PKT_V1)
    v2 = pkt == golden.PKT_V2
    assert opts["engine"] == "serial" or not v2, "--engine std: packet v1 only"
    hbits = 16 * nh
    ver_s = ", .VERSION(32'h00020000)" if v2 else ""
    assert layers[-1][3] == 1 and not layers[-1][4], "head must be a 1x1 conv without pool"
    assert all(L[3] == 3 for L in layers[:-1]), "hidden layers must be 3x3 convs"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        rel = out_dir.resolve().relative_to(ROOT)
    except ValueError:
        rel = out_dir.resolve()
    t = nano_layer_table(F, layers)
    serial = opts["engine"] == "serial"
    if serial:
        for L in t:   # one MAC per clock: fold = steps per output pixel
            L.update(simd=1, pe=1, p=1, fold=L["cin"] * L["cout"] * L["k"] ** 2, macs_per_clk=1,
                     rom_depth=L["cin"] * L["cout"] * L["k"] ** 2, rom_width=4)
            L["rom_bits"] = 4 * L["rom_depth"]
            L["util"] = L["fold"] / L["interval"]
            L["clk_per_px_max"] = L["fold"] + SERIAL_OVERHEAD
        bad = [f"{L['name']} {L['clk_per_px_max']} > T={L['interval']}" for L in t
               if L["clk_per_px_max"] > L["interval"]]
    else:
        bad = [f"{L['name']} fold={L['fold']}" for L in t if L["fold"] < 2]
    if bad:
        raise SystemExit(f"F={F} unsupported for this architecture ({', '.join(bad)})")
    fd = nano_fifo_depths(t, max_w)
    fi_depth = 8
    det_depth = opts["det_depth"]
    roms, accw = {}, {}
    for i, L in enumerate(t, start=1):
        wf, qf = out_dir / f"l{i}_w.hex", out_dir / f"l{i}_q.hex"
        if serial:
            romfmt.write_weight_rom_serial(str(wf), model[f"w{i}"])
        else:
            romfmt.write_weight_rom(str(wf), model[f"w{i}"], L["simd"], L["pe"])
        romfmt.write_qparam_rom(str(qf), model[f"b{i}"], model[f"m{i}"], model[f"s{i}"])
        roms[i] = (f"{rel}/l{i}_w.hex", f"{rel}/l{i}_q.hex")
        # ACCW = max(BIASW, SUMB) + 1 must exceed RQ_LOW (the high requant part needs >= 1 bit)
        L["biasw"] = max(bias_bits(model, i, layers), opts["rq_low"])
        kk = L["k"] * L["k"]
        sumb = math.ceil(math.log2(kk * L["cin"] * 8 * 255 + 1)) + 1     # = $clog2(...) + 1
        L["accw"] = max(L["biasw"], sumb) + 1
        assert opts["rq_low"] < L["accw"] <= opts["rq_low"] + 18, f"{L['name']}: ACCW {L['accw']}"
        # constant requant shift when every channel uses the same one (export --common-shift)
        shs = set(int(v) for v in np.asarray(model[f"s{i}"]).ravel())
        L["rq_shift"] = shs.pop() if (len(shs) == 1 and opts.get("const_shift", True)) else 0
        # output FIFO = credits: pixels in flight from px_start to the pop (docs/conv_engine.md §2.5:
        # FOLD + A + 9 clocks, + 1 clock to the pop) at one pixel per T; at least opts["odepth"], power of 2
        a_st = 2 + math.ceil(math.ceil(math.log2(L["simd"] * kk)) / 2) if L["simd"] * kk > 1 else 2
        need = math.ceil((L["fold"] + a_st + 10) / L["interval"])
        L["odepth"] = max(opts["odepth"], 1 << math.ceil(math.log2(need)))
    ps = [L["p"] for L in t] + [0, 0, 0, 0]
    fold_cfg = (ps[3] << 24) | (ps[2] << 16) | (ps[1] << 8) | ps[0]
    shifts, sh = [], 0
    for L in t:
        shifts.append(sh)
        sh += int(L["pool"])

    def stream(name, bits):
        return (f"    wire {name}_valid, {name}_ready, {name}_sof, {name}_eol;\n"
                f"    wire [{bits - 1}:0] {name}_data;\n")

    decl, body, lvls = [stream("px", 8)], [], []
    dims = []
    for i, L in enumerate(t, start=1):
        sft = shifts[i - 1]
        dims.append(f"    wire [10:0] w{i} = {{{sft}'b0, cfg_w[10:{sft}]}}, h{i} = {{{sft}'b0, cfg_h[10:{sft}]}};"
                    if sft else f"    wire [10:0] w{i} = cfg_w, h{i} = cfg_h;")
    src = "px"
    for i, L in enumerate(t, start=1):
        last = i == n
        cbits = L["cout"] * (16 if L["out_kind"] == "s16" else 8)
        cname = "hd" if last else f"c{i}"
        decl.append(stream(cname, cbits))
        mod = "conv1x1" if L["k"] == 1 else "conv3x3"
        if serial:
            body.append(f"""
    // {L['name']}: conv{L['k']}x{L['k']} {L['cin']}->{L['cout']}{' + fused ' + str(2 ** int(L['pool'])) + 'x' + str(2 ** int(L['pool'])) + ' max pool' if L['pool'] else ''}, tap-serial: {L['fold']} MAC steps per conv pixel
    //   (<= {L['clk_per_px_max']} clk/px, pixel interval T={L['interval']}); bias {L['biasw']} bit -> ACCW {L['accw']},
    //   requant split RQ_LOW={opts['rq_low']}, shift {'constant ' + str(L['rq_shift']) if L['rq_shift'] else 'per channel (q-ROM)'}
    sd_nano_conv #(
        .K({L['k']}), .CIN({L['cin']}), .COUT({L['cout']}), .POOL({int(L['pool'])}), .MAX_W({max_w >> shifts[i - 1]}),
        .OUT_KIND({0 if L['out_kind'] == 'u8' else 1}),
        .BIASW({L['biasw']}), .RQ_LOW({opts['rq_low']}), .RQ_SHIFT({L['rq_shift']}),
        .W_FILE("{roms[i][0]}"), .Q_FILE("{roms[i][1]}")
    ) u_l{i} (
        .clk(clk), .rst_n(rst_n), .cfg_w(w{i}), .cfg_h(h{i}),
        .s_valid({src}_valid), .s_ready({src}_ready), .s_data({src}_data), .s_sof({src}_sof), .s_eol({src}_eol),
        .m_valid({cname}_valid), .m_ready({cname}_ready), .m_data({cname}_data), .m_sof({cname}_sof), .m_eol({cname}_eol));
""")
        else:
            body.append(f"""
    // {L['name']}: {mod} {L['cin']}->{L['cout']}  SIMD={L['simd']} PE={L['pe']} fold={L['fold']} (T={L['interval']}),
    //   bias {L['biasw']} bit -> ACCW {L['accw']}, requant split RQ_LOW={opts['rq_low']},
    //   shift {'constant ' + str(L['rq_shift']) if L['rq_shift'] else 'per channel (q-ROM)'}, output FIFO {L['odepth']}
    sd_{mod} #(
        .CIN({L['cin']}), .COUT({L['cout']}), .SIMD({L['simd']}), .PE({L['pe']}), .MAX_W({max_w >> shifts[i - 1]}),
        .OUT_KIND({0 if L['out_kind'] == 'u8' else 1}), .ODEPTH({L['odepth']}),
        .BIASW({L['biasw']}), .RQ_LOW({opts['rq_low']}), .RQ_SHIFT({L['rq_shift']}), .OSTYLE(0),
        .W_FILE("{roms[i][0]}"), .Q_FILE("{roms[i][1]}")
    ) u_l{i} (
        .clk(clk), .rst_n(rst_n), .cfg_w(w{i}), .cfg_h(h{i}),
        .s_valid({src}_valid), .s_ready({src}_ready), .s_data({src}_data), .s_sof({src}_sof), .s_eol({src}_eol),
        .m_valid({cname}_valid), .m_ready({cname}_ready), .m_data({cname}_data), .m_sof({cname}_sof), .m_eol({cname}_eol));
""")
        if last:
            break
        if serial:          # pooling fused into sd_nano_conv, no inter-layer FIFO (docs/nano.md §3)
            fd[f"L{i}->L{i + 1}"]["depth"] = 0
            src = cname
            continue
        cur = cname
        for j in range(int(L["pool"])):
            pn = f"p{i}" + ("" if j == 0 else chr(ord("a") + j))
            sft = shifts[i - 1] + j
            if sft:
                dims.append(f"    wire [10:0] w{pn} = {{{sft}'b0, cfg_w[10:{sft}]}}, h{pn} = {{{sft}'b0, cfg_h[10:{sft}]}};")
            else:
                dims.append(f"    wire [10:0] w{pn} = cfg_w, h{pn} = cfg_h;")
            decl.append(stream(pn, cbits))
            body.append(f"""
    sd_maxpool2 #(.C({L['cout']}), .MAX_W({max_w >> sft})) u_{pn} (
        .clk(clk), .rst_n(rst_n), .cfg_w(w{pn}), .cfg_h(h{pn}),
        .s_valid({cur}_valid), .s_ready({cur}_ready), .s_data({cur}_data), .s_sof({cur}_sof), .s_eol({cur}_eol),
        .m_valid({pn}_valid), .m_ready({pn}_ready), .m_data({pn}_data), .m_sof({pn}_sof), .m_eol({pn}_eol));
""")
            cur = pn
        key = f"L{i}->L{i + 1}"
        d = fd[key]["depth"]
        nm = f"l{i}_l{i + 1}"
        decl.append(stream(f"q{i}", cbits))
        src = f"q{i}"
        if opts["fifos"] == "none":
            fd[key]["depth"] = 0
            body.append(f"""
    // {key}: no FIFO (nano, docs/nano.md §4): the {'pool' if L['pool'] else 'conv'} output register feeds L{i + 1} directly
    //   (analytic FIFO depth for zero input stall at W=16 would be {d}; nano relies on the L1 line-buffer slack)
    assign q{i}_valid = {cur}_valid;
    assign {cur}_ready = q{i}_ready;
    assign q{i}_data  = {cur}_data;
    assign q{i}_sof   = {cur}_sof;
    assign q{i}_eol   = {cur}_eol;
""")
            continue
        lvls.append(f"lvl_{nm}")
        body.append(f"""
    // FIFO {key}: depth {d} (analytic, docs/fifo_sizing.md)
    wire [$clog2({d}+1)-1:0] lvl_{nm};
    sd_fifo #(.WIDTH({cbits + 2}), .DEPTH({d})) u_f_{nm} (
        .clk(clk), .rst_n(rst_n),
        .s_valid({cur}_valid), .s_ready({cur}_ready), .s_data({{{cur}_data, {cur}_sof, {cur}_eol}}),
        .m_valid(q{i}_valid), .m_ready(q{i}_ready), .m_data({{q{i}_data, q{i}_sof, q{i}_eol}}),
        .level(lvl_{nm}));
""")
    wlast = n
    arch_s = " -> ".join(f"{L['name']} {'conv3x3' if L['k'] == 3 else 'conv1x1'} {L['cin']}->{L['cout']}"
                         + " -> pool" * int(L["pool"]) for L in t)
    top = f"""// GENERATED by python/streamdet/gen_rtl.py --nano -- do not edit.
// source model: {source}
// nano variant (iCE40 UP5K, docs/nano.md): F = {F}, MAX_W = {max_w}; FOLD_CFG = 0x{fold_cfg:08x}
// Dataflow: sd_in_stage -> {arch_s}
//           -> sd_peak -> sd_det_fmt -> m_axis;  sd_axil_csr.
// Ports, CSR map, packet format ({'v2, contract §4.4, sub-cell centre offset' if v2 else 'legacy v1, contract §4.4'}) and peak rule: docs/contract.md.
`default_nettype none
module streamdet_top (
    input  wire         clk,
    input  wire         rst_n,
    // video in
    input  wire [7:0]   s_axis_tdata,
    input  wire         s_axis_tvalid,
    output wire         s_axis_tready,
    input  wire         s_axis_tuser,
    input  wire         s_axis_tlast,
    // detections out
    output wire [63:0]  m_axis_tdata,
    output wire         m_axis_tvalid,
    input  wire         m_axis_tready,
    output wire         m_axis_tlast,
    // AXI4-Lite CSR
    input  wire [7:0]   s_axil_awaddr,
    input  wire         s_axil_awvalid,
    output wire         s_axil_awready,
    input  wire [31:0]  s_axil_wdata,
    input  wire [3:0]   s_axil_wstrb,
    input  wire         s_axil_wvalid,
    output wire         s_axil_wready,
    output wire [1:0]   s_axil_bresp,
    output wire         s_axil_bvalid,
    input  wire         s_axil_bready,
    input  wire [7:0]   s_axil_araddr,
    input  wire         s_axil_arvalid,
    output wire         s_axil_arready,
    output wire [31:0]  s_axil_rdata,
    output wire [1:0]   s_axil_rresp,
    output wire         s_axil_rvalid,
    input  wire         s_axil_rready,
    // verification monitor
    output wire         mon_head_valid,
    output wire [{hbits - 1}:0] mon_head_data
);
    // ------------------------------------------------------------------ CSR
    wire [10:0] cfg_w, cfg_h;
    wire [15:0] cfg_thresh;
    wire        err_evt, in_busy;
    wire [31:0] frame_cnt, err_cnt, drop_cnt, stall_cnt, det_cnt, footer_cnt;
    wire        busy = in_busy || (frame_cnt != footer_cnt);

    sd_axil_csr #(.F({F}), .FOLD_CFG(32'h{fold_cfg:08x}), .RESET_W(128), .RESET_H(128),
                  .MAX_W({max_w}), .MAX_H({MAX_H}){ver_s}) u_csr (
        .clk(clk), .rst_n(rst_n),
        .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
        .cfg_img_w(cfg_w), .cfg_img_h(cfg_h), .cfg_thresh(cfg_thresh),
        .err_evt(err_evt), .busy(busy), .frame_cnt(frame_cnt), .det_cnt(det_cnt), .err_cnt(err_cnt),
        .drop_cnt(drop_cnt), .stall_cnt(stall_cnt), .footer_cnt(footer_cnt));

    // per-layer input dimensions (cumulative stride)
{chr(10).join(dims)}

    // ------------------------------------------------------------------ streams
{''.join(decl)}
    // ------------------------------------------------------------------ input stage + frame info
    wire fi_valid, fi_ready, fi_dropped, fo_valid, fo_ready, fo_dropped;
    wire [3:0] fi_level;
    sd_in_stage u_in (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_valid(px_valid), .m_ready(px_ready), .m_data(px_data), .m_sof(px_sof), .m_eol(px_eol),
        .fi_valid(fi_valid), .fi_ready(fi_ready), .fi_dropped(fi_dropped),
        .frame_cnt(frame_cnt), .err_cnt(err_cnt), .drop_cnt(drop_cnt), .stall_cnt(stall_cnt),
        .err_evt(err_evt), .in_busy(in_busy));

    sd_fifo #(.WIDTH(1), .DEPTH({fi_depth})) u_fi (
        .clk(clk), .rst_n(rst_n), .s_valid(fi_valid), .s_ready(fi_ready), .s_data(fi_dropped),
        .m_valid(fo_valid), .m_ready(fo_ready), .m_data(fo_dropped), .level(fi_level));
{''.join(body)}
    // ------------------------------------------------------------------ peak + formatter
    wire        pk_valid, pk_ready, pk_eof;
    wire [5:0]  pk_y, pk_x;
    wire [3:0]  pk_cls;
    wire [15:0] pk_score;
    wire [9:0]  pk_w, pk_h;
    wire [2:0]  pk_dx, pk_dy;          // offset codes ({'v2' if v2 else 'constant 4 with a 12-channel head; unused by the v1 formatter'})
    wire        hd_fire = hd_valid && hd_ready;
    assign mon_head_valid = hd_fire;
    assign mon_head_data  = hd_data;

    {'sd_nano_peak' if serial else 'sd_peak'} #(.MAX_WG({max_w // 8}){f', .NCH({nh}), .WH_MAX({golden.WH_MAX[pkt]})' if v2 else ''}) u_peak (
        .clk(clk), .rst_n(rst_n), .cfg_wg(w{wlast}[7:0]), .cfg_hg(h{wlast}[7:0]), .cfg_thresh(cfg_thresh),
        .s_valid(hd_valid), .s_ready(hd_ready), .s_data(hd_data), .s_sof(hd_sof), .s_eol(hd_eol),
        .m_valid(pk_valid), .m_ready(pk_ready), .m_eof(pk_eof), .m_y(pk_y), .m_x(pk_x),
        .m_cls(pk_cls), .m_score(pk_score), .m_w(pk_w), .m_h(pk_h), .m_dx(pk_dx), .m_dy(pk_dy));

    wire [$clog2({det_depth}+1)-1:0] det_level;
    sd_det_fmt #({'.PKT(2), ' if v2 else ''}.OUT_DEPTH({det_depth})) u_fmt (
        .clk(clk), .rst_n(rst_n),
        .s_valid(pk_valid), .s_ready(pk_ready), .s_eof(pk_eof), .s_y(pk_y), .s_x(pk_x),
        .s_cls(pk_cls), .s_score(pk_score), .s_w(pk_w), .s_h(pk_h), .s_dx(pk_dx), .s_dy(pk_dy),
        .fi_valid(fo_valid), .fi_ready(fo_ready), .fi_dropped(fo_dropped),
        .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready),
        .m_axis_tlast(m_axis_tlast), .det_cnt(det_cnt), .footer_cnt(footer_cnt), .out_level(det_level));

    // unused bits (lint)
    wire unused_top = &{{1'b0, w{wlast}[10:8], h{wlast}[10:8], fi_level, det_level, hd_sof, hd_eol{''.join(', ' + v for v in lvls)}}};
endmodule
`default_nettype wire
"""
    (out_dir / "streamdet_top.sv").write_text(top)
    params = dict(
        variant="nano", F=F, max_w=max_w, source=source, fold_cfg=f"0x{fold_cfg:08x}", options=opts,
        pkt=pkt, head_channels=nh,
        arch=[list(L) for L in layers], layers=t,
        total_macs_per_clk=sum(L["macs_per_clk"] for L in t), fifos=fd,
        det_out_fifo=dict(depth=det_depth), frame_info_fifo=dict(depth=fi_depth),
        rom_files={f"L{i}": dict(weights=roms[i][0], qparams=roms[i][1]) for i in roms},
        rom_bits_total=sum(L["rom_bits"] + 64 * L["cout"] for L in t))
    (out_dir / "params.json").write_text(json.dumps(params, indent=2))
    return params


# ----------------------------------------------------------------------------- generator
def gen(model: dict, F: int, max_w: int, out_dir: Path, source: str, overlay=None, pkt: int = golden.PKT_V2):
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        rel = out_dir.resolve().relative_to(ROOT)
    except ValueError:
        rel = out_dir.resolve()
    # input channels of L1 from the model (1 = grey; 2 = PCB reference + test, docs/pcb.md): the
    # network must otherwise be the default one (golden.LAYERS / golden.PCB_LAYERS)
    cin0 = int(np.asarray(model["w1"]).shape[1])
    assert cin0 in (1, 2), f"unsupported L1 input channel count {cin0}"
    # head: 14 channels (centre offset, v2.2) or 12 (models exported before v2.2: the v2 packet then carries
    # the cell-centre offset code 4)
    nh = int(np.asarray(model["w5"]).shape[0])
    assert nh in (golden.HEAD_V1, golden.HEAD_V2), f"unsupported head channel count {nh}"
    assert pkt in (golden.PKT_V1, golden.PKT_V2), f"unknown packet version {pkt}"
    assert not (pkt == golden.PKT_V1 and nh == golden.HEAD_V2), "a 14-channel (offset) head needs --pkt 2"
    ref = golden.LAYERS if cin0 == 1 else golden.PCB_LAYERS
    ref = ref[:-1] + [ref[-1][:2] + (nh,) + ref[-1][3:]]
    assert [tuple(L[1:]) for L in golden.layers_of(model)] == [tuple(L[1:]) for L in ref], "unsupported network"
    assert not (overlay and cin0 != 1), "--overlay needs a grey-scale (1-channel) model"
    pxw = 8 * cin0
    hdw = 16 * nh
    t = layer_table(F, cin0, nh)
    fd = fifo_depths(F, max_w, cin0, nh)
    det_depth, det_per_row = det_fifo_depth(max_w)
    fi_depth = 8
    ovl = overlay_sizing(F, max_w, overlay) if overlay else None
    roms = {}
    for i, L in enumerate(t, start=1):
        wf, qf = out_dir / f"l{i}_w.hex", out_dir / f"l{i}_q.hex"
        romfmt.write_weight_rom(str(wf), model[f"w{i}"], L["simd"], L["pe"])
        romfmt.write_qparam_rom(str(qf), model[f"b{i}"], model[f"m{i}"], model[f"s{i}"])
        roms[i] = (f"{rel}/l{i}_w.hex", f"{rel}/l{i}_q.hex")
    fold_cfg = (t[3]["p"] << 24) | (t[2]["p"] << 16) | (t[1]["p"] << 8) | t[0]["p"]
    for L in t[:4]:
        assert L["p"] < 256

    def conv(i, mod, w, h, mw, sin, sout):
        L = t[i - 1]
        return f"""
    // L{i}: {L['name']} {mod} {L['cin']}->{L['cout']}  SIMD={L['simd']} PE={L['pe']} fold={L['fold']} (T={L['interval']})
    sd_{mod} #(
        .CIN({L['cin']}), .COUT({L['cout']}), .SIMD({L['simd']}), .PE({L['pe']}), .MAX_W({mw}),
        .OUT_KIND({0 if L['out_kind'] == 'u8' else 1}),
        .W_FILE("{roms[i][0]}"), .Q_FILE("{roms[i][1]}")
    ) u_l{i} (
        .clk(clk), .rst_n(rst_n), .cfg_w({w}), .cfg_h({h}),
        .s_valid({sin}_valid), .s_ready({sin}_ready), .s_data({sin}_data), .s_sof({sin}_sof), .s_eol({sin}_eol),
        .m_valid({sout}_valid), .m_ready({sout}_ready), .m_data({sout}_data), .m_sof({sout}_sof), .m_eol({sout}_eol));
"""

    def stream(name, bits):
        return (f"    wire {name}_valid, {name}_ready, {name}_sof, {name}_eol;\n"
                f"    wire [{bits - 1}:0] {name}_data;\n")

    def pool(i, c, w, h, mw, sin, sout):
        return f"""
    sd_maxpool2 #(.C({c}), .MAX_W({mw})) u_p{i} (
        .clk(clk), .rst_n(rst_n), .cfg_w({w}), .cfg_h({h}),
        .s_valid({sin}_valid), .s_ready({sin}_ready), .s_data({sin}_data), .s_sof({sin}_sof), .s_eol({sin}_eol),
        .m_valid({sout}_valid), .m_ready({sout}_ready), .m_data({sout}_data), .m_sof({sout}_sof), .m_eol({sout}_eol));
"""

    def fifo(key, bits, sin, sout):
        d = fd[key]["depth"]
        n = key.replace("->", "_").lower()
        return f"""
    // FIFO {key}: depth {d} (analytic, docs/fifo_sizing.md; expected max level
    //   {fd[key]['expected_max_level']['at_min_w']} at W=16, {fd[key]['expected_max_level']['at_max_w']} at W=MAX_W, nominal input pacing)
    wire [$clog2({d}+1)-1:0] lvl_{n};
    sd_fifo #(.WIDTH({bits + 2}), .DEPTH({d})) u_f_{n} (
        .clk(clk), .rst_n(rst_n),
        .s_valid({sin}_valid), .s_ready({sin}_ready), .s_data({{{sin}_data, {sin}_sof, {sin}_eol}}),
        .m_valid({sout}_valid), .m_ready({sout}_ready), .m_data({{{sout}_data, {sout}_sof, {sout}_eol}}),
        .level(lvl_{n}));
"""

    mw = [max_w, max_w // 2, max_w // 4, max_w // 8, max_w // 8]
    dims = ["w1", "w2", "w3", "w4", "w4"], ["h1", "h2", "h3", "h4", "h4"]
    body = []
    body.append(stream("px", pxw))
    body.append(stream("c1", 64) + stream("p1", 64) + stream("q1", 64))
    body.append(stream("c2", 128) + stream("p2", 128) + stream("q2", 128))
    body.append(stream("c3", 256) + stream("p3", 256) + stream("q3", 256))
    body.append(stream("c4", 256) + stream("q4", 256))
    body.append(stream("hd", hdw) + (stream("pxl", 8) if ovl else ""))
    body.append(conv(1, "conv3x3", "w1", "h1", mw[0], "pxl" if ovl else "px", "c1"))
    body.append(pool(1, 8, "w1", "h1", mw[0], "c1", "p1"))
    body.append(fifo("L1->L2", 64, "p1", "q1"))
    body.append(conv(2, "conv3x3", "w2", "h2", mw[1], "q1", "c2"))
    body.append(pool(2, 16, "w2", "h2", mw[1], "c2", "p2"))
    body.append(fifo("L2->L3", 128, "p2", "q2"))
    body.append(conv(3, "conv3x3", "w3", "h3", mw[2], "q2", "c3"))
    body.append(pool(3, 32, "w3", "h3", mw[2], "c3", "p3"))
    body.append(fifo("L3->L4", 256, "p3", "q3"))
    body.append(conv(4, "conv3x3", "w4", "h4", mw[3], "q3", "c4"))
    body.append(fifo("L4->L5", 256, "c4", "q4"))
    body.append(conv(5, "conv1x1", "w4", "h4", mw[4], "q4", "hd"))

    busy_decl = "    wire        busy = in_busy || (frame_cnt != footer_cnt);"
    ovl_hdr = vid_ports = ovl_block = unused_ovl = ""
    fmt_v, fmt_r, unused_hd = "pk_valid", "pk_ready", "hd_sof, hd_eol,"
    if ovl:
        dlw = math.ceil(math.log2(ovl["dl_depth"] + 1))
        ovl_hdr = (f"// --overlay: + sd_overlay (annotated video m_axis_vid, HMAX_HALF={ovl['hmax_half']}, delay line "
                   f"{ovl['dl_depth']} px,\n//           record ring {ovl['ring_depth']}); docs/overlay.md.\n")
        vid_ports = """    // annotated video out (UG934 RGB: [7:0]=G, [15:8]=B, [23:16]=R; TUSER=SOF, TLAST=EOL)
    output wire [23:0]  m_axis_vid_tdata,
    output wire         m_axis_vid_tvalid,
    input  wire         m_axis_vid_tready,
    output wire         m_axis_vid_tuser,
    output wire         m_axis_vid_tlast,
"""
        busy_decl = ("    // + the video overlay still holds pixels / records / rows of a frame (it may finish after\n"
                     "    //   the footer), so the frame size cannot change under it\n"
                     "    wire        ovl_busy;\n"
                     "    wire        busy = in_busy || (frame_cnt != footer_cnt) || ovl_busy;")
        fmt_v, fmt_r, unused_hd = "fmt_valid", "fmt_ready", ""
        unused_ovl = ",\n                         px_eol, lvl_ovl_dl, lvl_ovl_ring"
        ovl_block = f"""
    // ------------------------------------------------------------------ video overlay (--overlay)
    // pixel fork  sd_in_stage -> {{L1, overlay delay line}}: a pixel moves only when both accept.
    wire dl_ready;
    assign pxl_valid = px_valid && dl_ready;
    assign px_ready  = pxl_ready && dl_ready;
    assign pxl_data  = px_data;
    assign pxl_sof   = px_sof;
    assign pxl_eol   = px_eol;
    // record fork  sd_peak -> {{sd_det_fmt, overlay ring}}: a record moves only when both accept
    // (the ring never refuses while the drawing waits for progress: docs/overlay.md §6).
    wire fmt_valid, fmt_ready, rec_ready;
    assign fmt_valid = pk_valid && rec_ready;
    assign pk_ready  = fmt_ready && rec_ready;
    wire pk_fire = pk_valid && pk_ready;

    wire [7:0] prog_rows;
    sd_ovl_progress u_prog (
        .clk(clk), .rst_n(rst_n),
        .hd_fire(hd_fire), .hd_ready(hd_ready), .hd_sof(hd_sof), .hd_eol(hd_eol),
        .pk_valid(pk_valid), .pk_fire(pk_fire), .pk_eof(pk_eof), .prog_rows(prog_rows));

    // delay line {ovl['dl_depth']} px = max(deadlock-free {ovl['dl_depth_min']}, no-stall {ovl['dl_depth_no_stall']}),
    // record ring {ovl['ring_depth']} (live-record bound {ovl['ring_live_records_bound']}): docs/overlay.md §5/§6
    wire [{dlw - 1}:0] lvl_ovl_dl;
    wire [{ovl['ring_aw']}:0] lvl_ovl_ring;
    sd_overlay #(.MAX_W({max_w}), .DL_DEPTH({ovl['dl_depth']}), .RING_AW({ovl['ring_aw']}), .HMAX_HALF({ovl['hmax_half']})) u_ovl (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_px_valid(px_valid && pxl_ready), .s_px_ready(dl_ready), .s_px_data(px_data), .s_px_sof(px_sof),
        .s_rec_valid(pk_valid && fmt_ready), .s_rec_ready(rec_ready), .s_rec_eof(pk_eof),
        .s_rec_y(pk_y), .s_rec_x(pk_x), .s_rec_cls(pk_cls), .s_rec_w(pk_w), .s_rec_h(pk_h),
        .s_rec_dx(pk_dx), .s_rec_dy(pk_dy),
        .prog_rows(prog_rows),
        .m_vid_tdata(m_axis_vid_tdata), .m_vid_tvalid(m_axis_vid_tvalid), .m_vid_tready(m_axis_vid_tready),
        .m_vid_tuser(m_axis_vid_tuser), .m_vid_tlast(m_axis_vid_tlast),
        .busy(ovl_busy), .dl_level(lvl_ovl_dl), .ring_level(lvl_ovl_ring));
"""

    pkt_note = ("" if nh == golden.HEAD_V2 or pkt == golden.PKT_V1 else
                ": 12-channel model without offset head, dx = dy = 4 (cell centre)")
    pcb_hdr = pcb_port = in_par = ""
    if cin0 == 2:
        pcb_hdr = ("// PCB defect inspection (docs/pcb.md): 2-channel input, s_axis_tdata[7:0] = reference pixel,\n"
                   "//   s_axis_tdata[15:8] = test pixel of the same position; L1 is a 2->8 conv3x3.\n")
        pcb_port = " (PCB: [7:0] = reference, [15:8] = test pixel; TUSER = SOF, TLAST = EOL)"
        in_par = f"#(.PXW({pxw})) "
    top = f"""// GENERATED by python/streamdet/gen_rtl.py -- do not edit.
// source model: {source}
// F = {F}, MAX_W = {max_w}; FOLD_CFG = 0x{fold_cfg:08x}
// Dataflow: sd_in_stage -> L1 conv3x3 -> pool -> fifo -> L2 conv3x3 -> pool -> fifo
//           -> L3 conv3x3 -> pool -> fifo -> L4 conv3x3 -> fifo -> L5 conv1x1 -> sd_peak
//           -> sd_det_fmt -> m_axis;  sd_axil_csr.
// m_axis_det packet format v{pkt} (docs/contract.md §4.4){pkt_note}; head {nh} channels.
{ovl_hdr}{pcb_hdr}`default_nettype none
module streamdet_top (
    input  wire         clk,
    input  wire         rst_n,
    // video in{pcb_port}
    input  wire [{pxw - 1}:0]{' ' * (4 - len(str(pxw - 1)))}s_axis_tdata,
    input  wire         s_axis_tvalid,
    output wire         s_axis_tready,
    input  wire         s_axis_tuser,
    input  wire         s_axis_tlast,
    // detections out
    output wire [63:0]  m_axis_tdata,
    output wire         m_axis_tvalid,
    input  wire         m_axis_tready,
    output wire         m_axis_tlast,
{vid_ports}    // AXI4-Lite CSR
    input  wire [7:0]   s_axil_awaddr,
    input  wire         s_axil_awvalid,
    output wire         s_axil_awready,
    input  wire [31:0]  s_axil_wdata,
    input  wire [3:0]   s_axil_wstrb,
    input  wire         s_axil_wvalid,
    output wire         s_axil_wready,
    output wire [1:0]   s_axil_bresp,
    output wire         s_axil_bvalid,
    input  wire         s_axil_bready,
    input  wire [7:0]   s_axil_araddr,
    input  wire         s_axil_arvalid,
    output wire         s_axil_arready,
    output wire [31:0]  s_axil_rdata,
    output wire [1:0]   s_axil_rresp,
    output wire         s_axil_rvalid,
    input  wire         s_axil_rready,
    // verification monitor
    output wire         mon_head_valid,
    output wire [{hdw - 1}:0] mon_head_data
);
    // ------------------------------------------------------------------ CSR
    wire [10:0] cfg_w, cfg_h;
    wire [15:0] cfg_thresh;
    wire        err_evt, in_busy;
    wire [31:0] frame_cnt, err_cnt, drop_cnt, stall_cnt, det_cnt, footer_cnt;
    // busy: a frame is open or a beat waits in the input slice, or a started frame has not
    // sent its footer yet (covers the whole pipeline). IMG_W/IMG_H writes are refused while busy.
{busy_decl}

    sd_axil_csr #(.F({F}), .FOLD_CFG(32'h{fold_cfg:08x}), .RESET_W(128), .RESET_H(128),
                  .MAX_W({max_w}), .MAX_H({MAX_H}), .VERSION(32'h{pkt:04x}0000)) u_csr (
        .clk(clk), .rst_n(rst_n),
        .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
        .cfg_img_w(cfg_w), .cfg_img_h(cfg_h), .cfg_thresh(cfg_thresh),
        .err_evt(err_evt), .busy(busy), .frame_cnt(frame_cnt), .det_cnt(det_cnt), .err_cnt(err_cnt),
        .drop_cnt(drop_cnt), .stall_cnt(stall_cnt), .footer_cnt(footer_cnt));

    // per-layer input dimensions (cumulative stride)
    wire [10:0] w1 = cfg_w,       h1 = cfg_h;
    wire [10:0] w2 = {{1'b0, cfg_w[10:1]}}, h2 = {{1'b0, cfg_h[10:1]}};
    wire [10:0] w3 = {{2'b0, cfg_w[10:2]}}, h3 = {{2'b0, cfg_h[10:2]}};
    wire [10:0] w4 = {{3'b0, cfg_w[10:3]}}, h4 = {{3'b0, cfg_h[10:3]}};

    // ------------------------------------------------------------------ streams
{''.join(body[:6])}
    // ------------------------------------------------------------------ input stage + frame info
    wire fi_valid, fi_ready, fi_dropped, fo_valid, fo_ready, fo_dropped;
    wire [3:0] fi_level;
    sd_in_stage {in_par}u_in (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_valid(px_valid), .m_ready(px_ready), .m_data(px_data), .m_sof(px_sof), .m_eol(px_eol),
        .fi_valid(fi_valid), .fi_ready(fi_ready), .fi_dropped(fi_dropped),
        .frame_cnt(frame_cnt), .err_cnt(err_cnt), .drop_cnt(drop_cnt), .stall_cnt(stall_cnt),
        .err_evt(err_evt), .in_busy(in_busy));

    sd_fifo #(.WIDTH(1), .DEPTH({fi_depth})) u_fi (
        .clk(clk), .rst_n(rst_n), .s_valid(fi_valid), .s_ready(fi_ready), .s_data(fi_dropped),
        .m_valid(fo_valid), .m_ready(fo_ready), .m_data(fo_dropped), .level(fi_level));
{''.join(body[6:])}
    // ------------------------------------------------------------------ peak + formatter
    wire        pk_valid, pk_ready, pk_eof;
    wire [5:0]  pk_y, pk_x;
    wire [3:0]  pk_cls;
    wire [15:0] pk_score;
    wire [9:0]  pk_w, pk_h;
    wire [2:0]  pk_dx, pk_dy;
    wire        hd_fire = hd_valid && hd_ready;
    assign mon_head_valid = hd_fire;
    assign mon_head_data  = hd_data;

    sd_peak #(.MAX_WG({max_w // 8}), .NCH({nh}), .WH_MAX({golden.WH_MAX[pkt]})) u_peak (
        .clk(clk), .rst_n(rst_n), .cfg_wg(w4[7:0]), .cfg_hg(h4[7:0]), .cfg_thresh(cfg_thresh),
        .s_valid(hd_valid), .s_ready(hd_ready), .s_data(hd_data), .s_sof(hd_sof), .s_eol(hd_eol),
        .m_valid(pk_valid), .m_ready(pk_ready), .m_eof(pk_eof), .m_y(pk_y), .m_x(pk_x),
        .m_cls(pk_cls), .m_score(pk_score), .m_w(pk_w), .m_h(pk_h), .m_dx(pk_dx), .m_dy(pk_dy));

    wire [$clog2({det_depth}+1)-1:0] det_level;
    sd_det_fmt #(.PKT({pkt}), .OUT_DEPTH({det_depth})) u_fmt (
        .clk(clk), .rst_n(rst_n),
        .s_valid({fmt_v}), .s_ready({fmt_r}), .s_eof(pk_eof), .s_y(pk_y), .s_x(pk_x),
        .s_cls(pk_cls), .s_score(pk_score), .s_w(pk_w), .s_h(pk_h), .s_dx(pk_dx), .s_dy(pk_dy),
        .fi_valid(fo_valid), .fi_ready(fo_ready), .fi_dropped(fo_dropped),
        .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready),
        .m_axis_tlast(m_axis_tlast), .det_cnt(det_cnt), .footer_cnt(footer_cnt), .out_level(det_level));
{ovl_block}
    // unused bits (lint)
    wire unused_top = &{{1'b0, w4[10:8], h4[10:8], fi_level, det_level, {unused_hd}
                         lvl_l1_l2, lvl_l2_l3, lvl_l3_l4, lvl_l4_l5{unused_ovl}}};
endmodule
`default_nettype wire
"""
    (out_dir / "streamdet_top.sv").write_text(top)

    params = dict(
        F=F, max_w=max_w, source=source, fold_cfg=f"0x{fold_cfg:08x}",
        pkt=pkt, head_channels=nh, csr_version=f"0x{pkt:04x}0000",
        layers=t,
        **({"cin0": cin0, "s_axis_tdata_bits": pxw} if cin0 != 1 else {}),
        total_macs_per_clk=sum(L["macs_per_clk"] for L in t),
        fifos=fd,
        det_out_fifo=dict(depth=det_depth, max_dets_per_grid_row=det_per_row,
                          max_dets_per_frame=math.ceil((max_w // 8) / 2) * math.ceil((MAX_H // 8) / 2)),
        frame_info_fifo=dict(depth=fi_depth, frames_in_flight_free_flowing=2),
        rom_files={f"L{i}": dict(weights=roms[i][0], qparams=roms[i][1]) for i in roms},
        rom_bits_total=sum(L["rom_bits"] + 64 * L["cout"] for L in t),
    )
    if ovl:
        params["overlay"] = ovl
    (out_dir / "params.json").write_text(json.dumps(params, indent=2))
    return params


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--model", help="integer model .npz (golden format)")
    g.add_argument("--random-seed", type=int, help="use golden.random_model(seed)")
    ap.add_argument("--F", type=int, help="folding factor (required unless --nano, which defaults to 16)")
    ap.add_argument("--max-w", type=int, default=128)
    ap.add_argument("--out", help="output dir (default rtl/generated/F<F>, with --overlay F<F>_ovl)")
    ap.add_argument("--overlay", action="store_true",
                    help="add the annotated video output m_axis_vid (sd_overlay, docs/overlay.md)")
    ap.add_argument("--hmax-half", type=int, default=golden.HMAX_HALF,
                    help="overlay: clamp of the drawn box half-size in pixels (default %(default)s)")
    ap.add_argument("--pcb", action="store_true",
                    help="PCB defect inspection (docs/pcb.md): 2-channel model (reference, test), 16-bit "
                         "s_axis_tdata; default out rtl/generated/F<F>_pcb (the input width otherwise follows the model)")
    ap.add_argument("--pkt", type=int, choices=[1, 2], default=None,
                    help="m_axis_det packet format (docs/contract.md §4.4): 2 = v2.2 with sub-cell centre offset "
                         "(default), 1 = legacy v1 (--nano: default from the head width, v2 needs a 14-channel model)")
    ap.add_argument("--nano", action="store_true",
                    help="iCE40 UP5K nano variant (docs/nano.md): architecture from the model's `arch`, "
                         "options NANO_DEFAULTS; default out rtl/generated/nano")
    ap.add_argument("--odepth", type=int, default=NANO_DEFAULTS["odepth"], help="--nano: conv output FIFO depth")
    ap.add_argument("--det-depth", type=int, default=NANO_DEFAULTS["det_depth"], help="--nano: detection FIFO depth")
    ap.add_argument("--rq-low", type=int, default=NANO_DEFAULTS["rq_low"], help="--nano: requant product split")
    ap.add_argument("--engine", choices=["serial", "std"], default=NANO_DEFAULTS["engine"],
                    help="--nano: conv engines / peak unit (serial = sd_nano_conv + sd_nano_peak)")
    ap.add_argument("--fifos", choices=["none", "auto"], default=NANO_DEFAULTS["fifos"],
                    help="--nano: inter-layer FIFOs (auto = analytic depths as in the full design)")
    a = ap.parse_args(argv)
    if a.F is None and not a.nano:
        ap.error("--F is required")
    if a.nano and a.pkt == 2 and a.model and golden.layers_of(golden.load_model(a.model))[-1][2] < golden.HEAD_V2:
        ap.error("--nano --pkt 2 needs a 14-channel (offset-head) model")
    if a.nano:
        if a.model:
            model, src = golden.load_model(a.model), a.model
        else:
            model = golden.random_model(a.random_seed, layers=golden.NANO_LAYERS)
            src = f"golden.random_model({a.random_seed}, layers=NANO_LAYERS)"
        out = Path(a.out) if a.out else ROOT / "rtl" / "generated" / "nano"
        opts = dict(engine=a.engine, odepth=a.odepth, det_depth=a.det_depth, rq_low=a.rq_low, fifos=a.fifos)
        p = gen_nano(model, a.F or nano_min_F(golden.layers_of(model), a.engine), a.max_w, out, src, opts, a.pkt)
        print(f"generated {out}/streamdet_top.sv (nano) F={p['F']} MAX_W={a.max_w} FOLD_CFG={p['fold_cfg']} "
              f"MAC/clk={p['total_macs_per_clk']}")
        for L in p["layers"]:
            print(f"  {L['name']}: {L['cin']}->{L['cout']} k{L['k']} SIMD={L['simd']} PE={L['pe']} "
                  f"fold={L['fold']} T={L['interval']} util={L['util']:.2f} BIASW={L['biasw']} ACCW={L['accw']}")
        print("  FIFOs:", {k: v["depth"] for k, v in p["fifos"].items()}, "det_out:", a.det_depth)
        return
    if a.model:
        model, src = golden.load_model(a.model), a.model
    elif a.pcb:
        model = golden.random_model(a.random_seed, layers=golden.PCB_LAYERS)
        src = f"golden.random_model({a.random_seed}, layers=PCB_LAYERS)"
    else:
        model, src = golden.random_model(a.random_seed), f"golden.random_model({a.random_seed})"
    if a.pcb and int(np.asarray(model["w1"]).shape[1]) != 2:
        ap.error("--pcb needs a 2-input-channel model (golden.PCB_LAYERS)")
    assert a.max_w % 8 == 0 and 16 <= a.max_w <= 512   # Wg <= 64 fits the 6-bit cell_x
    # the conv engines need fold >= 2 (docs/conv_engine.md §5; sd_conv_core also stops elaboration)
    bad = [f"{L['name']} fold={L['fold']}" for L in layer_table(a.F, int(np.asarray(model["w1"]).shape[1]),
                                                                int(np.asarray(model["w5"]).shape[0]))
           if L["fold"] < 2]
    if a.F < 1 or bad:
        ap.error(f"F={a.F} unsupported: every conv layer needs fold >= 2 ({', '.join(bad) or 'F < 1'})")
    out = Path(a.out) if a.out else ROOT / "rtl" / "generated" / (
        f"F{a.F}_ovl" if a.overlay else f"F{a.F}_pcb" if a.pcb else f"F{a.F}")
    p = gen(model, a.F, a.max_w, out, src, overlay=a.hmax_half if a.overlay else None,
            pkt=golden.PKT_V2 if a.pkt is None else a.pkt)
    print(f"generated {out}/streamdet_top.sv  F={a.F} MAX_W={a.max_w} FOLD_CFG={p['fold_cfg']} "
          f"MAC/clk={p['total_macs_per_clk']} packet v{p['pkt']} head {p['head_channels']} ch")
    for L in p["layers"]:
        print(f"  {L['name']}: SIMD={L['simd']} PE={L['pe']} fold={L['fold']} T={L['interval']} "
              f"util={L['util']:.2f}")
    print("  FIFOs:", {k: v["depth"] for k, v in p["fifos"].items()},
          "det_out:", p["det_out_fifo"]["depth"], "frame_info:", p["frame_info_fifo"]["depth"])
    if "overlay" in p:
        o = p["overlay"]
        print(f"  overlay: HMAX_HALF={o['hmax_half']} delay line {o['dl_depth']} px (deadlock-free >= "
              f"{o['dl_depth_min']}, no-stall {o['dl_depth_no_stall']}), ring {o['ring_depth']} "
              f"(live bound {o['ring_live_records_bound']})")


if __name__ == "__main__":
    main()
