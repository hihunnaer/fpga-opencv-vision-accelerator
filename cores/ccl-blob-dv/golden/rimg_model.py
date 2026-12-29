"""Bit-exact model of the v2.0 range-image pipeline (docs/spec_v2.md): rimg_fe (geometry, ground segmentation,
link criterion) and cca_link_core (4-neighbour link-gated union-find CCL, 3D feature records, azimuth-wrap merge,
EOF scan, debug stream, footer, STALL_CYCLES).

This model mirrors the RTL's arithmetic and micro-op order (label allocation order, union order, find-path
compression, parent-table contents, record order, cycle costs). The independent check of the partition and the
records is golden/rimg_bfs.py, which shares no code with this file.

Stream geometry: stream row y = azimuth column (0..COLS-1), stream x = ring (0..RINGS-1).
Arrays in this module are indexed [y, x] (stream order).
"""
import math

import numpy as np

# ------------------------------------------------------------------------------------------- constants
Q15 = 32768
CM_PER_2MM_Q15 = 6554          # 0.2 in Q0.15 (2 mm units -> cm), 6554/32768 = 0.200012
CLS_INVALID, CLS_GROUND, CLS_OBST = 0, 1, 2
VERSION = 0x52494D21           # "RIM!" v2.1 (CTRL.UP_RING; v2.0 was 0x52494D20)


def ring_rom(rings=32, elev_min=-25.0, elev_max=15.0, elev_deg=None):
    """Per-ring Q1.15 (cos, sin) ROM. elev_deg overrides the uniform spacing (HDL-64 script scripts/vivado_host/semantickitti_compare.py)."""
    th = np.deg2rad(np.linspace(elev_min, elev_max, rings) if elev_deg is None else np.asarray(elev_deg, float))
    c = np.clip(np.rint(np.cos(th) * Q15), -Q15, Q15 - 1).astype(np.int64)
    s = np.clip(np.rint(np.sin(th) * Q15), -Q15, Q15 - 1).astype(np.int64)
    return c, s


def az_rom(cols=1024):
    ph = 2.0 * np.pi * np.arange(cols) / cols
    c = np.clip(np.rint(np.cos(ph) * Q15), -Q15, Q15 - 1).astype(np.int64)
    s = np.clip(np.rint(np.sin(ph) * Q15), -Q15, Q15 - 1).astype(np.int64)
    return c, s


def q2_14(v):
    return int(min(65535, max(0, round(v * 16384))))


def link_consts(theta_deg, psi_deg):
    """Q2.14 constants of the angle criterion (README 'Link criterion without atan'):
    A = sin(psi) + tan(theta)*cos(psi), B = tan(theta)."""
    t, p = math.radians(theta_deg), math.radians(psi_deg)
    return q2_14(math.sin(p) + math.tan(t) * math.cos(p)), q2_14(math.tan(t))


class Cfg:
    """Register values (AXI4-Lite, docs/spec_v2.md 1.2) + build parameters."""

    def __init__(self, rings=32, cols=1024, max_labels=1024, **kw):
        self.rings, self.cols, self.max_labels = rings, cols, max_labels
        self.wrap_en = 1
        self.dbg_en = 1
        self.h_sensor = 865            # 1.73 m in 2 mm units (s16)
        self.z_tol = 150               # 0.30 m (u16, 2 mm)
        self.z_max_gnd = 600           # 1.20 m (s16, 2 mm)
        self.tan_alpha_q10 = round(math.tan(math.radians(12.0)) * 1024)   # 218
        self.theta_deg = 10.0
        psi_left = 40.0 / (rings - 1) if rings > 1 else 1.0
        self.a_left, self.b_left = link_consts(self.theta_deg, psi_left)
        self.a_up, self.b_up = link_consts(self.theta_deg, 360.0 / cols)
        self.up_ring = 1               # CTRL bit 2 (v2.1): up / wrap A from the per-ring ROM (exact psi per ring)
        # v2.1 kerb step (docs/spec_v2.md 4); reset values chosen on dev seeds 1000..1019 (scripts/v2_tune_kerb.py)
        self.kerb_h = 75               # KERB_H (u16, 2 mm): largest |d_z| of a kerb step (0.15 m)
        self.kerb_drho = 400           # KERB_DRHO (u16, 2 mm): largest d_rho of a kerb step (0.8 m; 0 = off)
        self.kerb_drho_min = 75        # KERB_DRHO_MIN (u16, 2 mm): smallest d_rho of a kerb step (0.15 m)
        # (BUG-25: v2.1 first shipped 75 / 250 / 50, which met the tuning rule's 0.992 dev ground-precision floor only
        #  after rounding to 4 decimals; 75 / 400 / 75 is the rule's choice on exact ratios)
        self.n_min = 8
        for k, v in kw.items():
            if not hasattr(self, k):
                raise KeyError(k)
            setattr(self, k, v)

    def regs(self):
        return dict(wrap_en=self.wrap_en, dbg_en=self.dbg_en, h_sensor=self.h_sensor, z_tol=self.z_tol,
                    z_max_gnd=self.z_max_gnd, tan_alpha_q10=self.tan_alpha_q10, a_left=self.a_left,
                    b_left=self.b_left, a_up=self.a_up, b_up=self.b_up, n_min=self.n_min, up_ring=self.up_ring,
                    kerb_h=self.kerb_h, kerb_drho=self.kerb_drho, kerb_drho_min=self.kerb_drho_min)


UP_THETA_DEG = 10.0     # theta of the per-ring up / wrap ROM (docs/spec_v2.md 5)


def up_psi_deg(rings=32, cols=1024, elev_deg=None, elev_min=-25.0, elev_max=15.0):
    """Exact angle between the beams of one ring in neighbouring azimuth columns:
    psi = arccos(cos^2(el) cos(d_az) + sin^2(el)) (unit vectors at elevation el, azimuths 0 and d_az)."""
    el = np.deg2rad(np.linspace(elev_min, elev_max, rings) if elev_deg is None else np.asarray(elev_deg, float))
    d = 2.0 * math.pi / cols
    return np.degrees(np.arccos(np.clip(np.cos(el) ** 2 * math.cos(d) + np.sin(el) ** 2, -1.0, 1.0)))


def aup_rom(rings=32, cols=1024, elev_deg=None):
    """Per-ring Q2.14 A constant of the up / wrap link test (theta = UP_THETA_DEG, exact psi per ring)."""
    return np.array([link_consts(UP_THETA_DEG, float(p))[0] for p in up_psi_deg(rings, cols, elev_deg)], np.int64)


def a_up_eff(cfg, aup_tab=None):
    """A used by the up / wrap test: per ring (ROM) if CTRL.UP_RING, else the A_UP register for every ring."""
    if cfg.up_ring:
        return np.asarray(aup_tab if aup_tab is not None else aup_rom(cfg.rings, cfg.cols), np.int64)
    return np.full(cfg.rings, int(cfg.a_up), np.int64)


# ------------------------------------------------------------------------------------------- front end
def fe_frame(words, cfg, ring_tab=None, az_tab=None, aup_tab=None):
    """words: (cols, rings) uint32 TDATA {intensity, range}. Returns dict of (cols, rings) int64 arrays:
    cls, obst, ll, lu, lw, xcm, ycm, zcm, plus r."""
    C, R = cfg.cols, cfg.rings
    w = np.asarray(words, dtype=np.int64).reshape(C, R)
    r = w & 0xFFFF
    cr, sr = ring_tab if ring_tab is not None else ring_rom(R)
    ca, sa = az_tab if az_tab is not None else az_rom(C)
    rho2 = (r * cr[None, :]) >> 15
    zs2 = (r * sr[None, :]) >> 15
    z2 = zs2 + cfg.h_sensor
    rhot = rho2 * cfg.tan_alpha_q10
    # ground segmentation: sequential along the rings of each column (vectorised over columns)
    cls = np.zeros((C, R), np.int64)
    seeded = np.zeros(C, bool)
    prho = np.zeros(C, np.int64)
    prt = np.zeros(C, np.int64)
    pz = np.zeros(C, np.int64)
    pkerb = np.zeros(C, bool)        # the last ground pixel was accepted by the kerb rule only (v2.1)
    for x in range(R):
        v = r[:, x] != 0
        seed_ok = np.abs(z2[:, x]) <= cfg.z_tol
        chain_ok = (rho2[:, x] > prho) & (np.abs(z2[:, x] - pz) * 1024 <= rhot[:, x] - prt) & (z2[:, x] <= cfg.z_max_gnd)
        # v2.1 kerb step: a small rise / drop (|d_z| <= KERB_H) over a short distance (0 < d_rho <= KERB_DRHO), not
        # directly after another kerb step (so the rule cannot climb a vertical face ring by ring)
        kerb_ok = ((rho2[:, x] > prho) & (rho2[:, x] - prho >= cfg.kerb_drho_min) & (rho2[:, x] - prho <= cfg.kerb_drho)
                   & (np.abs(z2[:, x] - pz) <= cfg.kerb_h) & (z2[:, x] <= cfg.z_max_gnd) & ~pkerb)
        kerb_only = kerb_ok & ~chain_ok
        chain_ok = chain_ok | kerb_ok
        gnd = v & np.where(seeded, chain_ok, seed_ok)
        cls[:, x] = np.where(~v, CLS_INVALID, np.where(gnd, CLS_GROUND, CLS_OBST))
        seeded_before = seeded
        seeded = seeded | gnd
        prho = np.where(gnd, rho2[:, x], prho)
        prt = np.where(gnd, rhot[:, x], prt)
        pz = np.where(gnd, z2[:, x], pz)
        pkerb = np.where(gnd, seeded_before & kerb_only, pkerb)
    obst = (cls == CLS_OBST).astype(np.int64)

    def test(r1, r2, a, b):
        mn, mx = np.minimum(r1, r2), np.maximum(r1, r2)
        return (mn * a > mx * b).astype(np.int64)

    ll = np.zeros((C, R), np.int64)
    lu = np.zeros((C, R), np.int64)
    lw = np.zeros((C, R), np.int64)
    ll[:, 1:] = obst[:, 1:] & obst[:, :-1] & test(r[:, 1:], r[:, :-1], cfg.a_left, cfg.b_left)
    au = a_up_eff(cfg, aup_tab)[None, :]            # per ring (v2.1, CTRL.UP_RING) or the A_UP register
    lu[1:, :] = obst[1:, :] & obst[:-1, :] & test(r[1:, :], r[:-1, :], au, cfg.b_up)
    if cfg.wrap_en and C > 1:
        lw[C - 1, :] = obst[C - 1, :] & obst[0, :] & test(r[C - 1, :], r[0, :], au[0], cfg.b_up)
    rho_cm = (rho2 * CM_PER_2MM_Q15) >> 15
    zcm = (z2 * CM_PER_2MM_Q15) >> 15
    xcm = (rho_cm * ca[:, None]) >> 15
    ycm = (rho_cm * sa[:, None]) >> 15
    return dict(r=r, cls=cls, obst=obst, ll=ll, lu=lu, lw=lw, xcm=xcm, ycm=ycm, zcm=zcm)


# ------------------------------------------------------------------------------------------- core
# feature record: [cnt, rmin, rmax, cmin, cmax, xmin, xmax, ymin, ymax, zmin, zmax, sx, sy, sz]
EMPTY = (0,) * 14


def merge(a, b):
    if a[0] == 0:
        return b
    if b[0] == 0:
        return a
    return (a[0] + b[0], min(a[1], b[1]), max(a[2], b[2]), min(a[3], b[3]), max(a[4], b[4]),
            min(a[5], b[5]), max(a[6], b[6]), min(a[7], b[7]), max(a[8], b[8]), min(a[9], b[9]), max(a[10], b[10]),
            a[11] + b[11], a[12] + b[12], a[13] + b[13])


def pix_rec(x, y, px, py, pz):
    return (1, x, x, y, y, px, px, py, py, pz, pz, px, py, pz)


def s32(v):
    return v & 0xFFFFFFFF


def obj_beats(rec):
    """8 x 32-bit beats of one object record (docs/spec_v2.md 1.1)."""
    cnt, rmin, rmax, cmin, cmax, xmn, xmx, ymn, ymx, zmn, zmx, sx, sy, sz = rec
    h16 = lambda a, b: ((a & 0xFFFF) << 16) | (b & 0xFFFF)
    return [((rmin & 0x3F) << 26) | ((rmax & 0x3F) << 20) | (min(cnt, 0xFFFFF)),
            h16(cmin, cmax), h16(xmn, xmx), h16(ymn, ymx), h16(zmn, zmx), s32(sx), s32(sy), s32(sz)]


def decode_obj(beats):
    sx16 = lambda v: v - 0x10000 if v & 0x8000 else v
    sx32 = lambda v: v - 0x100000000 if v & 0x80000000 else v
    b = beats
    return (b[0] & 0xFFFFF, (b[0] >> 26) & 0x3F, (b[0] >> 20) & 0x3F, b[1] >> 16, b[1] & 0xFFFF,
            sx16(b[2] >> 16), sx16(b[2] & 0xFFFF), sx16(b[3] >> 16), sx16(b[3] & 0xFFFF),
            sx16(b[4] >> 16), sx16(b[4] & 0xFFFF), sx32(b[5]), sx32(b[6]), sx32(b[7]))


class Core:
    """cca_link_core model. One instance per stream (frame_id persists across frames)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.frame_id = 0

    def _find(self, mt, r):
        root, d = r, 0
        while mt[root] != root:
            root = mt[root]
            d += 1
        if d >= 2:
            mt[r] = root            # first-hop compression
        return root, d + 3

    def frame(self, fe):
        cfg = self.cfg
        C, R, ML = cfg.cols, cfg.rings, cfg.max_labels
        obst, ll, lu, lw = fe["obst"], fe["ll"], fe["lu"], fe["lw"]
        xc, yc, zc, cls = fe["xcm"], fe["ycm"], fe["zcm"], fe["cls"]
        mt = [0] * ML
        ft = [EMPTY] * ML
        lb = [0] * R
        lb0 = [0] * R
        wb = [0] * R
        n_alloc = 0
        cache_raw, cache_root = 0, 0
        labels = np.zeros((C, R), np.int64)
        unions = dropped = n_obst = 0
        stall = 0
        first = True
        overflow = 0
        for y in range(C):
            D = 0
            run = None
            for x in range(R):
                o = int(obst[y, x])
                raw_u = lb[x] if (y > 0 and lu[y, x]) else 0
                # find before the accept (peek), counted as stall unless before the first accept
                if o and raw_u != 0 and raw_u != cache_raw:
                    root, cyc = self._find(mt, raw_u)
                    cache_raw, cache_root = raw_u, root
                    if not first:
                        stall += cyc
                last_pix = (y == C - 1 and x == R - 1)
                first = False
                l_left = D if (x > 0 and ll[y, x]) else 0
                l_up = cache_root if raw_u != 0 else 0
                post = 0
                flush_old = None
                if not o:
                    lf = 0
                elif l_left and l_up and l_left != l_up:
                    lo, hi = min(l_left, l_up), max(l_left, l_up)
                    mt[hi] = lo
                    ft[lo] = merge(ft[lo], ft[hi])
                    unions += 1
                    post += 4
                    lf = lo
                    cache_root = lo
                elif l_left:
                    lf = l_left
                elif l_up:
                    lf = l_up
                elif n_alloc < ML - 1:
                    n_alloc += 1
                    lf = n_alloc
                    mt[lf] = lf
                    ft[lf] = EMPTY
                else:
                    lf = 0
                    overflow = 1
                if o:
                    n_obst += 1
                    if lf == 0:
                        dropped += 1
                prec = pix_rec(x, y, int(xc[y, x]), int(yc[y, x]), int(zc[y, x])) if lf else None
                cont = lf != 0 and l_left != 0
                if run is not None and not cont:
                    flush_old = (D, run)          # D unchanged: no union without a left link
                    run = None
                if lf:
                    run = merge(run, prec) if run is not None else prec
                if flush_old is not None:
                    ft[flush_old[0]] = merge(ft[flush_old[0]], flush_old[1])
                    post += 3
                lb[x] = lf
                if y == 0:
                    lb0[x] = lf
                if y == C - 1:
                    wb[x] = int(lw[y, x])
                labels[y, x] = lf
                D = lf
                if x == R - 1:
                    if run is not None:
                        ft[lf] = merge(ft[lf], run)
                        post += 3
                        run = None
                    if not last_pix:
                        post += 1                 # S_ROW
                if not last_pix:
                    stall += post
        # ---------------------------------------------------------------- EOF: azimuth-wrap merge pass
        wrap_unions = 0
        for x in range(R):
            a, b = lb0[x], lb[x]
            if wb[x] and a and b:
                ra, _ = self._find(mt, a)
                rb, _ = self._find(mt, b)
                if ra != rb:
                    lo, hi = min(ra, rb), max(ra, rb)
                    mt[hi] = lo
                    ft[lo] = merge(ft[lo], ft[hi])
                    unions += 1
                    wrap_unions += 1
        dump = [(l, mt[l]) for l in range(1, n_alloc + 1)]
        objs, n_filt, filt_pts = [], 0, 0
        for l in range(1, n_alloc + 1):
            if mt[l] == l:
                if ft[l][0] >= cfg.n_min:
                    objs.append(ft[l])
                else:
                    n_filt += 1
                    filt_pts += ft[l][0]
        footer = [(0xEF << 24) | ((self.frame_id & 0xFF) << 16) | min(len(objs), 0xFFFF),
                  (min(n_filt, 0xFFFF) << 16) | n_alloc, n_obst, filt_pts, dropped,
                  (min(wrap_unions, 0xFFFF) << 16) | overflow, unions, stall & 0xFFFFFFFF]
        self.frame_id += 1
        return dict(labels=labels, dump=dump, objs=objs, footer=footer, n_alloc=n_alloc, stall=stall,
                    overflow=overflow, dropped=dropped, n_obst=n_obst, filt_pts=filt_pts, n_filt=n_filt,
                    unions=unions, wrap_unions=wrap_unions, cls=cls)


def dbg_beats(fe, res, dbg_en=1):
    """Expected m_axis_dbg beats (data, last) of one frame (docs/spec_v2.md 1.1)."""
    if not dbg_en:
        return []
    out = []
    C, R = res["labels"].shape
    cls, ll, lu, lw, lab = fe["cls"], fe["ll"], fe["lu"], fe["lw"], res["labels"]
    for y in range(C):
        for x in range(R):
            out.append(((1 << 30) | (int(cls[y, x]) << 28) | (int(ll[y, x]) << 27) | (int(lu[y, x]) << 26)
                        | (int(lw[y, x]) << 25) | int(lab[y, x]), 0))
    for l, p in res["dump"]:
        out.append(((2 << 30) | ((l & 0x3FFF) << 16) | p, 0))
    out.append(((3 << 30) | res["n_alloc"], 1))
    return out


def obj_stream(res):
    """Expected m_axis_obj beats (data, last, user) of one frame."""
    out = []
    for rec in res["objs"]:
        bs = obj_beats(rec)
        out += [(b, int(i == 7), 0) for i, b in enumerate(bs)]
    out += [(b, int(i == 7), 1) for i, b in enumerate(res["footer"])]
    return out


def run_frame(words, cfg, core=None):
    fe = fe_frame(words, cfg)
    core = core or Core(cfg)
    res = core.frame(fe)
    return fe, res


def resolve(labels, dump):
    """Resolve provisional labels with a dumped parent table (pointer chase)."""
    par = {0: 0}
    par.update(dict(dump))

    def root(l):
        while par[l] != l:
            l = par[l]
        return l
    cache = {}
    out = np.zeros_like(labels)
    for idx, l in np.ndenumerate(labels):
        if l:
            if l not in cache:
                cache[l] = root(int(l))
            out[idx] = cache[l]
    return out


def write_roms(path_dir, rings=32, cols=1024, elev_deg=None):
    """Generate the SystemVerilog ROM modules rimg_ring_rom.sv (case ROM) and rimg_az_rom.sv (initialised
    registered-read ROM -> EBR) for one sensor configuration into path_dir (rtl/v2/rom_<R>x<C>/)."""
    import os
    os.makedirs(path_dir, exist_ok=True)
    cr, sr = ring_rom(rings, elev_deg=elev_deg)
    ca, sa = az_rom(cols)
    rb = max(1, (rings - 1).bit_length())
    cb = max(1, (cols - 1).bit_length())
    m = [f"// Generated by golden/rimg_model.py write_roms(): per-ring Q1.15 cos/sin ROM, {rings} rings",
         f"// elevation {'linspace(-25, 15)' if elev_deg is None else 'table'} deg. DO NOT EDIT.",
         f"module rimg_ring_rom (input logic [{rb - 1}:0] a, output logic signed [15:0] c, output logic signed [15:0] s);",
         "    always_comb begin", "        case (a)"]
    for i in range(rings):
        m.append(f"            {rb}'d{i}: begin c = 16'sd{cr[i]}; s = {'-' if sr[i] < 0 else ''}16'sd{abs(sr[i])}; end")
    if rings == 1 << rb:
        m += ["            /* verilator coverage_off */", "            default: begin c = 16'sd0; s = 16'sd0; end   // unreachable: all codes listed",
              "            /* verilator coverage_on */"]
    else:
        m += ["            default: begin c = 16'sd0; s = 16'sd0; end"]
    m += ["        endcase", "    end", "endmodule", ""]
    open(os.path.join(path_dir, "rimg_ring_rom.sv"), "w").write("\n".join(m))
    a = [f"// Generated by golden/rimg_model.py write_roms(): per-azimuth Q1.15 cos/sin ROM, {cols} entries.",
         "// Registered read (EBR) with clock enable. DO NOT EDIT.",
         f"module rimg_az_rom (input logic clk, input logic ce, input logic [{cb - 1}:0] a,",
         "                    output logic signed [15:0] c, output logic signed [15:0] s);",
         f"    logic [31:0] rom [0:{cols - 1}];", "    initial begin"]
    for j in range(cols):
        a.append(f"        rom[{j}] = 32'h{(int(ca[j]) & 0xFFFF):04x}{(int(sa[j]) & 0xFFFF):04x};")
    a += ["    end", "    always_ff @(posedge clk) if (ce) begin", f"        c <= rom[a][31:16];",
          f"        s <= rom[a][15:0];", "    end", "endmodule", ""]
    open(os.path.join(path_dir, "rimg_az_rom.sv"), "w").write("\n".join(a))
    au = aup_rom(rings, cols, elev_deg=elev_deg)
    psi = up_psi_deg(rings, cols, elev_deg=elev_deg)
    u = [f"// Generated by golden/rimg_model.py write_roms(): per-ring Q2.14 A constant of the up / wrap link test,",
         f"// theta = {UP_THETA_DEG} deg, psi = arccos(cos^2(el) cos(360/{cols} deg) + sin^2(el)) per ring. DO NOT EDIT.",
         f"module rimg_aup_rom (input logic [{rb - 1}:0] a, output logic [15:0] q);",
         "    always_comb begin", "        case (a)"]
    for i in range(rings):
        u.append(f"            {rb}'d{i}: q = 16'd{int(au[i])};   // psi {psi[i]:.6f} deg")
    if rings == 1 << rb:
        u += ["            /* verilator coverage_off */", "            default: q = 16'd0;   // unreachable: all codes listed",
              "            /* verilator coverage_on */"]
    else:
        u += ["            default: q = 16'd0;"]
    u += ["        endcase", "    end", "endmodule", ""]
    open(os.path.join(path_dir, "rimg_aup_rom.sv"), "w").write("\n".join(u))


if __name__ == "__main__":
    import sys
    import time
    sys.path.insert(0, ".")
    if len(sys.argv) > 1 and sys.argv[1] == "--roms":
        write_roms("rtl/v2/rom_32x1024", 32, 1024)
        sys.exit(0)
    from golden.lidar_sim import scan, to_stream
    cfg = Cfg()
    core = Core(cfg)
    for s in range(3):
        sc, fr = scan(s)
        t = time.time()
        fe, res = run_frame(to_stream(fr["range_q"], fr["intensity"]), cfg, core)
        print(f"seed {s}: alloc {res['n_alloc']} objs {len(res['objs'])} filt {res['n_filt']} unions {res['unions']} "
              f"wrap {res['wrap_unions']} stall {res['stall']} obst {res['n_obst']} {time.time() - t:.2f}s")
