#!/usr/bin/env python3
"""v2.0 RTL regression (rimg_top, Verilator, SVA on): every frame is checked three ways.

  model   : m_axis_obj and m_axis_dbg beat-for-beat equal to golden/rimg_model.py (records in label order, footer
            incl. STALL_CYCLES, per-pixel {class, links, provisional label}, parent-table dump)
  golden  : independent golden/rimg_bfs.py (own fixed-point front end + BFS, no union-find, no shared code):
            class per pixel, link bits per pixel, partition (RTL provisional labels resolved with the RTL-dumped
            parent table) == BFS components, object records sorted by (min col, min ring) == BFS records,
            filtered count / points and obstacle count == BFS
  invariant: every object box (ring, col, x, y, z) contains all points of a component of the RTL partition with
            the same count (matched one-to-one); sum(object counts) + filtered + dropped == obstacle pixels ==
            pixels with class obstacle on the debug stream
Overflow frames (> MAX_LABELS-1 fragments): model exact, overflow flag, dropped pixels == obstacle pixels with
provisional label 0, the RTL partition of the labelled pixels REFINES the BFS partition, invariants; the next
frame (a normal scene) exact.

Runs (all with random TVALID gaps and random TREADY on both output streams):
  scenes_a   24 simulator scenes (seeds 0..23), gap 0.3, obj bp 0.3, dbg bp 0.5, frames back to back
  scenes_b   24 simulator scenes (seeds 100..123), gap 0.05, obj bp 0.8, dbg bp 0.2
  stress     stress catalogue (tb/v2/stress_patterns.py) with N_MIN = 1, gap 0.2, bp 0.4
  overflow   3 overflow frames, each followed by a normal scene, gap 0.1, bp 0.3
  config     WRAP_EN=0, DBG_EN=0, N_MIN=40, TAN_ALPHA 10 deg, other link constants; register writes between frames
  framing    TUSER missing / extra, TLAST early / late: STATUS bits, data path per internal counters (== model)
  midcfg     register writes while the previous frame is in flight (after its input; and while its pixels are still
             streaming in), empty frames, an 8-column obstacle wall across the azimuth wrap on every ring; register
             read-back and FRAME_COUNT
  reset      synchronous reset with frames in flight (harness --rst): during the pixels, with pixels still in the
             front-end pipeline after the last input beat, after the last pixel before the dump (wrap pass), during
             the parent-table dump, during the object records and during the footer, under random back-pressure;
             every frame after a reset (fresh frame_id, register defaults, then the writes of the resumed frame)
             == model and BFS; the phase each reset hit is checked from the abandoned frame's partial output
Writes reports/v2/regress.json and reports/v2/regress.md; exit 1 on any failure.
Options: --only GROUP[,GROUP] (run only these groups, write build/v2_regress/only.json instead of the reports),
         --build DIR (Verilator build to use; default build/vl_rimg_sva).
"""
import argparse
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "v2"))
import rimg_io as IO  # noqa: E402
import stress_patterns as SP  # noqa: E402
from golden import lidar_sim as L  # noqa: E402
from golden import rimg_bfs as G  # noqa: E402
from golden import rimg_model as M  # noqa: E402

R, C = 32, 1024
BUILD = os.path.join(ROOT, "build", "vl_rimg_sva")
WORK = os.path.join(ROOT, "build", "v2_regress")
# kerb-rule corner frames (tb/v2/stress_patterns.kerb_boundary): A (Z_MAX_GND 200, KERB_DRHO 700, slope limit
# TAN 60 so that the slope test fails over two ring steps) reaches every corner on both the old- and the new-base
# path; B has KERB_DRHO_MIN = 0 (d_rho == 0 vs 1) and the default KERB_DRHO; also used by run_mutants_v2.py
KERB_BOUNDARY_CFGS = (("boundary_kerb_a", M.Cfg(n_min=1, z_max_gnd=200, kerb_drho=700, tan_alpha_q10=60)),
                      ("boundary_kerb_dmin0", M.Cfg(n_min=1, kerb_drho_min=0)))
# v2.1 register sets written while the previous frame's pixels stream in (midcfg group, run_mutants_v2.py):
# c5 = UP_RING 0 with theta-15 A_UP / B_UP and the kerb rule off; c6 = UP_RING 1 with theta-15 B_UP (A from the
# per-ring ROM; the A_UP register gets the theta-20 value, unused by c6 but visible to a c5 frame that does not
# use its latched copy) and a wide kerb
MIDCFG_V21 = (M.Cfg(up_ring=0, kerb_drho=0, **dict(zip(("a_up", "b_up"), M.link_consts(15.0, 360.0 / 1024)))),
              M.Cfg(up_ring=1, kerb_h=200, kerb_drho=1000, kerb_drho_min=0,
                    a_up=M.link_consts(20.0, 360.0 / 1024)[0], b_up=M.link_consts(15.0, 360.0 / 1024)[1]))


def scene_words(seed, **kw):
    sc, fr = L.scan(seed, **kw)
    return L.to_stream(fr["range_q"], fr["intensity"])


def check_frame(name, words, cfg, core, got_obj, got_dbg, overflow_expected=None):
    """Returns dict of per-frame results."""
    fe, res = M.run_frame(words, cfg, core)
    out = dict(name=name, errors=[], overflow=res["overflow"], objects=len(res["objs"]), n_alloc=res["n_alloc"],
               unions=res["unions"], wrap_unions=res["wrap_unions"], dropped=res["dropped"], pixels=R * C)
    errs = out["errors"]
    errs += IO.compare_frame(fe, res, got_obj, got_dbg, cfg.dbg_en)
    if overflow_expected is not None and bool(res["overflow"]) != overflow_expected:
        errs.append(f"overflow flag {res['overflow']} != expected {overflow_expected}")
    try:
        recs, footer = IO.decode_obj_frame(got_obj)
    except Exception as e:  # noqa: BLE001
        errs.append(f"object stream undecodable: {e}")
        return out
    g = G.golden(np.asarray(words).tolist(), R, C, cfg.regs())
    gcls = np.array(g["cls"])
    # invariant: points conservation from the RTL footer
    if sum(r[0] for r in recs) + footer[3] + footer[4] != footer[2]:
        errs.append("invariant: object points + filtered + dropped != obstacle pixels (footer)")
    if footer[2] != int((gcls == 2).sum()):
        errs.append("footer obstacle count != golden obstacle pixels")
    out["class_mismatch_px"] = None
    if not cfg.dbg_en:
        # without the debug stream: records vs golden only (no overflow in these frames)
        if not res["overflow"]:
            if sorted(recs, key=lambda t: (t[3], t[1]) + t) != g["objs"]:
                errs.append("records != golden BFS records")
        out["checked"] = "records"
        return out
    try:
        d = IO.decode_dbg(got_dbg, R, C)
    except Exception as e:  # noqa: BLE001
        errs.append(f"debug stream undecodable: {e}")
        return out
    out["class_mismatch_px"] = int((d["cls"] != gcls).sum())
    if out["class_mismatch_px"]:
        errs.append(f"class stream: {out['class_mismatch_px']} pixels != golden")
    gl = np.zeros((C, R), np.int64); gu = np.zeros((C, R), np.int64); gw = np.zeros((C, R), np.int64)
    for (c1, r1), (c2, r2) in g["links"]:
        if c1 == c2:
            gl[c2, max(r1, r2)] = 1
        elif c1 == 0 and c2 == C - 1:
            gw[C - 1, r1] = 1
        else:
            gu[c2, r2] = 1
    out["link_mismatch_px"] = int((d["ll"] != gl).sum() + (d["lu"] != gu).sum() + (d["lw"] != gw).sum())
    if out["link_mismatch_px"]:
        errs.append(f"link bits: {out['link_mismatch_px']} != golden")
    if int((d["cls"] == 2).sum()) != footer[2]:
        errs.append("invariant: obstacle pixels on the debug stream != footer obstacle count")
    lab = IO.resolve(d["labels"], d["dump"])
    comp = np.array(g["comp"])
    obst = d["cls"] == 2
    dropped_px = obst & (d["labels"] == 0)
    if int(dropped_px.sum()) != footer[4]:
        errs.append("dropped pixels on the debug stream != footer dropped count")
    if not res["overflow"]:
        if not G.same_partition(lab.ravel().tolist(), comp.ravel().tolist()):
            errs.append("partition (RTL labels resolved by the RTL parent table) != golden BFS")
        if sorted(recs, key=lambda t: (t[3], t[1]) + t) != g["objs"]:
            errs.append("records (sorted by min col, min ring) != golden BFS records")
        if footer[1] >> 16 != g["n_filt"] or footer[3] != g["filt_pts"]:
            errs.append("filtered objects / points != golden")
    else:
        # refinement: every RTL component inside one BFS component
        m = {}
        bad = 0
        for l, gc in zip(lab[obst & ~dropped_px].tolist(), comp[obst & ~dropped_px].tolist()):
            if m.setdefault(l, gc) != gc:
                bad += 1
        if bad:
            errs.append(f"overflow: RTL partition does not refine BFS ({bad} pixels)")
        if footer[5] & 1 != 1:
            errs.append("overflow: flag not set in footer")
    # invariant: every box contains all points of exactly one RTL component with that count
    xyz = g["xyz"]
    comps = {}
    for (c, r), l in np.ndenumerate(lab):
        if l:
            comps.setdefault(int(l), []).append((c, r))
    used = set()
    by_count = {}
    for l, pix in comps.items():
        by_count.setdefault(len(pix), []).append(l)
    box_fail = 0
    for rec in recs:
        cnt, rmin, rmax, cmin, cmax, xmn, xmx, ymn, ymx, zmn, zmx = rec[:11]
        hit = None
        for l in by_count.get(cnt, []):
            if l in used:
                continue
            if all(rmin <= r <= rmax and cmin <= c <= cmax and xmn <= xyz[c][r][0] <= xmx and ymn <= xyz[c][r][1] <= ymx
                   and zmn <= xyz[c][r][2] <= zmx for c, r in comps[l]):
                hit = l
                break
        if hit is None:
            box_fail += 1
        else:
            used.add(hit)
    out["boxes_checked"] = len(recs)
    if box_fail:
        errs.append(f"invariant: {box_fail} object boxes do not contain all points of a matching component")
    return out


def harness_run(tag, frames, seed, gap, bp, dbp, cov_tag=None, rst_args=()):
    os.makedirs(WORK, exist_ok=True)
    inp = os.path.join(WORK, f"{tag}.in")
    outp = os.path.join(WORK, f"{tag}.out")
    IO.write_input(inp, frames, R, C)
    extra = ["--cov-file", os.path.join(WORK, f"{cov_tag or tag}.cov")] + list(rst_args)
    t = time.time()
    rc, log = IO.run(BUILD, inp, outp, seed=seed, gap=gap, bp=bp, dbp=dbp, extra=extra)
    wall = time.time() - t
    if rc != 0:
        return dict(rc=rc, log=log[-2000:], wall=wall), None, None, None
    if rst_args:
        segs, regs = IO.read_output_segments(outp)
        return dict(rc=rc, wall=round(wall, 1), segments=len(segs)), segs, None, regs
    obj, dbg, regs = IO.read_output(outp)
    of, orest = IO.split_obj(obj)
    df, drest = IO.split_dbg(dbg)
    return dict(rc=rc, wall=round(wall, 1), obj_frames=len(of), obj_leftover=len(orest), dbg_frames=len(df),
                dbg_leftover=len(drest)), of, df, regs


def run_group(tag, items, seed, gap, bp, dbp, results):
    """items: list of dict(name, words, cfg, writes, mode, flags, overflow)."""
    frames = []
    for it in items:
        frames.append(dict(beats=IO.beats_of(it["words"], R, C, it.get("flags")), writes=it.get("writes", []),
                           mode=it.get("mode", 1)))
    info, of, df, regs = harness_run(tag, frames, seed, gap, bp, dbp)
    grp = dict(tag=tag, frames=len(items), gap=gap, bp=bp, dbg_bp=dbp, harness=info, results=[], fails=[])
    if of is None:
        grp["fails"].append(f"harness rc {info['rc']}: {info['log']}")
        results.append(grp)
        return grp, None
    if len(of) != len(items) or info["obj_leftover"]:
        grp["fails"].append(f"object stream: {len(of)} footers for {len(items)} frames, leftover {info['obj_leftover']}")
    ndbg = sum(1 for it in items if it["cfg"].dbg_en)
    if len(df) != ndbg or info["dbg_leftover"]:
        grp["fails"].append(f"debug stream: {len(df)} dumps for {ndbg} debug frames, leftover {info['dbg_leftover']}")
    core = M.Core(items[0]["cfg"])
    di = 0
    for i, it in enumerate(items):
        core.cfg = it["cfg"]
        gd = []
        if it["cfg"].dbg_en:
            gd = df[di] if di < len(df) else []
            di += 1
        r = check_frame(it["name"], it["words"], it["cfg"], core, of[i] if i < len(of) else [], gd,
                        it.get("overflow"))
        grp["results"].append(r)
        if r["errors"]:
            grp["fails"].append(f"{it['name']}: {r['errors'][:3]}")
    results.append(grp)
    return grp, regs


def frame_lengths(it):
    """(object-stream beats, debug-stream beats) of one frame, from the model (frame_id does not change them)."""
    fe, res = M.run_frame(it["words"], it["cfg"], M.Core(it["cfg"]))
    return len(M.obj_stream(res)), len(M.dbg_beats(fe, res, it["cfg"].dbg_en)), res["n_alloc"]


def classify_phase(it, pobj, pdbg, dbg_done):
    """Where a reset hit the abandoned frame, from its partial output (pobj obj beats, pdbg dbg beats)."""
    nobj, ndbg, _ = frame_lengths(it)
    if it["cfg"].dbg_en:
        if pdbg < R * C:
            return "pixels"
        if pdbg == R * C:
            return "pre_dump"            # after the last pixel beat, before the first dump beat: drain + wrap pass
        if not dbg_done:
            return "dump"
    if pobj == 0:
        return "pre_records"
    return "records" if pobj < nobj - 8 else "footer"


def run_reset_group(tag, items, rsts, seed, gap, bp, dbp, results):
    """items as run_group; rsts: list of dict(kind, frame, arg, resume, phase): the reset abandons `frame` (no
    footer); the stimulus resumes at `resume` (which carries the register writes). Segments between resets are
    checked with a fresh model core each (frame_id restarts at 0 after a reset)."""
    frames = [dict(beats=IO.beats_of(it["words"], R, C, it.get("flags")), writes=it.get("writes", []),
                   mode=it.get("mode", 1)) for it in items]
    args = []
    for r in rsts:
        args += ["--rst", f"{r['kind']}:{r['frame']}:{r['arg']}:{r['resume']}"]
    info, segs, _, regs = harness_run(tag, frames, seed, gap, bp, dbp, rst_args=args)
    grp = dict(tag=tag, frames=len(items), gap=gap, bp=bp, dbg_bp=dbp, harness=info, results=[], fails=[],
               resets=[])
    if segs is None:
        grp["fails"].append(f"harness rc {info['rc']}: {info['log']}")
        results.append(grp)
        return grp
    if len(segs) != len(rsts) + 1:
        grp["fails"].append(f"{len(segs) - 1} resets applied, {len(rsts)} requested")
    for k, sg in enumerate(segs[:len(rsts) + 1]):
        start = 0 if k == 0 else rsts[k - 1]["resume"]
        if sg["start"] != start:
            grp["fails"].append(f"segment {k} resumes at frame {sg['start']}, expected {start}")
        end = rsts[k]["frame"] if k < len(rsts) else len(items)
        of, orest = IO.split_obj(sg["obj"])
        df, drest = IO.split_dbg(sg["dbg"])
        ndbg = sum(1 for it in items[start:end] if it["cfg"].dbg_en)
        if len(of) != end - start:
            grp["fails"].append(f"segment {k}: {len(of)} footers for frames {start}..{end - 1}")
        if k < len(rsts):
            ab = items[end]
            dbg_done = len(df) == ndbg + 1 and ab["cfg"].dbg_en
            pdbg = len(df[-1]) if dbg_done else len(drest)
            phase = classify_phase(ab, len(orest), pdbg, dbg_done)
            rr = dict(rsts[k], abandoned=ab["name"], partial_obj=len(orest), partial_dbg=pdbg, phase_hit=phase,
                      cycle=segs[k + 1]["cycle"])
            grp["resets"].append(rr)
            if phase != rsts[k]["phase"]:
                grp["fails"].append(f"reset {k} ({rsts[k]['kind']}) hit phase {phase}, intended {rsts[k]['phase']}")
            if len(df) not in (ndbg, ndbg + (1 if ab["cfg"].dbg_en else 0)):
                grp["fails"].append(f"segment {k}: {len(df)} debug dumps for {ndbg} debug frames")
            df = df[:ndbg]
        else:
            if orest or drest or len(df) != ndbg:
                grp["fails"].append(f"last segment: leftover obj {len(orest)} dbg {len(drest)}, dumps {len(df)}/{ndbg}")
        core = M.Core(items[start]["cfg"])
        di = 0
        for i in range(start, end):
            it = items[i]
            core.cfg = it["cfg"]
            gd = []
            if it["cfg"].dbg_en:
                gd = df[di] if di < len(df) else []
                di += 1
            j = i - start
            r = check_frame(it["name"], it["words"], it["cfg"], core, of[j] if j < len(of) else [], gd,
                            it.get("overflow"))
            r["after_reset"] = k > 0
            grp["results"].append(r)
            if r["errors"]:
                grp["fails"].append(f"{it['name']}: {r['errors'][:3]}")
    last = len(items) - (rsts[-1]["resume"] if rsts else 0)
    if regs.get(0x2C) != last:
        grp["fails"].append(f"FRAME_COUNT {regs.get(0x2C)} != {last} frames since the last reset")
    if regs.get(0x3C) != 0:
        grp["fails"].append(f"STATUS {regs.get(0x3C):#x} != 0 after the last reset")
    results.append(grp)
    return grp


def reset_items():
    """Frames and reset triggers of the `reset` group (also used by mutation/run_mutants_v2.py)."""
    base, st, doff = M.Cfg(), M.Cfg(n_min=1), M.Cfg(dbg_en=0)
    wall = np.zeros((C, R), np.uint32)
    wall[list(range(C - 4, C)) + list(range(0, 4)), :] = 5000        # 10 m wall across the azimuth wrap, every ring

    def sc(i, seed, cfg, writes=True, mode=1):
        return dict(name=f"rst{i}_scene{seed}", words=scene_words(seed), cfg=cfg,
                    writes=IO.cfg_writes(cfg) if writes else [], mode=mode)
    items = [sc(0, 700, base), sc(1, 701, base, writes=False), sc(2, 702, base), sc(3, 703, base, writes=False),
             sc(4, 704, base, mode=2),
             dict(name="rst5_wall", words=wall, cfg=st, writes=IO.cfg_writes(st), mode=1), sc(6, 705, base),
             dict(name="rst7_wall", words=wall, cfg=st, writes=IO.cfg_writes(st), mode=1),
             dict(name="rst8_wall", words=wall, cfg=st, writes=IO.cfg_writes(st), mode=1),
             sc(9, 707, base), sc(10, 708, base), sc(11, 709, doff), sc(12, 710, doff, writes=False),   # 12: register reset values
             # 14 / 15: no writes after the last reset, so the final register read-back checks every reset value
             # (incl. CTRL.UP_RING = 1 and the KERB_* resets, v2.1)
             sc(13, 711, base), sc(14, 712, doff, writes=False), sc(15, 713, doff, writes=False)]
    n9 = frame_lengths(items[9])[2]
    o13 = frame_lengths(items[13])[0]
    o11 = frame_lengths(items[11])[0]
    assert n9 >= 40 and o11 >= 8 * 6
    rsts = [dict(kind="in", frame=1, arg=6000, resume=2, phase="pixels"),
            dict(kind="in", frame=3, arg=R * C - 68, resume=4, phase="pixels"),     # frame 4's writes in flight
            dict(kind="eof", frame=5, arg=2, resume=6, phase="pixels"),             # pixels in the pipeline
            dict(kind="eof", frame=7, arg=150, resume=8, phase="pre_dump"),         # wrap pass of the wall
            dict(kind="dbg", frame=9, arg=R * C + 30, resume=10, phase="dump"),
            dict(kind="obj", frame=11, arg=8 * 3 + 4, resume=12, phase="records"),
            dict(kind="obj", frame=13, arg=o13 - 3, resume=14, phase="footer")]
    return items, rsts


def reset_group(results):
    items, rsts = reset_items()
    return run_reset_group("reset", items, rsts, seed=71, gap=0.1, bp=0.6, dbp=0.6, results=results)


def midcfg_group(results):
    """Register writes while the previous frame is in flight (mode 0: after its input; mode 2: while its pixels
    stream in), empty frames, a wall across the wrap on every ring, partial WSTRB writes, STATUS W1C. The frame
    configurations and the final register file come from the independent register model IO.RegModel."""
    base = M.Cfg()
    c2 = M.Cfg(n_min=40, wrap_en=0, tan_alpha_q10=181, h_sensor=900)
    c3 = M.Cfg(n_min=1)
    c4 = M.Cfg(dbg_en=0, wrap_en=0, up_ring=0, **dict(zip(("a_up", "b_up"), M.link_consts(15.0, 360.0 / 1024))))
    empty = np.zeros((C, R), np.uint32)
    wall = np.zeros((C, R), np.uint32)
    wall[list(range(C - 4, C)) + list(range(0, 4)), :] = 5000
    sof = np.zeros((C, R), np.uint32)
    sof[:, R - 1] |= 1 << 25
    sof[0, 0] |= 1 << 24
    sof[333, 7] |= 1 << 24
    S = IO.strb
    items = [dict(name="mid_base", words=scene_words(600), writes=IO.cfg_writes(base), mode=1),
             dict(name="mid_cfg2_written_after_prev_input", words=scene_words(601), writes=IO.cfg_writes(c2), mode=0),
             dict(name="mid_base_written_during_prev_pixels", words=scene_words(602), writes=IO.cfg_writes(base), mode=2),
             dict(name="mid_empty", words=empty, writes=IO.cfg_writes(c3), mode=0),
             dict(name="mid_wall_wrap_all_rings", words=wall, mode=0),
             dict(name="mid_empty_again", words=empty, mode=0),
             dict(name="mid_cfg2_written_during_empty_frame", words=scene_words(603), writes=IO.cfg_writes(c2), mode=2),
             dict(name="mid_wall_base_written_during_prev_pixels", words=wall, writes=IO.cfg_writes(base), mode=2),
             # c4 flips DBG_EN, WRAP_EN and the up / wrap link constants; written while a wrap-car frame streams in
             dict(name="mid_wrapcar_base", words=scene_words(607, wrap_car=True), writes=IO.cfg_writes(base), mode=2),
             dict(name="mid_wrapcar_c4_written_during_prev_pixels", words=scene_words(608, wrap_car=True),
                  writes=IO.cfg_writes(c4), mode=2),
             dict(name="mid_wrapcar_base_written_during_c4_pixels", words=scene_words(609, wrap_car=True),
                  writes=IO.cfg_writes(base), mode=2),
             # v2.1: UP_RING / KERB_* written while the previous frame's pixels stream in (latched at frame start)
             dict(name="mid_wrapcar_c5_written_during_prev_pixels", words=scene_words(610, wrap_car=True),
                  writes=IO.cfg_writes(MIDCFG_V21[0]), mode=2),
             dict(name="mid_wrapcar_c6_written_during_c5_pixels", words=scene_words(611, wrap_car=True),
                  writes=IO.cfg_writes(MIDCFG_V21[1]), mode=2),
             dict(name="mid_wrapcar_base_written_during_c6_pixels", words=scene_words(612, wrap_car=True),
                  writes=IO.cfg_writes(base), mode=2),
             dict(name="mid_extra_sof", words=scene_words(604), flags=sof, mode=0),
             dict(name="mid_overflow_after_writes_in_flight", words=SP.overflow_catalogue(C, R)["fragments_1024_one_over"],
                  writes=IO.cfg_writes(c3), mode=2, overflow=True),
             # partial strobes: N_MIN byte 0 only (-> 3), H byte 0 only (-> 0x0378 = 888), A_UP byte 1 only;
             # STATUS with byte 0 not strobed (no clear), then STATUS = 2 (clear the SOF bit only)
             dict(name="mid_partial_wstrb_w1c", words=scene_words(605), mode=1,
                  writes=[(S(IO.REG["N_MIN"], 0x1), 0xFFFFFF03), (S(IO.REG["H"], 0x1), 0x12345678),
                          (S(IO.REG["A_UP"], 0x2), 0x00000C00), (S(IO.REG["STATUS"], 0x2), 0x7),
                          (IO.REG["STATUS"], 0x2), (S(IO.REG["CTRL"], 0x0), 0x0)]),
             dict(name="mid_after_partial_wstrb", words=scene_words(606), mode=1)]
    rm = IO.RegModel()
    core = M.Core(base)
    for it in items:
        for a, d in it.get("writes", []):
            rm.write(a, d)
        it["cfg"] = rm.cfg()
        core.cfg = it["cfg"]
        _, res = M.run_frame(it["words"], it["cfg"], core)
        rm.footer(res["footer"], framing_err_bits=2 if it.get("flags") is not None else 0)
    pw = next(it for it in items if it["name"] == "mid_partial_wstrb_w1c")
    assert pw["cfg"].n_min == 3 and pw["cfg"].h_sensor == 0x378 and rm.status == 1
    grp, regs = run_group("midcfg", items, seed=77, gap=0.05, bp=0.5, dbp=0.5, results=results)
    if regs is not None:
        want = {a: rm.read(a) for a in list(range(0, 0x4C, 4)) + [0x83, 0xFF]}
        bad = {f"{a:#x}": (regs.get(a), v) for a, v in want.items() if regs.get(a) != v}
        grp["readback_mismatch"] = bad
        if bad:
            grp["fails"].append(f"register read-back vs register model (got, want): {bad}")
        wu = next(r for r in grp["results"] if r["name"] == "mid_wall_wrap_all_rings")["wrap_unions"]
        if wu == 0:
            grp["fails"].append("wall frame: no wrap union")
    return grp


def main():
    global BUILD, WORK
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--build", default=BUILD)
    a = ap.parse_args()
    BUILD = os.path.abspath(a.build)
    only = set(a.only.split(",")) if a.only else None
    if only:
        WORK = os.path.join(ROOT, "build", "v2_regress_only")      # never mixed into the coverage merge
        results = []
        t0 = time.time()
        if "reset" in only:
            reset_group(results)
        if "midcfg" in only:
            midcfg_group(results)
        out = dict(build=BUILD, wall_s=round(time.time() - t0, 1), fails=[f for g in results for f in g["fails"]],
                   groups=[{k: v for k, v in g.items() if k != "results"} | dict(results=[
                       {k: r.get(k) for k in ("name", "errors", "objects", "wrap_unions", "overflow", "after_reset")}
                       for r in g["results"]]) for g in results])
        os.makedirs(WORK, exist_ok=True)
        json.dump(out, open(os.path.join(WORK, "only.json"), "w"), indent=1)
        print(json.dumps(out, indent=1)[:6000])
        return 0 if not out["fails"] else 1
    t0 = time.time()
    results = []
    base = M.Cfg()
    w0 = IO.cfg_writes(base)
    # ---------------------------------------------------------------- scenes
    for tag, seeds, gap, bp, dbp in (("scenes_a", range(0, 24), 0.3, 0.3, 0.5),
                                    ("scenes_b", range(100, 124), 0.05, 0.8, 0.2)):
        items = [dict(name=f"scene{s}", words=scene_words(s), cfg=base, writes=w0 if i == 0 else [], mode=1)
                 for i, s in enumerate(seeds)]
        run_group(tag, items, seed=7 + len(results), gap=gap, bp=bp, dbp=dbp, results=results)
    # ---------------------------------------------------------------- stress (N_MIN = 1)
    st_cfg = M.Cfg(n_min=1)
    items = [dict(name=k, words=v, cfg=st_cfg, writes=IO.cfg_writes(st_cfg) if i == 0 else [], mode=1, overflow=False)
             for i, (k, v) in enumerate(SP.catalogue(C, R).items())]
    for part in ("ground", "links"):
        items.append(dict(name=f"boundary_{part}", words=SP.boundary(st_cfg, part=part), cfg=st_cfg, mode=1,
                          overflow=False))
    items += [dict(name=f"random_blobs{s}", words=SP.random_blobs(s, C, R, n_cols=200), cfg=st_cfg, mode=1,
                   overflow=False) for s in range(6)]
    # v2.1 kerb rule corners (d_rho / dz / Z_MAX_GND equalities, old / new ground base, consecutive kerb steps)
    for kname, kc in KERB_BOUNDARY_CFGS:
        items.append(dict(name=kname, words=SP.kerb_boundary(kc), cfg=kc, writes=IO.cfg_writes(kc), mode=1,
                          overflow=False))
    run_group("stress", items, seed=31, gap=0.2, bp=0.4, dbp=0.4, results=results)
    # ---------------------------------------------------------------- overflow, each followed by a normal scene
    items = []
    for i, (k, v) in enumerate(SP.overflow_catalogue(C, R).items()):
        items.append(dict(name=k, words=v, cfg=st_cfg, writes=IO.cfg_writes(st_cfg) if i == 0 else [], mode=1,
                          overflow=True))
        items.append(dict(name=f"after_{k}", words=scene_words(200 + i), cfg=st_cfg, mode=1, overflow=False))
    for s in range(2):
        items.append(dict(name=f"random_full_frame{s}", words=SP.random_blobs(50 + s, C, R, density=0.45, noise=0.15),
                          cfg=st_cfg, mode=1, overflow=True))
    run_group("overflow", items, seed=41, gap=0.1, bp=0.3, dbp=0.3, results=results)
    # ---------------------------------------------------------------- config variants
    cv = [("wrap_off", M.Cfg(wrap_en=0), dict(wrap_car=True)),
          ("dbg_off", M.Cfg(dbg_en=0), {}),
          ("n_min_40", M.Cfg(n_min=40), {}),
          ("tan_10deg", M.Cfg(tan_alpha_q10=181), {}),
          ("up_ring_off", M.Cfg(up_ring=0), dict(wrap_car=True)),   # v2.0 behaviour: one A_UP for every ring
          ("kerb_off", M.Cfg(kerb_drho=0), {}),                     # v2.0 ground chain (no kerb step)
          ("kerb_wide", M.Cfg(kerb_h=200, kerb_drho=1000, kerb_drho_min=0), {}),
          ("theta_15deg", M.Cfg(up_ring=0, **dict(zip(("a_left", "b_left", "a_up", "b_up"),
                                           M.link_consts(15.0, 40.0 / 31) + M.link_consts(15.0, 360.0 / 1024)))), {}),
          ("dbg_off_wrap_off", M.Cfg(dbg_en=0, wrap_en=0), dict(wrap_car=True)),
          ("default_again", base, dict(wrap_car=True)),
          ("ground_tie_h0", M.Cfg(h_sensor=0), dict(tie=True)),   # d_rho == 0 / d_z == 0 ground-chain ties
          # extreme register values (every bit of every RW field driven; all-ones last so the end-of-run read-back
          # returns it): link always (A max, B 0), widest ground window; then all ones (h = z_max = -1, A == B: no links)
          ("regs_extreme", M.Cfg(h_sensor=0x7FFF, z_tol=0xFFFF, z_max_gnd=0x7FFF, tan_alpha_q10=0xFFF, a_left=0xFFFF,
                                 b_left=0, a_up=0xFFFF, b_up=0, n_min=1, up_ring=0, kerb_h=0xFFFF, kerb_drho=0xFFFF,
                                 kerb_drho_min=0), {}),
          ("regs_all_ones", M.Cfg(h_sensor=-1, z_tol=0xFFFF, z_max_gnd=-1, tan_alpha_q10=0xFFF, a_left=0xFFFF,
                                  b_left=0xFFFF, a_up=0xFFFF, b_up=0xFFFF, n_min=0xFFFFF, kerb_h=0xFFFF,
                                  kerb_drho=0xFFFF, kerb_drho_min=0xFFFF), {})]
    def cv_words(i, kw):
        kw = dict(kw)
        tie = kw.pop("tie", False)
        w = scene_words(300 + i, **kw)
        return SP.ground_tie(w, R) if tie else w
    items = [dict(name=n, words=cv_words(i, kw), cfg=c, writes=IO.cfg_writes(c), mode=1)
             for i, (n, c, kw) in enumerate(cv)]
    grp_cfg, regs_cfg = run_group("config", items, seed=51, gap=0.2, bp=0.3, dbp=0.3, results=results)
    if regs_cfg is not None:
        last = cv[-1][1]
        want = {IO.REG["CTRL"]: (last.up_ring << 2) | (last.dbg_en << 1) | last.wrap_en, IO.REG["H"]: last.h_sensor & 0xFFFF,
                IO.REG["Z_TOL"]: last.z_tol, IO.REG["Z_MAX"]: last.z_max_gnd & 0xFFFF, IO.REG["TAN"]: last.tan_alpha_q10,
                IO.REG["A_LEFT"]: last.a_left, IO.REG["B_LEFT"]: last.b_left, IO.REG["A_UP"]: last.a_up,
                IO.REG["B_UP"]: last.b_up, IO.REG["N_MIN"]: last.n_min, IO.REG["KERB_H"]: last.kerb_h,
                IO.REG["KERB_DRHO"]: last.kerb_drho, IO.REG["KERB_DRHO_MIN"]: last.kerb_drho_min, 0x83: 0, 0xFF: 0}
        bad = {f"{a:#x}": (regs_cfg.get(a), v) for a, v in want.items() if regs_cfg.get(a) != v}
        grp_cfg["readback_mismatch"] = bad
        if bad:
            grp_cfg["fails"].append(f"register read-back (got, want): {bad}")
    # ---------------------------------------------------------------- framing errors (flags only, data per counters)
    fl_items = []
    for i, kind in enumerate(("no_sof", "extra_sof", "early_eol", "late_eol")):
        f = np.zeros((C, R), np.uint32)
        f[:, R - 1] |= 1 << 25
        f[0, 0] |= 1 << 24
        if kind == "no_sof":
            f[0, 0] &= ~np.uint32(1 << 24)
        elif kind == "extra_sof":
            f[100, 5] |= 1 << 24
        elif kind == "early_eol":
            f[50, 10] |= 1 << 25
        else:
            f[60, R - 1] &= ~np.uint32(1 << 25)
        fl_items.append(dict(name=f"framing_{kind}", words=scene_words(400 + i), cfg=base, flags=f,
                             writes=w0 if i == 0 else [], mode=1))
    grp, regs_fr = run_group("framing", fl_items, seed=61, gap=0.2, bp=0.2, dbp=0.2, results=results)
    # ---------------------------------------------------------------- mid-frame register writes; reset in flight
    midcfg_group(results)
    reset_grp = reset_group(results)
    if regs_fr is not None:
        st = regs_fr.get(0x3C, 0)
        grp["status_reg"] = st
        grp["frame_count_reg"] = regs_fr.get(0x2C)
        if (st >> 1) & 3 != 3:
            grp["fails"].append(f"STATUS sof/eol error bits not both set: {st:#x}")
        if regs_fr.get(0x2C) != len(fl_items):
            grp["fails"].append(f"FRAME_COUNT {regs_fr.get(0x2C)} != {len(fl_items)}")
        if regs_fr.get(0x00) != M.VERSION:
            grp["fails"].append("VERSION register")
    # ---------------------------------------------------------------- summary
    allr = [r for g in results for r in g["results"]]
    scene_r = [r for g in results if g["tag"].startswith("scenes") for r in g["results"]]
    summ = dict(
        frames=len(allr), groups={g["tag"]: dict(frames=g["frames"], fails=len(g["fails"]), harness=g["harness"])
                                  for g in results},
        scenes=len(scene_r),
        class_mismatch_px_scenes=sum(r.get("class_mismatch_px") or 0 for r in scene_r),
        class_checked_scenes=sum(1 for r in scene_r if r.get("class_mismatch_px") is not None),
        link_mismatch_px=sum(r.get("link_mismatch_px") or 0 for r in allr),
        frames_with_errors=sum(1 for r in allr if r["errors"]),
        overflow_frames=sum(1 for r in allr if r["overflow"]),
        objects=sum(r["objects"] for r in allr), boxes_checked=sum(r.get("boxes_checked", 0) for r in allr),
        max_n_alloc_scenes=max(r["n_alloc"] for r in scene_r), wrap_unions=sum(r["wrap_unions"] for r in allr),
        stress={r["name"]: dict(objects=r["objects"], n_alloc=r["n_alloc"], unions=r["unions"], wrap_unions=r["wrap_unions"],
                                dropped=r["dropped"], overflow=r["overflow"], ok=not r["errors"])
                for g in results if g["tag"] in ("stress", "overflow") for r in g["results"]},
        fails=[f for g in results for f in g["fails"]], wall_s=round(time.time() - t0, 1))
    summ["resets"] = [{k: r[k] for k in ("kind", "frame", "arg", "resume", "phase", "phase_hit", "abandoned",
                                         "partial_obj", "partial_dbg")} for r in reset_grp.get("resets", [])]
    summ["frames_after_reset"] = sum(1 for r in reset_grp["results"] if r.get("after_reset"))
    summ["frames_after_reset_ok"] = sum(1 for r in reset_grp["results"] if r.get("after_reset") and not r["errors"])
    summ["midcfg_frames"] = sum(1 for g in results if g["tag"] == "midcfg" for r in g["results"])
    summ["boundary_hits"] = {p: SP.boundary_hits(SP.boundary(st_cfg, part=p), st_cfg) for p in ("ground", "links")}
    summ["pass"] = not summ["fails"] and summ["frames_with_errors"] == 0 and summ["scenes"] >= 20
    os.makedirs(os.path.join(ROOT, "reports", "v2"), exist_ok=True)
    json.dump(dict(summary=summ, groups=results), open(os.path.join(ROOT, "reports", "v2", "regress.json"), "w"), indent=1)
    with open(os.path.join(ROOT, "reports", "v2", "regress.md"), "w") as fh:
        fh.write("# v2.0 RTL regression (rimg_top, Verilator, SVA on; generated by scripts/v2_regress.py)\n\n")
        fh.write(f"Frames {summ['frames']} ({summ['scenes']} simulator scenes), frames with any error "
                 f"{summ['frames_with_errors']}, overflow frames {summ['overflow_frames']}, objects {summ['objects']}, "
                 f"boxes checked {summ['boxes_checked']}, class mismatches (scenes) {summ['class_mismatch_px_scenes']} px, "
                 f"link-bit mismatches {summ['link_mismatch_px']}, max labels allocated in a scene {summ['max_n_alloc_scenes']}, "
                 f"wall {summ['wall_s']} s.\n\n| group | frames | gap | obj bp | dbg bp | failures |\n|---|---|---|---|---|---|\n")
        for g in results:
            fh.write(f"| {g['tag']} | {g['frames']} | {g['gap']} | {g['bp']} | {g['dbg_bp']} | {len(g['fails'])} |\n")
        fh.write("\n## Stress and overflow frames\n\n| frame | objects | labels | unions | wrap unions | dropped | overflow | ok |\n|---|---|---|---|---|---|---|---|\n")
        for k, v in summ["stress"].items():
            fh.write(f"| {k} | {v['objects']} | {v['n_alloc']} | {v['unions']} | {v['wrap_unions']} | {v['dropped']} | {v['overflow']} | {v['ok']} |\n")
        fh.write("\n## Synchronous reset with frames in flight (group `reset`)\n\n"
                 f"{summ['frames_after_reset_ok']}/{summ['frames_after_reset']} frames after a reset exact (model + BFS)."
                 "\n\n| trigger | abandoned frame | intended phase | phase hit | partial obj beats | partial dbg beats |\n"
                 "|---|---|---|---|---|---|\n")
        for r in summ["resets"]:
            fh.write(f"| {r['kind']}:{r['frame']}:{r['arg']} | {r['abandoned']} | {r['phase']} | {r['phase_hit']} | "
                     f"{r['partial_obj']} | {r['partial_dbg']} |\n")
        fh.write(f"\nBoundary frame (exact-equality corners hit): {summ['boundary_hits']}\n")
        fh.write(f"\nFailures: {summ['fails'] or 'none'}\n\nPASS: {summ['pass']}\n")
    print(json.dumps({k: v for k, v in summ.items() if k != "stress"}, indent=1))
    return 0 if summ["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
