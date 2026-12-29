"""v2.0 RTL regressions: rectification front end alone (RECT_ONLY=1) and raw -> disparity (stereo_top).

  random     front end: random cameras, random node maps, identity, far-outside and window-tight maps,
             random back-pressure; the expected image is computed by cv2.remap itself
  variants   the same with 32x32 cells (G=5) and with a 64-row line buffer (LOGN=6)
  miss       deliberately wrong ROWS_UP: no hang, golden window semantics, sticky STATUS[5]
  limits     node-memory limit (flagged, never silent), larger NA build, ENABLE low, FRAMES without a final EOL
  fuzz       random beat-level damage, size changes between frames, resets in mid-frame
  errors     framing errors (early SOF, short / long rows, garbage before SOF), next frame bit-exact
  regs       register read-back, clamps, W1C, address decode of the combined AXI-Lite map
  full       stereo_top D=16 (II=1 and II=2) random frames: disparity == golden(remap -> SGM)
  motorcycle front end and D=64 stereo_top on the full raw Motorcycle pair -> build/rtl_out_rect/*.npy
Each writes reports/sim/rect_<name>.json and exits non-zero on failure.
"""
import os
import subprocess
import sys
import time

import cv2
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
import scripts.run_rtl as rr  # noqa: E402
from golden import rectify_ref as ref  # noqa: E402
from golden.sgm_ref import load_motorcycle, sgm  # noqa: E402
from scripts.raw_pair import distort  # noqa: E402

RECT_FILES = ["axis_fifo2.sv", "rect_line_buf.sv", "rect_mapgen.sv", "rect_core.sv", "rect_regs.sv", "stereo_top.sv"]
rr.REG.update(RVERSION=0x100, RCTRL=0x104, RSTATUS=0x108, RWIDTH=0x10C, RHEIGHT=0x110, ROWS_UP=0x114,
              GEOMETRY=0x118, MAP_ADDR=0x11C, MAP_DATA=0x120, RFRAMES=0x124)


def build(rect_only=True, D=16, extra=(), rtl=None, bd=None, opt="-O3", cov=False):
    rtl = rtl or os.path.join(ROOT, "rtl")
    tag = "v2_" + ("rect" if rect_only else f"full_D{D}") + "".join(e.replace("-G", "_").replace("=", "") for e in extra) \
        + ("_cov" if cov else "")
    bd = bd or os.path.join(ROOT, "build", tag)
    exe = os.path.join(bd, "Vstereo_top")
    srcs = [os.path.join(rtl, f) for f in rr.RTL_FILES + RECT_FILES]
    tbs = [os.path.join(ROOT, "tb/verilator", f) for f in ("rowbuf_shadow.sv", "tb_main.cpp")]
    if os.path.exists(exe) and os.path.getmtime(exe) > max(os.path.getmtime(p) for p in srcs + tbs):
        return exe
    os.makedirs(bd, exist_ok=True)
    cmd = ["verilator", "--cc", "--exe", "--build", opt, "--x-assign", "fast", "--x-initial", "fast", "-Wno-fatal",
           "-Wno-lint", "-DSIM_ASSERT", f"-GRECT_ONLY={int(rect_only)}", f"-GD={D}", *extra,
           "--top-module", "stereo_top", "-I" + rtl, "--Mdir", bd, "-j", "4", "-CFLAGS", "-O2 -DTB_STEREO_TOP"]
    if cov:
        cmd += ["--coverage-line", "--coverage-user"]
    t0 = time.time()
    r = subprocess.run(cmd + srcs + tbs, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-5000:])
        raise SystemExit("verilator build failed")
    print(f"built {exe} in {time.time() - t0:.1f}s")
    return exe


class RJob(rr.Job):
    def __init__(self, seed, profile, G=4, N=32, rect_only=True, D=16):
        super().__init__(seed, profile)
        self.G, self.N, self.rect_only, self.D = G, N, rect_only, D
        self.map_id = None

    def load_map(self, nodes, map_id):
        if map_id == self.map_id:
            return
        self.wait_outputs(self.n_out())          # the node memory may only change between frames
        for cam in (0, 1):
            self.write("MAP_ADDR", cam << 15, force=True)
            for dx, dy in np.asarray(nodes[cam]).reshape(-1, 2):
                self.write("MAP_DATA", ((int(dy) & 0xFFFF) << 16) | (int(dx) & 0xFFFF), force=True)
        self.map_id = map_id

    def config(self, w, h, U, P1=4, P2=24, median=False, inval=True):
        self.write("RWIDTH", w)
        self.write("RHEIGHT", h)
        self.write("ROWS_UP", U)
        if not self.rect_only:
            for k, v in (("WIDTH", w), ("HEIGHT", h), ("P1", P1), ("P2", P2), ("MEDIAN_EN", int(median)),
                         ("INVALIDATE_LEFT", int(inval))):
                self.write(k, v)

    def expected(self, rect, P1=4, P2=24, median=False, inval=True):
        if self.rect_only:
            return (rect[1].astype(np.uint16) << 8) | rect[0]
        return sgm(rect[0], rect[1], D=self.D, P1=P1, P2=P2, paths=4, median=median, invalidate_left=inval)

    def frame(self, raw, nodes, map_id, U=None, use_cv=True, **kw):
        """raw = (left, right). Returns the window parameters actually used."""
        h, w = raw[0].shape
        s = [ref.absolute(ref.decompress(n, h, w, self.G)) for n in nodes]
        Um, Dn = ref.window_params(s, h)
        if U is None:
            U = Um
            assert U <= self.N - 3 and U + Dn + 1 <= self.N, (U, Dn)
        self.load_map(nodes, map_id)
        self.config(w, h, U, **kw)
        if use_cv:
            rect = [cv2.remap(i, *ref.to_cv_maps(m), cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
                    for i, m in zip(raw, s)]
        else:
            rect = [ref.remap(i, m, U, self.N)[0] for i, m in zip(raw, s)]
        self.beats(*rr.frame_beats(*raw))
        self.expect.append((w, h, self.expected(rect, **kw)))
        return Um, Dn


# ---------------------------------------------------------------------------
def raw_images(rng, h, w):
    k = int(rng.integers(0, 3))
    ims = rng.integers(0, 256, (2, h, w), dtype=np.uint8)
    if k == 1:
        ims = ((ims > 127) * 255).astype(np.uint8)
    if k == 2:
        ims = np.stack([cv2.GaussianBlur(i, (0, 0), 1.5) for i in ims])
    return ims[0], ims[1]


def random_nodes(rng, h, w, G, N, kind):
    """Node maps whose vertical reach fits the N-row window by construction (checked by RJob.frame)."""
    gh, gw = ref.grid_shape(h, w, G)
    if kind == "camera":
        while True:
            nodes = [ref.nodes_from_camera(c, w, h, G) for c in ref.camera_pair(w, h, int(rng.integers(1 << 30)))]
            U, Dn = ref.window_params([ref.absolute(ref.decompress(n, h, w, G)) for n in nodes], h)
            if U + Dn + 1 <= N and U <= N - 3:
                return nodes
    if kind == "identity":
        return [np.zeros((gh, gw, 2), np.int32)] * 2
    # vertical band [lo, hi] px (tight: the whole window), horizontal anything
    span = N - 2 if kind == "tight" else int(rng.integers(1, N - 2))
    lo = -int(rng.integers(0, N - 2)) if kind != "tight" else -int(rng.integers(2, N - 3))
    hi = lo + span
    xr = {"tight": 40, "noise": 200, "far": 32000}[kind]
    out = []
    for _ in range(2):
        dy = rng.integers(32 * lo, 32 * hi, (gh, gw))            # reach: lo .. hi-1 (+1 for the lower neighbour)
        if kind == "tight":                                       # both ends of the window, last row with non-zero weight
            dy = np.where(rng.integers(0, 2, (gh, gw)) == 1, 32 * lo, 32 * hi + 16)
            dy[:, :2] = np.where(rng.integers(0, 2, (gh, 1)) == 1, 32 * lo, 32 * hi + 16)
            dy[-3:, :2], dy[-3:, 2:4] = 32 * lo, 32 * hi + 16          # and both ends occur while rows are in the image
        dx = rng.integers(-xr, xr + 1, (gh, gw))
        out.append(np.stack([dx, dy], axis=-1).astype(np.int32))
    return out


def run(exe, job, tag, frames, **info):
    res, outs = rr.run_job(exe, job, tag)
    res["frames"] = frames
    res.update(info)
    print(tag, res["profile"], "pass" if res["pass"] else "FAIL", res["pixel_mismatches"], res["framing_errors"],
          res["shadow_violations"], res["sim_errors"][:2])
    return res, outs


def random_suite(name, exe, seed, jobs, G=4, N=32, rect_only=True, D=16):
    rng = np.random.default_rng(seed)
    results = []
    kinds = ["camera", "noise", "tight", "identity", "far", "camera", "noise", "tight"]
    for j in range(jobs):
        job = RJob(int(rng.integers(1, 1 << 31)), rr.PROFILES[j % len(rr.PROFILES)], G, N, rect_only, D)
        nf = 0
        used = []
        for i in range(5):
            h, w = int(rng.integers(1, 90)), int(rng.integers(16, 180))
            if (j, i) == (0, 0):
                h, w = 1, 16
            if (j, i) == (1, 0):
                h, w = 40, 1024
            if (j, i) == (2, 0):
                h, w = 300, 48
            kind = kinds[(i + j) % len(kinds)]
            nodes = random_nodes(rng, h, w, G, N, kind)
            # sgm_top latches P1/P2/... at ITS SOF, which lags the raw SOF by the rectifier latency, so
            # they may only change between frames (load_map waits); one parameter set per map here
            kw = {} if rect_only else dict(P1=int(rng.integers(0, 64)), P2=int(rng.integers(0, 40)),
                                           median=bool(rng.integers(0, 2)), inval=bool(rng.integers(0, 2)))
            for _ in range(1 + int(rng.integers(0, 2))):         # sometimes two frames back to back
                used.append([kind, *job.frame(raw_images(rng, h, w), nodes, (j, i), **kw)])
                nf += 1
        job.wait_outputs(job.n_out())
        job.read("RSTATUS")
        res, _ = run(exe, job, f"{name}_{j}", nf, maps=used)
        res["full_window_frames"] = sum(u[1] + u[2] + 1 == N for u in used)
        res["status_clean"] = res["reads"][-1].endswith("0x00000000")
        res["pass"] = res["pass"] and res["status_clean"]
        results.append(res)
    return results


def cmd_random():
    return rr.summarize("rect_random", random_suite("rect_random", build(), 2000, 8),
                        dict(reference="cv2.remap " + cv2.__version__))


def cmd_variants():
    r = random_suite("rect_g5", build(extra=("-GG=5",)), 2100, 4, G=5)
    r += random_suite("rect_n64", build(extra=("-GLOGN=6",)), 2200, 4, N=64)
    return rr.summarize("rect_variants", r, dict(reference="cv2.remap " + cv2.__version__))


def cmd_full():
    r = random_suite("rect_full_ii1", build(False), 2300, 6, rect_only=False)
    r += random_suite("rect_full_ii2", build(False, extra=("-GII=2", "-GDIAG_MIN_REG_EVERY=2", "-GWTA_REG_EVERY=1")),
                      2400, 3, rect_only=False)
    return rr.summarize("rect_full", r, dict(D=16, reference="golden sgm(cv2.remap)"))


def cmd_miss():
    exe = build()
    rng = np.random.default_rng(2500)
    results = []
    for j in range(4):
        job = RJob(50 + j, rr.PROFILES[(2 * j) % len(rr.PROFILES)])
        lost = 0
        for i in range(4):
            h, w = int(rng.integers(40, 90)), int(rng.integers(16, 120))
            gh, gw = ref.grid_shape(h, w)
            nodes = [np.stack([rng.integers(-300, 300, (gh, gw)), rng.integers(-32 * 40, 32 * 40, (gh, gw))], -1)
                     .astype(np.int32) for _ in range(2)]
            U = int(rng.integers(0, 30))
            raw = raw_images(rng, h, w)
            lost += sum(ref.remap(im, ref.absolute(ref.decompress(n, h, w)), U)[1] for im, n in zip(raw, nodes))
            job.frame(raw, nodes, i, U=U, use_cv=False)
        job.wait_outputs(job.n_out())
        job.read("RSTATUS")
        job.write("RSTATUS", 0x3F, force=True)
        job.read("RSTATUS")
        res, _ = run(exe, job, f"rect_miss_{j}", 4, neighbours_lost=lost)
        res["pass"] = bool(res["pass"] and lost > 0 and res["reads"][0].endswith("20") and res["reads"][1].endswith("00"))
        results.append(res)
    return rr.summarize("rect_miss", results)


def repaired(beats, w, h):
    """Reference model of the framing repair: list of (pixel, flags) after SOF -> h x w image."""
    img = np.zeros(h * w, np.uint16)
    y = x = 0
    k = 0
    while k < len(beats) and y < h:
        d, f = beats[k]
        if (f & 1) and (x or y):
            break                                  # early SOF: rest of the frame is zero
        img[y * w + x] = d
        k += 1
        if x == w - 1:
            while not (f & 2) and k < len(beats) and not (beats[k][1] & 1):      # long row: drop to EOL
                f = beats[k][1]
                k += 1
            y, x = y + 1, 0
        elif f & 2:
            y, x = y + 1, 0                        # short row: zero padded
        else:
            x += 1
    img = img.reshape(h, w)
    return (img & 0xFF).astype(np.uint8), (img >> 8).astype(np.uint8)


def const_map(h, w, dx, dy):
    """Constant-offset maps: one node memory content that is valid for every frame size."""
    return [ref.absolute(np.broadcast_to(np.array([dx[c], dy[c]], np.int64), (h, w, 2))) for c in (0, 1)]


def load_const(job, dx, dy, n):
    for cam in (0, 1):
        job.write("MAP_ADDR", cam << 15, force=True)
        for _ in range(n):
            job.write("MAP_DATA", ((dy[cam] & 0xFFFF) << 16) | (dx[cam] & 0xFFFF), force=True)


def cmd_limits():
    exe = build()
    rng = np.random.default_rng(2700)
    results = []
    cam = ref.camera_pair(1024, 480)
    # 1024 x 480 uses 2015 of the 2048 nodes: exact. One more grid row (2080 nodes) must raise STATUS[6].
    for h, na, want in ((480, 11, 0x00), (481, 11, 0x40), (768, 12, 0x00)):
        x = build(extra=("-GNA=12",)) if na == 12 else exe
        job = RJob(90 + h, rr.PROFILES[1])
        nodes = [np.clip(ref.nodes_from_camera(c, 1024, h), -320, 320) for c in cam]
        raw = raw_images(rng, h, 1024)
        if want == 0:
            job.frame(raw, nodes, 0)
        else:
            job.load_map(nodes, 0)
            job.config(1024, h, 10)
            job.beats(*rr.frame_beats(*raw))
            job.expect.append((1024, h, None))          # the picture is invalid by definition; framing must hold
        job.wait_outputs(job.n_out())
        job.read("RSTATUS")
        res, _ = run(x, job, f"rect_limit_{h}_na{na}", 1, nodes=int(np.prod(ref.grid_shape(h, 1024))))
        res["pass"] = bool(res["pass"] and int(res["reads"][0].split()[2], 16) == want)
        results.append(res)
    # ENABLE = 0 between frames: nothing is consumed beyond the 2-entry FIFO, no status bit; then it resumes
    job = RJob(95, rr.PROFILES[0])
    nodes = random_nodes(rng, 20, 32, 4, 32, "camera")
    job.frame(raw_images(rng, 20, 32), nodes, 0)
    job.wait_outputs(job.n_out())
    job.write("RCTRL", 0, force=True)
    job.beats([5, 6], [0, 2])                           # two stray beats fit into the FIFO and must stay there
    for _ in range(20):
        job.read("RSTATUS")
    job.write("RCTRL", 1, force=True)
    job.frame(raw_images(rng, 20, 32), nodes, 0)
    job.wait_outputs(job.n_out())
    job.read("RSTATUS")                                 # the stray beats are reported once enabled
    res, _ = run(exe, job, "rect_enable", 2)
    v = [int(x.split()[2], 16) for x in res["reads"]]
    res["pass"] = bool(res["pass"] and v[:20] == [0] * 20 and v[20] == 0x8)
    results.append(res)
    # last row without TLAST: the frame still counts as finished (software polls FRAMES before a map change)
    job = RJob(96, rr.PROFILES[0])
    raw = raw_images(rng, 20, 32)
    d, f = rr.frame_beats(*raw)
    f[-1, -1] = 0
    job.load_map(nodes, 0)
    s = [ref.absolute(ref.decompress(n, 20, 32)) for n in nodes]
    job.config(32, 20, ref.window_params(s, 20)[0])
    job.beats(d, f)
    job.expect.append((32, 20, job.expected([ref.remap(a, m)[0] for a, m in zip(raw, s)])))
    job.wait_outputs(job.n_out())
    for _ in range(20):
        job.read("RFRAMES")
    job.frame(raw_images(rng, 20, 32), nodes, 0)
    job.wait_outputs(job.n_out())
    job.read("RSTATUS")
    res, _ = run(exe, job, "rect_no_last_eol", 2)
    v = [int(x.split()[2], 16) for x in res["reads"]]
    res["pass"] = bool(res["pass"] and v[19] == 1 and v[20] == 0x4)
    results.append(res)
    return rr.summarize("rect_limits", results)


def cmd_fuzz():
    exe = build()
    results = []
    for sd in range(32):
        rng = np.random.default_rng(2800 + sd)
        job = RJob(sd + 1, rr.PROFILES[sd % 8])
        dx = [int(v) for v in rng.integers(-600, 600, 2)]
        dy = [int(v) for v in rng.integers(-13 * 32, 14 * 32, 2)]
        U = max(0, *[-(v >> 5) for v in dy])
        load_const(job, dx, dy, 128)
        for i in range(30):
            h, w = int(rng.integers(1, 40)), int(rng.integers(16, 70))
            if sd % 2 and i == 15:                       # cut a frame in the middle by a reset
                d, f = rr.frame_beats(*raw_images(rng, h + 30, w))
                job.config(w, h + 30, U)
                k = int(rng.integers(3, d.size))
                job.beats(d.ravel()[:k], f.ravel()[:k])
                job.reset(int(rng.integers(1, 5)))
            # width/height may only change between frames; frames of one size run back to back
            if i % 3 != 0 and i != 15:
                h, w = last
            else:
                job.wait_outputs(job.n_out())
            last = (h, w)
            job.config(w, h, U)
            d, f = rr.frame_beats(*raw_images(rng, h, w))
            d, f = [int(v) for v in d.ravel()], [int(v) for v in f.ravel()]
            if rng.random() < 0.6:
                damage(rng, d, f)
            job.beats(d, f)
            im = repaired(list(zip(d, f)), w, h)
            s = const_map(h, w, dx, dy)
            job.expect.append((w, h, job.expected([ref.remap(a, m, U)[0] for a, m in zip(im, s)])))
            if i % 3 == 2:                               # flush: a truncated frame only ends at the next SOF
                h, w = last
                raw = raw_images(rng, h, w)
                job.beats(*rr.frame_beats(*raw))
                job.expect.append((w, h, job.expected([ref.remap(a, m, U)[0] for a, m in zip(raw, s)])))
        res, _ = run(exe, job, f"rect_fuzz_{sd}", len(job.expect), reset=bool(sd % 2))
        results.append(res)
    return rr.summarize("rect_fuzz", results)


def damage(rng, d, f):
    """Beat-level damage: flipped TLAST, lost beats, inserted beats, truncation, trailing garbage."""
    for _ in range(int(rng.integers(1, 8))):
        k, op = int(rng.integers(1, len(d))), int(rng.integers(0, 6))
        if op == 0:
            f[k] ^= 2
        elif op == 1 and len(d) > 6:
            m = int(rng.integers(1, min(60, len(d) - k + 1)))
            del d[k:k + m], f[k:k + m]
        elif op == 2:
            m = int(rng.integers(1, 120))
            d[k:k] = [int(v) for v in rng.integers(0, 65536, m)]
            f[k:k] = [int(v) for v in 2 * (rng.random(m) < 0.05)]
        elif op == 3 and k > 4:
            del d[k:], f[k:]
        elif op == 4:
            f[0] ^= 2
        elif op == 5:
            d += [7] * 5
            f += [int(v) * 2 for v in rng.integers(0, 2, 5)]
        while len(d) < 5:
            d.append(9)
            f.append(0)


def cmd_errors():
    exe = build()
    rng = np.random.default_rng(2600)
    results = []
    kinds = [("early_sof", 0x1), ("early_sof_col0", 0x1), ("short_row", 0x2), ("short_last_row", 0x2), ("eol_on_first", 0x2),
             ("long_row", 0x4), ("long_last_row", 0x4), ("garbage", 0x8), ("long_then_sof", 0x5)]
    for j, (kind, want) in enumerate(kinds):
        job = RJob(70 + j, rr.PROFILES[j % len(rr.PROFILES)])
        h, w = 24, 40
        nodes = random_nodes(rng, h, w, 4, 32, "camera")
        good = raw_images(rng, h, w)
        job.frame(good, nodes, 0)
        data, flags = rr.frame_beats(*raw_images(rng, h, w))
        d, f = list(data.ravel()), list(flags.ravel())
        r = int(rng.integers(3, 20))
        if kind == "early_sof":
            d, f = d[:r * w + 7], f[:r * w + 7]
        elif kind == "early_sof_col0":
            d, f = d[:r * w], f[:r * w]
        elif kind in ("short_row", "short_last_row"):
            r = h - 1 if kind == "short_last_row" else r
            del d[r * w + 5:r * w + w - 1], f[r * w + 5:r * w + w - 1]
        elif kind == "eol_on_first":
            del d[1:w], f[1:w]
            f[0] = 3
        elif kind in ("long_row", "long_last_row"):
            r = h - 1 if kind == "long_last_row" else r
            p = r * w + w - 1
            d[p:p] = [0xABCD] * 9
            f[p:p] = [0] * 9
        elif kind == "long_then_sof":                # row never ends, the next SOF arrives instead
            d, f = d[:r * w] + [0x1234] * (w + 6), f[:r * w] + [0] * (w + 6)
        bad = list(zip(d, f))
        if kind == "garbage":
            job.beats([1, 2, 3, 4, 5], [0, 2, 0, 0, 2])
        job.beats(d, f)
        s = [ref.absolute(ref.decompress(n, h, w)) for n in nodes]
        im = repaired(bad, w, h)
        job.expect.append((w, h, job.expected([ref.remap(a, m)[0] for a, m in zip(im, s)])))
        job.frame(raw_images(rng, h, w), nodes, 0)
        job.wait_outputs(job.n_out())
        job.read("RSTATUS")
        res, _ = run(exe, job, f"rect_err_{kind}", 3, kind=kind, status_expected=want)
        res["pass"] = bool(res["pass"] and int(res["reads"][0].split()[2], 16) == want)
        results.append(res)
    return rr.summarize("rect_errors", results)


def cmd_regs():
    exe = build(False)
    job = RJob(9, rr.PROFILES[0], rect_only=False)
    checks = []

    def chk(name, want):
        job.read(name)
        checks.append((name, want))
    chk("RVERSION", 0x52454301)
    chk("VERSION", 0x53474D01)
    chk("GEOMETRY", (11 << 16) | (5 << 8) | 4)
    for n, v, want in (("RWIDTH", 5, 16), ("RWIDTH", 4000, 1024), ("RWIDTH", 33, 33), ("RHEIGHT", 0, 1), ("RHEIGHT", 9999, 2047),
                       ("RHEIGHT", 50, 50), ("ROWS_UP", 30, 29), ("ROWS_UP", 7, 7), ("RCTRL", 0, 0), ("RCTRL", 1, 1),
                       ("WIDTH", 77, 77), ("MAP_ADDR", 0x8123, 0x8123)):
        job.write(n, v, force=True)
        chk(n, want)
    chk("RWIDTH", 33)                 # a write to block 0 must not leak into block 1
    job.write("MAP_DATA", 1, force=True)
    chk("MAP_ADDR", 0x8124)
    chk("RSTATUS", 0x10)
    chk("STATUS", 0)
    job.write("RSTATUS", 0x10, force=True)
    chk("RSTATUS", 0)
    rng = np.random.default_rng(1)
    job.frame(raw_images(rng, 20, 32), random_nodes(rng, 20, 32, 4, 32, "camera"), 0)
    job.wait_outputs(job.n_out())
    chk("RFRAMES", 1)
    chk("FRAMES", 1)
    res, _ = run(exe, job, "rect_regs", 1)
    got = [int(x.split()[2], 16) for x in res["reads"]]
    bad = [(n, hex(w), hex(g)) for (n, w), g in zip(checks, got) if w != g]
    print("register mismatches:", bad)
    res["register_checks"] = len(checks)
    res["register_mismatches"] = bad
    res["pass"] = bool(res["pass"] and not bad and len(got) == len(checks))
    return rr.summarize("rect_regs", [res])


def cmd_motorcycle():
    gl, gr = load_motorcycle()[:2]
    h, w = gl.shape
    cams = ref.camera_pair(w, h)
    raw = (distort(gl, cams[0]), distort(gr, cams[1]))
    nodes = [ref.nodes_from_camera(c, w, h) for c in cams]
    od = os.path.join(ROOT, "build", "rtl_out_rect")
    os.makedirs(od, exist_ok=True)
    for f in os.listdir(od):
        os.remove(os.path.join(od, f))
    np.save(os.path.join(od, "raw_l.npy"), raw[0])
    np.save(os.path.join(od, "raw_r.npy"), raw[1])
    results = []
    job = RJob(31, rr.PROFILES[0])
    used = job.frame(raw, nodes, 0)
    res, outs = run(build(), job, "rect_moto", 1, U=used[0], Dn=used[1], what="front end, no back-pressure")
    results.append(res)
    job = RJob(31, rr.PROFILES[0])                       # frame period: three frames back to back
    for _ in range(3):
        job.frame(raw, nodes, 0)
    res3, _ = run(build(), job, "rect_moto_x3", 3, what="front end, frame period")
    res3["frame_period_clocks"] = (res3["cycles"] - res["cycles"]) / 2
    res3["clocks_per_pixel"] = round(res3["frame_period_clocks"] / (w * h), 4)
    print("frame period", res3["frame_period_clocks"], "clocks,", res3["clocks_per_pixel"], "per pixel")
    results.append(res3)
    if outs[0] is not None:
        np.save(os.path.join(od, "rect_l.npy"), (outs[0] & 0xFF).astype(np.uint8))
        np.save(os.path.join(od, "rect_r.npy"), (outs[0] >> 8).astype(np.uint8))
    exe = build(False, D=64)
    for k, (name, med) in enumerate((("disp", False), ("disp_median", True))):
        job = RJob(32 + k, rr.PROFILES[1 + k], rect_only=False, D=64)
        job.frame(raw, nodes, 0, median=med)
        res, outs = run(exe, job, "rect_moto_" + name, 1, what="stereo_top D=64 " + name)
        results.append(res)
        if outs[0] is not None:
            np.save(os.path.join(od, name + ".npy"), outs[0].astype(np.uint8))
    return rr.summarize("rect_motorcycle", results, dict(D=64))


def cmd_coverage():
    """Line / branch coverage of the v2.0 RTL over short random, miss, error and register runs."""
    global build
    plain = build
    rr.COV["on"] = True
    rr.SUFFIX["s"] = "_cov"
    build = lambda *a, **k: plain(*a, **dict(k, cov=True))              # noqa: E731
    ok = cmd_random() & cmd_miss() & cmd_errors() & cmd_regs() & cmd_limits() & cmd_fuzz()
    ok &= all(r["pass"] for r in random_suite("rect_cov_full", build(False), 2350, 2, rect_only=False))
    rep = rr.coverage_metrics(rr.COV["files"], RECT_FILES)
    from scripts.rtl_hash import rtl_sha256
    rep["rtl_sha256"] = rtl_sha256()
    rep["method"] = "RECT_ONLY and D=16 stereo_top builds; same metric definition as line_coverage.json"
    import json
    os.makedirs(os.path.join(ROOT, "reports", "coverage"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "coverage", "rect_coverage.json"), "w") as f:
        json.dump(rep, f, indent=1)
    print(json.dumps(rep, indent=1))
    return ok and rep["line_coverage_pct"] >= 95.0


if __name__ == "__main__":
    sys.exit(0 if globals()["cmd_" + sys.argv[1]]() else 1)
