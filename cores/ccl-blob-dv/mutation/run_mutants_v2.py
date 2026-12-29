#!/usr/bin/env python3
"""Mutation campaign for the v2.0 RTL (rtl/v2/cca_link_core.sv, rimg_fe.sv, rimg_top.sv, rimg_regs.sv), mutants in
mutation/mutants_v2.py.

Per mutant (build/mutation_v2/m<id>/), Verilator builds of the patched file and four kill columns:
  core_exh    core mutants only: core-level builds (no SVA) 3x2 ML8, 2x3 ML8, 3x2 ML4 (overflow); every
              contract-valid link frame back to back with random gaps / back-pressure (scripts/v2_core_exhaustive.py
              enumeration) vs golden/rimg_model.py (exact streams) and vs the BFS component count
  top_model   rimg_top (no SVA), two runs with random gaps / back-pressure:
              (1) 30-frame suite: 6 simulator scenes, stress incl. a 4-hop find, overflow, boundary-equality frames,
              ground-chain ties, WRAP_EN=0, DBG_EN=0, N_MIN=40, framing errors, then register writes while the
              previous frame is in flight (after its input / during its pixels), a wall across the wrap, partial
              WSTRB writes and STATUS W1C; object + debug streams exact vs the model, every register read back ==
              the independent register model (tb/v2/rimg_io.RegModel)
              (2) the regression's `reset` suite (scripts/v2_regress.reset_items: 16 frames, 7 synchronous resets
              with frames in flight); every frame between / after the resets exact, registers after the last reset
  top_golden  same run, outputs vs the independent golden/rimg_bfs.py only (class, link bits, partition via the
              RTL-dumped parent table, sorted records, filtered / obstacle counts)
  sva         rimg_top + tb/sva/rimg_core_sva.sv + tb/sva/rimg_sva.sv on the same suite, and the 3x2 ML4 core build
              with tb/sva/rimg_core_sva.sv on the exhaustive set: killed only if an a_* assertion fires (or the run
              hangs); scoreboard differences in these runs are ignored
Mutant 0 = unmodified RTL: must pass every column (reference_ok); it is rerun on every invocation. A wall timeout
or harness watchdog counts as "killed-timeout". Results: build/mutation_v2/m<id>/result.json -> reports/v2/kill_matrix.csv,
reports/v2/mutation.json, reports/v2/mutation.md (equivalence arguments from mutation/equivalent_v2.md merged into
the CSV). A stored result.json is reused only if its key (sha256 of the mutated source text, every other RTL file of
the builds, the harnesses, SVA files, tb/v2/Makefile, this script, the stimulus files and the expected-results
key) equals the current one; --force reruns everything.
Usage: run_mutants_v2.py [--jobs 1] [--ids 0,3,5-9] [--force]
"""
import argparse
import csv
import glob
import hashlib
import json
import os
import pickle
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mutation"))
sys.path.insert(0, os.path.join(ROOT, "tb", "v2"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from mutants_v2 import MUTANTS  # noqa: E402
import rimg_io as IO  # noqa: E402
import stress_patterns as SP  # noqa: E402
import v2_core_exhaustive as CE  # noqa: E402
import v2_regress as V  # noqa: E402
from golden import lidar_sim as L  # noqa: E402
from golden import rimg_bfs as G  # noqa: E402
from golden import rimg_model as M  # noqa: E402

BUILD = os.path.join(ROOT, "build", "mutation_v2")
SRC = {"core": os.path.join(ROOT, "rtl", "v2", "cca_link_core.sv"), "fe": os.path.join(ROOT, "rtl", "v2", "rimg_fe.sv"),
       "top": os.path.join(ROOT, "rtl", "v2", "rimg_top.sv"), "regs": os.path.join(ROOT, "rtl", "v2", "rimg_regs.sv")}
MAKEVAR = {"core": "CORE_SRC", "fe": "FE_SRC", "top": "TOP_SRC", "regs": "REGS_SRC"}
FILES = ("core", "fe", "top", "regs")


def sha(parts):
    h = hashlib.sha256()
    for x in parts:
        h.update(x if isinstance(x, bytes) else str(x).encode())
        h.update(b"\0")
    return h.hexdigest()


def file_sha(paths):
    return sha([p.encode() + b"\0" + open(p, "rb").read() for p in paths])
R, C = 32, 1024
CORE_GEOMS = [(3, 2, 8), (2, 3, 8), (3, 2, 4)]
COLUMNS = ["core_exh", "top_model", "top_golden", "sva"]
T_RUN = 300


def sh(cmd, log, timeout=1800):
    with open(log, "w") as f:
        try:
            return subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            return -999


# ------------------------------------------------------------------------------------------ suites (cached)
def top_suite():
    base = M.Cfg()
    st = M.Cfg(n_min=1)
    items = []
    for i, s in enumerate(range(6)):
        sc, fr = L.scan(s)
        items.append(dict(name=f"scene{s}", words=L.to_stream(fr["range_q"], fr["intensity"]), cfg=base,
                          writes=IO.cfg_writes(base) if i == 0 else []))
    cat = SP.catalogue(C, R)
    for i, k in enumerate(("wrap_join", "comb_maxmerge", "fragments_1023_exact_capacity", "spiral", "nested_u",
                           "full_frame", "no_up_links", "deep_find4")):
        items.append(dict(name=k, words=cat[k], cfg=st, writes=IO.cfg_writes(st) if i == 0 else []))
    items.append(dict(name="fragments_1024", words=SP.overflow_catalogue(C, R)["fragments_1024_one_over"], cfg=st))
    for p in ("ground", "links"):
        items.append(dict(name=f"boundary_{p}", words=SP.boundary(st, part=p), cfg=st))
    for n, c, kw in (("wrap_off", M.Cfg(wrap_en=0), dict(wrap_car=True)), ("dbg_off", M.Cfg(dbg_en=0), {}),
                     ("n_min_40", M.Cfg(n_min=40), {}), ("ground_tie_h0", M.Cfg(h_sensor=0), dict(tie=True)),
                     ("wrap_on", base, dict(wrap_car=True))):
        kw = dict(kw)
        tie = kw.pop("tie", False)
        sc, fr = L.scan(310 + len(items), **kw)
        w = L.to_stream(fr["range_q"], fr["intensity"])
        items.append(dict(name=n, words=SP.ground_tie(w, R) if tie else w, cfg=c, writes=IO.cfg_writes(c)))
    for kind in ("extra_sof", "early_eol"):
        f = np.zeros((C, R), np.uint32)
        f[:, R - 1] |= 1 << 25
        f[0, 0] |= 1 << 24
        if kind == "extra_sof":
            f[100, 5] |= 1 << 24
        else:
            f[50, 10] |= 1 << 25
        sc, fr = L.scan(420 + len(items))
        items.append(dict(name=kind, words=L.to_stream(fr["range_q"], fr["intensity"]), cfg=base, flags=f,
                          err_bits=2 if kind == "extra_sof" else 4))
    # register writes in flight (mode 0: after the previous frame's input, mode 2: during its pixels), a wall
    # across the wrap, partial WSTRB, STATUS W1C (byte 1 only: no clear; then clear SOF only), N_MIN >= 2^16
    c2 = M.Cfg(n_min=40, wrap_en=0, tan_alpha_q10=181, h_sensor=900)
    wall = np.zeros((C, R), np.uint32)
    wall[list(range(C - 4, C)) + list(range(0, 4)), :] = 5000
    S = IO.strb
    # c4 flips DBG_EN, WRAP_EN and the up / wrap link constants (theta 15 deg) against base; written while a
    # wrap-car frame's pixels stream in, so a frame that does not use its latched copy changes its output
    # (v2.1: UP_RING = 0 in c4, as in the regression, so that the c4 frame uses the latched A_UP register)
    c4 = M.Cfg(dbg_en=0, wrap_en=0, up_ring=0, **dict(zip(("a_up", "b_up"), M.link_consts(15.0, 360.0 / 1024))))
    # v2.1: c5 = UP_RING 0 with theta-15 A_UP / B_UP and the kerb rule off; c6 = UP_RING 1 (per-ring A from the
    # ROM, register A_UP unused) with theta-15 B_UP and a wide kerb (KERB_H 200, KERB_DRHO 1000, KERB_DRHO_MIN 0);
    # each written while the previous wrap-car frame streams in, then base again
    c5, c6 = V.MIDCFG_V21
    items += [dict(name=kn, words=SP.kerb_boundary(kc), writes=IO.cfg_writes(kc), mode=1)
              for kn, kc in V.KERB_BOUNDARY_CFGS]
    items += [dict(name="wrapcar_base_v21", words=V.scene_words(806, wrap_car=True), writes=IO.cfg_writes(base), mode=1),
              dict(name="wrapcar_c5_written_during_prev_pixels", words=V.scene_words(807, wrap_car=True),
                   writes=IO.cfg_writes(c5), mode=2),
              dict(name="wrapcar_c6_written_during_c5_pixels", words=V.scene_words(808, wrap_car=True),
                   writes=IO.cfg_writes(c6), mode=2),
              dict(name="wrapcar_base_written_during_c6_pixels", words=V.scene_words(809, wrap_car=True),
                   writes=IO.cfg_writes(base), mode=2)]
    items += [dict(name="cfg2_written_after_prev_input", words=V.scene_words(801), writes=IO.cfg_writes(c2), mode=0),
              dict(name="wrapcar_base_written_during_prev_pixels", words=V.scene_words(802, wrap_car=True),
                   writes=IO.cfg_writes(base), mode=2),
              dict(name="wrapcar_c4_written_during_prev_pixels", words=V.scene_words(804, wrap_car=True),
                   writes=IO.cfg_writes(c4), mode=2),
              dict(name="wrapcar_base_written_during_c4_pixels", words=V.scene_words(805, wrap_car=True),
                   writes=IO.cfg_writes(base), mode=2),
              dict(name="wall_st_written_during_prev_pixels", words=wall, writes=IO.cfg_writes(st), mode=2),
              dict(name="partial_wstrb_w1c", words=V.scene_words(803), mode=1,
                   writes=[(S(IO.REG["STATUS"], 0x2), 0x7), (IO.REG["STATUS"], 0x2), (S(IO.REG["H"], 0x1), 0x12345678),
                           (S(IO.REG["N_MIN"], 0x5), 0x000F0003)])]
    rm = IO.RegModel()
    for it in items:
        for a, d in it.get("writes", []):
            rm.write(a, d)
        c = rm.cfg()
        if "cfg" in it:
            assert c.regs() == it["cfg"].regs(), it["name"]
        it["cfg"] = c
    return items


def frame_exp(it, core):
    core.cfg = it["cfg"]
    fe, res = M.run_frame(it["words"], it["cfg"], core)
    g = G.golden(np.asarray(it["words"]).tolist(), R, C, it["cfg"].regs())
    gl = np.zeros((C, R), np.int64); gu = np.zeros((C, R), np.int64); gw = np.zeros((C, R), np.int64)
    for (c1, r1), (c2, r2) in g["links"]:
        if c1 == c2:
            gl[c2, max(r1, r2)] = 1
        elif c1 == 0 and c2 == C - 1:
            gw[C - 1, r1] = 1
        else:
            gu[c2, r2] = 1
    return dict(name=it["name"], dbg_en=it["cfg"].dbg_en, obj=M.obj_stream(res), dbg=M.dbg_beats(fe, res, it["cfg"].dbg_en),
                overflow=res["overflow"], footer=list(res["footer"]), gcls=np.array(g["cls"]), gl=gl, gu=gu, gw=gw,
                gcomp=np.array(g["comp"]), gobjs=g["objs"], gfilt=(g["n_filt"], g["filt_pts"]), gobst=g["n_obst"])


REG_ADDRS = list(range(0, 0x4C, 4)) + [0x83, 0xFF]   # through KERB_DRHO_MIN (0x48, v2.1)


def expected_key():
    return file_sha([os.path.join(ROOT, f) for f in (
        "golden/rimg_model.py", "golden/rimg_bfs.py", "golden/lidar_sim.py", "tb/v2/stress_patterns.py", "tb/v2/rimg_io.py",
        "scripts/v2_regress.py", "scripts/v2_core_exhaustive.py", "mutation/run_mutants_v2.py")])


def expected():
    """Expected outputs of every suite, cached in build/mutation_v2/expected.pkl under a content hash of the golden
    models, stimulus generators and this script."""
    p = os.path.join(BUILD, "expected.pkl")
    key = expected_key()
    if os.path.exists(p):
        try:
            old = pickle.load(open(p, "rb"))
            if old.get("key") == key:
                return old
        except Exception:  # noqa: BLE001
            pass
    os.makedirs(BUILD, exist_ok=True)
    # (1) main suite
    items = top_suite()
    frames, exp = [], []
    core = M.Core(items[0]["cfg"])
    rm = IO.RegModel()
    for it in items:
        frames.append(dict(beats=IO.beats_of(it["words"], R, C, it.get("flags")), writes=it.get("writes", []),
                           mode=it.get("mode", 1)))
        for a, d in it.get("writes", []):
            rm.write(a, d)
        e = frame_exp(it, core)
        rm.footer(e["footer"], framing_err_bits=it.get("err_bits", 0))
        exp.append(e)
    regs_top = {a: rm.read(a) for a in REG_ADDRS}
    IO.write_input(os.path.join(BUILD, "top.in"), frames, R, C)
    # (2) reset suite
    ritems, rsts = V.reset_items()
    IO.write_input(os.path.join(BUILD, "top_rst.in"), [dict(beats=IO.beats_of(it["words"], R, C, it.get("flags")),
                                                            writes=it.get("writes", []), mode=it.get("mode", 1))
                                                       for it in ritems], R, C)
    rst_args = []
    for r in rsts:
        rst_args += ["--rst", f"{r['kind']}:{r['frame']}:{r['arg']}:{r['resume']}"]
    segs = []
    for k in range(len(rsts) + 1):
        start = 0 if k == 0 else rsts[k - 1]["resume"]
        end = rsts[k]["frame"] if k < len(rsts) else len(ritems)
        core = M.Core(ritems[start]["cfg"])
        segs.append(dict(start=start, end=end, frames=[frame_exp(ritems[i], core) for i in range(start, end)],
                         abandoned_dbg=bool(k < len(rsts) and ritems[end]["cfg"].dbg_en)))
    rm = IO.RegModel()
    for it in ritems[segs[-1]["start"]:]:
        for a, d in it.get("writes", []):
            rm.write(a, d)
    for e in segs[-1]["frames"]:
        rm.footer(e["footer"])
    regs_rst = {a: rm.read(a) for a in REG_ADDRS}
    # (3) core-level exhaustive sets
    core_sets = {}
    for (r, c, ml) in CORE_GEOMS:
        frs = list(CE.enum_frames(r, c))
        CE.write_in(os.path.join(BUILD, f"core_{r}x{c}_{ml}.in"), r, c, frs)
        cfg = M.Cfg(rings=r, cols=c, max_labels=ml, n_min=1)
        cm = M.Core(cfg)
        eo, ed, nc = [], [], []
        for fr in frs:
            fe = CE.fe_of(r, c, fr)
            rr = cm.frame(fe)
            eo.append(M.obj_stream(rr)); ed.append(M.dbg_beats(fe, rr))
            o, ll, lu, lw = fr
            links = set()
            for j in range(r * c):
                x, y = j % r, j // r
                if ll[j]:
                    links.add(((y, x - 1), (y, x)))
                if lu[j]:
                    links.add(((y - 1, x), (y, x)))
                if lw[j]:
                    links.add(((0, x), (y, x)))
            _, groups = G.components([[2 * o[y * r + x] for x in range(r)] for y in range(c)], links, r, c)
            nc.append(len(groups) if ml - 1 >= r * c else None)
        core_sets[(r, c, ml)] = dict(obj=eo, dbg=ed, ncomp=nc)
    out = dict(key=key, top=exp, n_top=len(items), regs_top=regs_top, rst_segs=segs, rst_args=rst_args,
               regs_rst=regs_rst, core=core_sets)
    pickle.dump(out, open(p, "wb"))
    return out


def base_key(exp):
    """Everything a mutant's result depends on except the mutated text itself."""
    rtl = sorted(glob.glob(os.path.join(ROOT, "rtl", "v2", "*.sv")) + glob.glob(os.path.join(ROOT, "rtl", "v2", "rom_32x1024", "*.sv"))
                 + [os.path.join(ROOT, "rtl", "sdp_ram.sv"), os.path.join(ROOT, "rtl", "axis_skid.sv")])
    tb = [os.path.join(ROOT, f) for f in ("tb/v2/harness_rimg.cpp", "tb/v2/core_tb.cpp", "tb/v2/Makefile",
                                           "tb/sva/rimg_core_sva.sv", "tb/sva/rimg_sva.sv", "mutation/run_mutants_v2.py")]
    stim = sorted(glob.glob(os.path.join(BUILD, "*.in")))
    ver = subprocess.run(["verilator", "--version"], stdout=subprocess.PIPE).stdout
    return sha([file_sha(rtl), file_sha(tb), file_sha(stim), exp["key"], ver, json.dumps(exp["rst_args"])])


# ------------------------------------------------------------------------------------------ builds and runs
def build(d, which, path):
    rc = {}
    if which == "core":
        for (r, c, ml) in CORE_GEOMS:
            for sva in (False, True):
                if sva and (r, c, ml) != (3, 2, 4):
                    continue
                tag = f"core_{r}x{c}_{ml}" + ("_sva" if sva else "")
                bd = os.path.join(d, tag)
                os.makedirs(bd, exist_ok=True)
                cmd = ["verilator", "--cc", "--exe", "--build", "-O2", "--x-assign", "fast", "--x-initial", "fast",
                       "-Wno-fatal", "-Wno-lint", "--top-module", "cca_link_core", "-j", "1", "-Mdir", bd, f"-GRINGS={r}",
                       f"-GCOLS={c}", f"-GMAX_LABELS={ml}", os.path.join(ROOT, "rtl/sdp_ram.sv"), path]
                if sva:
                    cmd += ["--assert", os.path.join(ROOT, "tb/sva/rimg_core_sva.sv")]
                cmd += [os.path.join(ROOT, "tb/v2/core_tb.cpp"), "-o", "core_tb", "-CFLAGS", "-std=c++17 -O2"]
                rc[tag] = sh(cmd, os.path.join(d, f"build_{tag}.log"))
    for tag, a in (("top", "0"), ("top_sva", "1")):
        args = ["make", "-s", "-C", "tb/v2", "build", f"MDIR={os.path.join(d, tag)}", f"ASSERT={a}",
                "EXTRA_VFLAGS=-Wno-lint", f"{MAKEVAR[which]}={path}"]
        rc[tag] = sh(args, os.path.join(d, f"build_{tag}.log"))
    return rc


def run(cmd, log):
    t0 = time.time()
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=T_RUN, cwd=ROOT)
        out, rc = p.stdout.decode(errors="replace"), p.returncode
    except subprocess.TimeoutExpired:
        out, rc = "WALL TIMEOUT", -999
    open(log, "w").write(out)
    asserts = sorted(set(re.findall(r"\b(a_(?:lk|fe|top)_\w+)", out)))
    st = ("timeout" if rc == -999 else "assert" if asserts else "watchdog" if "watchdog" in out
          else "ok" if rc == 0 else f"crash({rc})")
    return dict(status=st, rc=rc, asserts=asserts, secs=round(time.time() - t0, 1))


def check_core(d, exp, sva=False):
    statuses = []
    for (r, c, ml) in CORE_GEOMS:
        if sva and (r, c, ml) != (3, 2, 4):
            continue
        tag = f"core_{r}x{c}_{ml}" + ("_sva" if sva else "")
        exe = os.path.join(d, tag, "core_tb")
        if not os.path.exists(exe):
            statuses.append("build-fail")
            continue
        outp = os.path.join(d, f"{tag}.out")
        res = run([exe, "--in", os.path.join(BUILD, f"core_{r}x{c}_{ml}.in"), "--out", outp, "--seed", "5",
                   "--gap", "0.3", "--bp", "0.3"], os.path.join(d, f"{tag}.log"))
        if sva:
            statuses.append(res["status"])
            continue
        if res["status"] != "ok":
            statuses.append(res["status"])
            continue
        a = CE.read_out(outp)
        objs = [(int(x[1]), int(x[2] & 1), int((x[2] >> 1) & 1)) for x in a if x[0] == 1]
        dbgs = [(int(x[1]), int(x[2] & 1)) for x in a if x[0] == 2]
        of, df = IO.split_obj(objs)[0], IO.split_dbg(dbgs)[0]
        e = exp["core"][(r, c, ml)]
        bad = len(of) != len(e["obj"]) or len(df) != len(e["dbg"])
        if not bad:
            for i in range(len(of)):
                if of[i] != e["obj"][i] or df[i] != e["dbg"][i]:
                    bad = True
                    break
                n = e["ncomp"][i]
                if n is not None and sum(1 for b in of[i] if b[1] and not b[2]) != n:
                    bad = True
                    break
        statuses.append("mismatch" if bad else "pass")
    return statuses


def check_top(d, tag, suite, exp):
    """suite 'top' (main run) or 'rst' (reset run). -> (run status dict, parsed output or None)"""
    exe = os.path.join(d, tag, "harness")
    if not os.path.exists(exe):
        return dict(status="build-fail"), None
    outp = os.path.join(d, f"{tag}_{suite}.out")
    if suite == "top":
        cmd = [exe, "--in", os.path.join(BUILD, "top.in"), "--out", outp, "--seed", "9", "--gap", "0.2", "--bp", "0.3",
               "--dbg-bp", "0.3", "--quiet", "--cov-file", os.path.join(d, f"{tag}_{suite}.cov")]
    else:
        cmd = [exe, "--in", os.path.join(BUILD, "top_rst.in"), "--out", outp, "--seed", "71", "--gap", "0.1", "--bp", "0.6",
               "--dbg-bp", "0.6", "--quiet", "--cov-file", os.path.join(d, f"{tag}_{suite}.cov")] + exp["rst_args"]
    res = run(cmd, os.path.join(d, f"{tag}_{suite}.log"))
    if res["status"] != "ok":
        return res, None
    try:
        return res, (IO.read_output(outp) if suite == "top" else IO.read_output_segments(outp))
    except Exception:  # noqa: BLE001
        res["status"] = "unreadable"
        return res, None


def judge_frames(exps, of, df):
    """Complete frames vs expectations -> (model_ok, golden_ok)."""
    model_ok = golden_ok = True
    di = 0
    for i, ex in enumerate(exps):
        o = of[i] if i < len(of) else []
        dd = []
        if ex["dbg_en"]:
            dd = df[di] if di < len(df) else []
            di += 1
        if o != ex["obj"] or (ex["dbg_en"] and dd != ex["dbg"]):
            model_ok = False
        try:
            recs, footer = IO.decode_obj_frame(o)
            if footer[2] != ex["gobst"]:
                golden_ok = False
            if not ex["overflow"]:
                if sorted(recs, key=lambda t: (t[3], t[1]) + t) != ex["gobjs"] or (footer[1] >> 16, footer[3]) != ex["gfilt"]:
                    golden_ok = False
            if ex["dbg_en"]:
                dec = IO.decode_dbg(dd, R, C)
                if ((dec["cls"] != ex["gcls"]).any() or (dec["ll"] != ex["gl"]).any() or (dec["lu"] != ex["gu"]).any()
                        or (dec["lw"] != ex["gw"]).any()):
                    golden_ok = False
                elif not ex["overflow"]:
                    lab = IO.resolve(dec["labels"], dec["dump"])
                    if not G.same_partition(lab.ravel().tolist(), ex["gcomp"].ravel().tolist()):
                        golden_ok = False
        except Exception:  # noqa: BLE001
            golden_ok = False
    return model_ok, golden_ok


def judge_top(exp, out):
    """Main run -> (model_ok, golden_ok); the register read-back counts for the model column."""
    obj, dbg, regs = out
    of, orest = IO.split_obj(obj)
    df, drest = IO.split_dbg(dbg)
    e = exp["top"]
    model_ok = len(of) == len(e) and not orest and not drest and all(regs.get(a) == v for a, v in exp["regs_top"].items())
    golden_ok = len(of) == len(e) and not orest
    mo, go = judge_frames(e, of, df)
    return model_ok and mo, golden_ok and go


def judge_rst(exp, out):
    """Reset run -> (model_ok, golden_ok): segment structure, every complete frame, registers after the last reset."""
    segs, regs = out
    es = exp["rst_segs"]
    model_ok = golden_ok = len(segs) == len(es)
    for k, ex in enumerate(es):
        if k >= len(segs):
            break
        sg = segs[k]
        of, orest = IO.split_obj(sg["obj"])
        df, drest = IO.split_dbg(sg["dbg"])
        n = ex["end"] - ex["start"]
        ndbg = sum(1 for f in ex["frames"] if f["dbg_en"])
        last = k == len(es) - 1
        if sg["start"] != ex["start"] or len(of) != n or (last and (orest or drest)):
            model_ok = golden_ok = False
        if len(df) not in (ndbg, ndbg + (1 if ex["abandoned_dbg"] else 0)) or (last and len(df) != ndbg):
            model_ok = False
        mo, go = judge_frames(ex["frames"], of, df[:ndbg])
        model_ok &= mo
        golden_ok &= go
    if any(regs.get(a) != v for a, v in exp["regs_rst"].items()):
        model_ok = False
    return model_ok, golden_ok


def mutate_src(m):
    _, f, _, _, old, new = m
    s = open(SRC[f]).read()
    assert s.count(old) == 1, f"mutant {m[0]}: pattern occurs {s.count(old)} times"
    return s.replace(old, new)


def run_mutant(mid, exp, bkey, force=False):
    d = os.path.join(BUILD, f"m{mid}")
    rj = os.path.join(d, "result.json")
    if mid == 0:
        which = "core"
        text = open(SRC["core"]).read()
        desc, area = "unmodified RTL (reference)", "-"
    else:
        m = next(x for x in MUTANTS if x[0] == mid)
        which, area, desc = m[1], m[2], m[3]
        text = mutate_src(m)
    key = sha([bkey, which, text])
    if mid != 0 and not force and os.path.exists(rj):
        try:
            old = json.load(open(rj))
            if old.get("key") == key:
                old["cached"] = True
                return old
        except Exception:  # noqa: BLE001
            pass
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, os.path.basename(SRC[which]))
    open(path, "w").write(text)
    t0 = time.time()
    brc = build(d, which, path)
    cols = {}
    if which == "core":
        st = check_core(d, exp)
        cols["core_exh"] = ("survived" if all(s == "pass" for s in st) else
                            "killed-timeout" if all(s in ("pass", "timeout", "watchdog") for s in st) else "killed")
        if any(s == "build-fail" for s in st):
            cols["core_exh"] = "build-fail"
    else:
        cols["core_exh"] = "n/a"
    statuses, mo_all, go_all = [], True, True
    for suite, judge in (("top", judge_top), ("rst", judge_rst)):
        res, out = check_top(d, "top", suite, exp)
        statuses.append(res["status"])
        if out is not None:
            mo, go = judge(exp, out)
            mo_all &= mo
            go_all &= go
    if all(s == "ok" for s in statuses):
        cols["top_model"] = "survived" if mo_all else "killed"
        cols["top_golden"] = "survived" if go_all else "killed"
    else:
        bad = [s for s in statuses if s != "ok"]
        k = ("build-fail" if "build-fail" in bad else
             "killed-timeout" if all(s in ("timeout", "watchdog") for s in bad) else "killed")
        cols["top_model"] = "killed" if (k != "build-fail" and not mo_all) else k
        cols["top_golden"] = "killed" if (k != "build-fail" and not go_all) else k
    sv, sasserts = [], []
    for suite in ("top", "rst"):
        sres, _ = check_top(d, "top_sva", suite, exp)
        sv.append(sres["status"])
        sasserts += sres.get("asserts", [])
    if which == "core":
        sv += check_core(d, exp, sva=True)
    cols["sva"] = ("killed" if "assert" in sv else "killed-timeout" if any(s in ("timeout", "watchdog") for s in sv)
                   else "build-fail" if "build-fail" in sv else "survived")
    r = dict(id=mid, file=which, area=area, desc=desc, columns=cols, build=brc, sva_asserts=sorted(set(sasserts)),
             run_status=statuses, secs=round(time.time() - t0, 1), key=key)
    json.dump(r, open(rj, "w"), indent=1)
    return r


def parse_ids(s):
    out = []
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out


def equivalents():
    p = os.path.join(ROOT, "mutation", "equivalent_v2.md")
    eq = {}
    if os.path.exists(p):
        for m in re.finditer(r"^## m(\d+)\b(.*?)(?=^## m|\Z)", open(p).read(), re.M | re.S):
            eq[int(m.group(1))] = " ".join(m.group(2).split())[:400]
    return eq


def report(results):
    eq = equivalents()
    rows = []
    for r in sorted(results, key=lambda r: r["id"]):
        if r["id"] == 0:
            continue
        killers = [c for c in COLUMNS if r["columns"].get(c, "").startswith("killed")]
        rows.append(dict(id=r["id"], file=r["file"], area=r["area"], desc=r["desc"], **{c: r["columns"].get(c) for c in COLUMNS},
                         first_killer=killers[0] if killers else "survived", only_killer=killers[0] if len(killers) == 1 else "",
                         equivalent="yes" if (not killers and r["id"] in eq) else "",
                         note=eq.get(r["id"], "") if not killers else "", sva_asserts=" ".join(r.get("sva_asserts", []))))
    if not rows:
        print("no mutant results yet (only the reference): no report written")
        return dict(total=0, killed=0, equivalent=0, score_pct=0.0, reference_ok=False)
    os.makedirs(os.path.join(ROOT, "reports", "v2"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "v2", "kill_matrix.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    ref = next((r for r in results if r["id"] == 0), None)
    ref_ok = bool(ref) and all(v in ("survived", "n/a") for v in ref["columns"].values())
    killed = sum(1 for r in rows if r["first_killer"] != "survived")
    equiv = sum(1 for r in rows if r["equivalent"] == "yes")
    surv_ne = [r["id"] for r in rows if r["first_killer"] == "survived" and r["equivalent"] != "yes"]
    ne = len(rows) - equiv
    summ = dict(rtl_sha256={os.path.relpath(f, ROOT): hashlib.sha256(open(f, "rb").read()).hexdigest()
                            for f in SRC.values()},
                total=len(rows), killed=killed, equivalent=equiv, non_equivalent=ne,
                score_pct=round(100.0 * killed / max(1, ne), 1), survivors_non_equivalent=surv_ne, reference_ok=ref_ok,
                per_column={c: sum(1 for r in rows if str(r[c]).startswith("killed")) for c in COLUMNS},
                only_killer={c: sum(1 for r in rows if r["only_killer"] == c) for c in COLUMNS},
                per_file={f: dict(total=sum(1 for r in rows if r["file"] == f),
                                  killed=sum(1 for r in rows if r["file"] == f and r["first_killer"] != "survived"))
                          for f in FILES})
    json.dump(summ, open(os.path.join(ROOT, "reports", "v2", "mutation.json"), "w"), indent=1)
    with open(os.path.join(ROOT, "reports", "v2", "mutation.md"), "w") as fh:
        fh.write("# v2.0 mutation campaign (generated by mutation/run_mutants_v2.py)\n\n"
                 f"{summ['total']} mutants ({summ['per_file']['core']['total']} cca_link_core, {summ['per_file']['fe']['total']} "
                 f"rimg_fe, {summ['per_file']['top']['total']} rimg_top, {summ['per_file']['regs']['total']} rimg_regs), "
                 f"{killed} killed, {equiv} argued equivalent (mutation/equivalent_v2.md), score {summ['score_pct']} % "
                 f"of non-equivalent; surviving non-equivalent: {surv_ne or 'none'}; reference (unmodified) passes every column: "
                 f"{ref_ok}.\n\nKills per column: {summ['per_column']}; only-killer: {summ['only_killer']}.\n\n"
                 "| id | file | area | mutant | core_exh | top_model | top_golden | sva | first killer | note |\n"
                 "|---|---|---|---|---|---|---|---|---|---|\n")
        for r in rows:
            fh.write(f"| {r['id']} | {r['file']} | {r['area']} | {r['desc']} | {r['core_exh']} | {r['top_model']} | "
                     f"{r['top_golden']} | {r['sva']} | {r['first_killer']} | {('EQUIVALENT: ' + r['note'][:120]) if r['equivalent'] else ''} |\n")
    return summ


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--ids", default="")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    exp = expected()
    bkey = base_key(exp)
    ids = parse_ids(a.ids) if a.ids else [0] + [m[0] for m in MUTANTS]
    if 0 not in ids:
        ids = [0] + ids                     # the reference is always rerun
    results = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = {ex.submit(run_mutant, i, exp, bkey, a.force): i for i in ids}
        for f in as_completed(futs):
            r = f.result()
            results.append(r)
            print(f"m{r['id']:3d} {r['file']:4s} {r['columns']} {r['secs']} s{' (cached, same key)' if r.get('cached') else ''} "
                  f"({len(results)}/{len(ids)}, {time.time() - t0:.0f} s)", flush=True)
    # report only results whose key matches the current sources (a stale result.json is never reported)
    allres = []
    for i in [0] + [m[0] for m in MUTANTS]:
        p = os.path.join(BUILD, f"m{i}", "result.json")
        if os.path.exists(p):
            r = json.load(open(p))
            m = next((x for x in MUTANTS if x[0] == i), None)
            txt = open(SRC["core"]).read() if i == 0 else mutate_src(m)
            if r.get("key") == sha([bkey, "core" if i == 0 else m[1], txt]):
                allres.append(r)
    summ = report(allres)
    print(json.dumps(summ, indent=1))
    return 0 if summ["reference_ok"] and summ["score_pct"] >= 95 and summ["total"] == len(MUTANTS) else 1


if __name__ == "__main__":
    sys.exit(main())
