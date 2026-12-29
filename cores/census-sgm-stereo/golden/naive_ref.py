"""Independent naive per-pixel reference using plain Python ints (no NumPy maths).

Written separately from sgm_ref.py so that the vectorized golden and this loop
cannot share an indexing bug. Used only on small frames.
"""


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def naive_sgm(left, right, D, P1, P2, paths=4, median=False, invalidate_left=True,
              lr_thr=None, uniq=0, subpix=False, census_radius=2):
    h = len(left)
    w = len(left[0])
    L = [[int(v) for v in row] for row in left]
    R = [[int(v) for v in row] for row in right]

    def census(img, y, x):
        c = img[y][x]
        code = 0
        rr = census_radius
        for dy in range(-rr, rr + 1):
            for dx in range(-rr, rr + 1):
                if dy == 0 and dx == 0:
                    continue
                n = img[_clamp(y + dy, 0, h - 1)][_clamp(x + dx, 0, w - 1)]
                code = (code << 1) | (1 if n < c else 0)
        return code

    cl = [[census(L, y, x) for x in range(w)] for y in range(h)]
    cr = [[census(R, y, x) for x in range(w)] for y in range(h)]

    def cost(y, x, d):
        if x < d:
            return 24
        pc = bin(cl[y][x] ^ cr[y][x - d]).count("1")
        return pc if census_radius == 2 else pc // 2

    dirs = {"H": (-1, 0), "TL": (-1, -1), "T": (0, -1), "TR": (1, -1)}
    use = ["H", "TL", "T", "TR"] if paths == 4 else ["TL", "T", "TR"]
    S = [[[0] * D for _ in range(w)] for _ in range(h)]
    for name in use:
        dx, dy = dirs[name]
        Lr = {}
        for y in range(h):              # raster order respects all 4 dependencies
            for x in range(w):
                qx, qy = x + dx, y + dy
                if not (0 <= qx < w and 0 <= qy < h):
                    vec = [cost(y, x, d) for d in range(D)]
                else:
                    q = Lr[(qy, qx)]
                    m = min(q)
                    vec = []
                    for d in range(D):
                        cands = [q[d], m + P2]
                        if d > 0:
                            cands.append(q[d - 1] + P1)
                        if d < D - 1:
                            cands.append(q[d + 1] + P1)
                        vec.append(cost(y, x, d) + min(cands) - m)
                Lr[(y, x)] = vec
                for d in range(D):
                    S[y][x][d] += vec[d]
    disp = [[0] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            best, bd = None, 0
            for d in range(D):
                if best is None or S[y][x][d] < best:   # strict: lowest d wins ties
                    best, bd = S[y][x][d], d
            disp[y][x] = bd
    raw = [row[:] for row in disp]
    bad = [[False] * w for _ in range(h)]
    if lr_thr is not None:
        for y in range(h):
            dR = []
            for xr in range(w):
                best, bd = None, 0
                for d in range(D):
                    if xr + d < w and (best is None or S[y][xr + d][d] < best):
                        best, bd = S[y][xr + d][d], d
                dR.append(bd)
            for x in range(w):
                xr = x - raw[y][x]
                if xr < 0 or abs(raw[y][x] - dR[xr]) > lr_thr:
                    bad[y][x] = True
    if uniq > 0:
        for y in range(h):
            for x in range(w):
                b = raw[y][x]
                s1 = S[y][x][b]
                for d in range(D):
                    if abs(d - b) > 1 and S[y][x][d] * (100 - uniq) < s1 * 100:
                        bad[y][x] = True
                        break
    if subpix:
        for y in range(h):
            for x in range(w):
                b = raw[y][x]
                off = 0
                if 0 < b < D - 1:
                    a_, c_, b_ = S[y][x][b - 1], S[y][x][b], S[y][x][b + 1]
                    den = 2 * (a_ + b_ - 2 * c_)
                    if den > 0:
                        off = (32 * (a_ - b_) + den) // (2 * den)   # Python // is floor
                disp[y][x] = b * 16 + off
    if median:
        md = [[0] * w for _ in range(h)]
        for y in range(h):
            for x in range(w):
                vals = sorted(disp[_clamp(y + a, 0, h - 1)][_clamp(x + b, 0, w - 1)]
                              for a in (-1, 0, 1) for b in (-1, 0, 1))
                md[y][x] = vals[4]
        disp = md
    inv = 0xFFFF if subpix else 0xFF
    for y in range(h):
        for x in range(w):
            if bad[y][x]:
                disp[y][x] = inv
    if invalidate_left:
        for y in range(h):
            for x in range(min(D, w)):
                disp[y][x] = inv
    return disp
