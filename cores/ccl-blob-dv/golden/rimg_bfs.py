"""Independent golden for the v2.0 pipeline: breadth-first search over the link graph.

Shares NO code with golden/rimg_model.py or the RTL, and uses no union-find: it re-implements the fixed-point
front-end specification (docs/spec_v2.md 3-5) in plain Python integers (floor division instead of shifts,
per-column loops instead of vectorised updates, its own trig tables), builds the 4-neighbour link graph
(left = previous ring, up = previous azimuth column, wrap = last column <-> column 0), labels components by
BFS (collections.deque) and computes the 3D feature records directly from each component's pixel list.

Input: range image in stream order, words[col][ring] (TDATA {intensity, range}), and a register dict.
"""
import math
from collections import deque


def _tab(n, f):
    out = []
    for i in range(n):
        v = int(round(f(i) * 32768.0))
        out.append(max(-32768, min(32767, v)))
    return out


def tables(rings, cols, elev_deg=None):
    if elev_deg is None:
        elev = [-25.0 + 40.0 * i / (rings - 1) for i in range(rings)] if rings > 1 else [-25.0]
    else:
        elev = list(elev_deg)
    rc = _tab(rings, lambda i: math.cos(math.radians(elev[i])))
    rs = _tab(rings, lambda i: math.sin(math.radians(elev[i])))
    ac = _tab(cols, lambda j: math.cos(2.0 * math.pi * j / cols))
    as_ = _tab(cols, lambda j: math.sin(2.0 * math.pi * j / cols))
    return rc, rs, ac, as_


def up_constants(rings, cols, elev_deg=None, theta_deg=10.0):
    """Per-ring Q2.14 A of the up / wrap test (CTRL.UP_RING, docs/spec_v2.md 5), derived here independently: the
    exact angle between the two beams of a ring in neighbouring columns is taken from the dot product of their
    3D unit vectors (azimuth 0 and 360/cols deg), then A = round(2^14 (sin psi + tan theta cos psi))."""
    if elev_deg is None:
        elev = [-25.0 + 40.0 * i / (rings - 1) for i in range(rings)] if rings > 1 else [-25.0]
    else:
        elev = list(elev_deg)
    out = []
    d = 2.0 * math.pi / cols
    t = math.tan(math.radians(theta_deg))
    for e in elev:
        el = math.radians(e)
        v0 = (math.cos(el), 0.0, math.sin(el))
        v1 = (math.cos(el) * math.cos(d), math.cos(el) * math.sin(d), math.sin(el))
        dot = max(-1.0, min(1.0, sum(p * q for p, q in zip(v0, v1))))
        psi = math.acos(dot)
        out.append(int(min(65535, max(0, round((math.sin(psi) + t * math.cos(psi)) * 16384)))))
    return out


def classify_and_link(words, rings, cols, reg, elev_deg=None):
    """Returns (cls, links, xyz): cls[c][r] in {0 invalid, 1 ground, 2 obstacle}; links = set of undirected
    edges ((c1, r1), (c2, r2)) between obstacle pixels; xyz[c][r] = (x_cm, y_cm, z_cm)."""
    rc, rs, ac, as_ = tables(rings, cols, elev_deg)
    rng = [[words[c][r] & 0xFFFF for r in range(rings)] for c in range(cols)]
    cls = [[0] * rings for _ in range(cols)]
    xyz = [[None] * rings for _ in range(cols)]
    for c in range(cols):
        have = False
        g_rho = g_z = 0
        g_by_kerb = False            # the stored ground pixel was accepted by the kerb rule alone
        for r in range(rings):
            d = rng[c][r]
            rho = (d * rc[r]) // 32768
            z = (d * rs[r]) // 32768 + reg["h_sensor"]
            rho_cm = (rho * 6554) // 32768
            xyz[c][r] = ((rho_cm * ac[c]) // 32768, (rho_cm * as_[c]) // 32768, (z * 6554) // 32768)
            if d == 0:
                continue
            by_kerb = False
            if not have:
                ground = -reg["z_tol"] <= z <= reg["z_tol"]
            else:
                drho = rho - g_rho
                ground = drho > 0 and abs(z - g_z) * 1024 <= drho * reg["tan_alpha_q10"] and z <= reg["z_max_gnd"]
                # v2.1 kerb step (docs/spec_v2.md 4): short rise or drop of at most KERB_H over at most KERB_DRHO,
                # never directly after another kerb step
                if not ground and not g_by_kerb and 0 < drho and reg.get("kerb_drho_min", 0) <= drho <= reg.get("kerb_drho", 0) \
                        and abs(z - g_z) <= reg.get("kerb_h", 0) and z <= reg["z_max_gnd"]:
                    ground = by_kerb = True
            if ground:
                have, g_rho, g_z, g_by_kerb = True, rho, z, by_kerb
                cls[c][r] = 1
            else:
                cls[c][r] = 2

    def keep(d1, d2, a, b):
        lo, hi = (d1, d2) if d1 < d2 else (d2, d1)
        return lo * a > hi * b

    au = up_constants(rings, cols, elev_deg) if reg.get("up_ring", 0) else [reg["a_up"]] * rings
    links = set()
    for c in range(cols):
        for r in range(rings):
            if cls[c][r] != 2:
                continue
            if r > 0 and cls[c][r - 1] == 2 and keep(rng[c][r], rng[c][r - 1], reg["a_left"], reg["b_left"]):
                links.add(((c, r - 1), (c, r)))
            if c > 0 and cls[c - 1][r] == 2 and keep(rng[c][r], rng[c - 1][r], au[r], reg["b_up"]):
                links.add(((c - 1, r), (c, r)))
    if reg["wrap_en"] and cols > 1:
        for r in range(rings):
            if cls[cols - 1][r] == 2 and cls[0][r] == 2 and keep(rng[cols - 1][r], rng[0][r], au[r], reg["b_up"]):
                links.add(((0, r), (cols - 1, r)))
    return cls, links, xyz


def components(cls, links, rings, cols):
    """BFS labelling of obstacle pixels. Returns comp[c][r] (0 = not obstacle, else 1..n in discovery order)
    and the list of pixel lists."""
    adj = {}
    for a, b in links:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    comp = [[0] * rings for _ in range(cols)]
    groups = []
    for c in range(cols):
        for r in range(rings):
            if cls[c][r] != 2 or comp[c][r]:
                continue
            k = len(groups) + 1
            comp[c][r] = k
            q = deque([(c, r)])
            pix = []
            while q:
                p = q.popleft()
                pix.append(p)
                for nb in adj.get(p, ()):
                    if not comp[nb[0]][nb[1]]:
                        comp[nb[0]][nb[1]] = k
                        q.append(nb)
            groups.append(pix)
    return comp, groups


def record(pix, xyz):
    xs = [xyz[c][r][0] for c, r in pix]
    ys = [xyz[c][r][1] for c, r in pix]
    zs = [xyz[c][r][2] for c, r in pix]
    rings = [r for _, r in pix]
    cols = [c for c, _ in pix]
    return (len(pix), min(rings), max(rings), min(cols), max(cols), min(xs), max(xs), min(ys), max(ys),
            min(zs), max(zs), sum(xs), sum(ys), sum(zs))


def golden(words, rings, cols, reg, elev_deg=None):
    """Full golden result: cls, comp, groups, objects (records with count >= n_min, sorted by
    (min col, min ring, rest)), filtered (count, points), obstacle count."""
    cls, links, xyz = classify_and_link(words, rings, cols, reg, elev_deg)
    comp, groups = components(cls, links, rings, cols)
    recs = [record(g, xyz) for g in groups]
    objs = sorted([t for t in recs if t[0] >= reg["n_min"]], key=lambda t: (t[3], t[1]) + t)
    filt = [t for t in recs if t[0] < reg["n_min"]]
    return dict(cls=cls, links=links, comp=comp, groups=groups, objs=objs, n_filt=len(filt),
                filt_pts=sum(t[0] for t in filt), n_obst=sum(row.count(2) for row in cls), xyz=xyz)


def same_partition(labels_a, labels_b):
    """True iff two labelings (0 = unlabeled) induce the same partition of the same pixel set."""
    fwd, bwd = {}, {}
    for la, lb in zip(labels_a, labels_b):
        if (la == 0) != (lb == 0):
            return False
        if la == 0:
            continue
        if fwd.setdefault(la, lb) != lb or bwd.setdefault(lb, la) != la:
            return False
    return True


# ------------------------------------------------------------------ RTL output decoding (independent of the model)
def decode_record(words):
    """One 8-word object record (docs/spec_v2.md 1.1) -> the tuple layout of record(): (count, ring min, ring max,
    col min, col max, x min, x max, y min, y max, z min, z max, sum x, sum y, sum z). Written from the spec table,
    not from golden/rimg_model.py."""
    def s16(v):
        v &= 0xFFFF
        return v - 65536 if v >= 32768 else v

    def s32(v):
        v &= 0xFFFFFFFF
        return v - 4294967296 if v >= 2147483648 else v
    w0, w1, w2, w3, w4, w5, w6, w7 = words
    return (w0 % (1 << 20), (w0 >> 26) % 64, (w0 >> 20) % 64, w1 >> 16, w1 % 65536, s16(w2 >> 16), s16(w2),
            s16(w3 >> 16), s16(w3), s16(w4 >> 16), s16(w4), s32(w5), s32(w6), s32(w7))


def resolve_dump(labels, dump):
    """Final label of every pixel from its provisional label and the dumped parent table [(label, parent)]
    (pointer chase until a label is its own parent; 0 stays 0). labels: flat list. A parent pointer that
    leaves the dumped table or a cycle raises ValueError."""
    parent = {}
    for lab, par in dump:
        parent[lab] = par
    final = {}
    out = []
    for lab in labels:
        if lab == 0:
            out.append(0)
            continue
        if lab not in final:
            seen, cur = [], lab
            while True:
                if cur not in parent:
                    raise ValueError(f"label {cur} not in the dumped parent table")
                if parent[cur] == cur:
                    break
                if cur in seen:
                    raise ValueError("cycle in the dumped parent table")
                seen.append(cur)
                cur = parent[cur]
            final[lab] = cur
        out.append(final[lab])
    return out


def refines(labels_a, labels_b):
    """True iff every class of labeling a (non-zero labels only) lies inside one class of labeling b."""
    m = {}
    for la, lb in zip(labels_a, labels_b):
        if la and m.setdefault(la, lb) != lb:
            return False
    return True
