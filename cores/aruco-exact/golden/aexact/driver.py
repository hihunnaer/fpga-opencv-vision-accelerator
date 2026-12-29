"""CPU driver: m_axis_cand candidate list -> (corners, ids, rejectedImgPoints)
identical to cv2.aruco.ArucoDetector(dictionary, DetectorParameters()).detectMarkers(img).

Port of aruco_detector.cpp (OpenCV 5.1.0): _reorderCandidatesCorners,
filterTooCloseCandidates (grouping, border test, closeContours, hierarchy),
identifyCandidates (depth order + parent skipping), _identifyOneCandidate,
_extractCellPixelRatio, _getBorderErrors, Dictionary::identify (CellBitMasks).

Float32 arithmetic is reproduced with numpy float32 scalars in the same operation
order as the C++ code. Three library primitives are taken from OpenCV itself
because they are CPU-side numeric kernels whose exact floating-point
implementation we do not re-derive: getPerspectiveTransform, warpPerspective
(INTER_NEAREST) and threshold(OTSU)/meanStdDev; plus pointPolygonTest.
"""
import numpy as np
import cv2

f32 = np.float32


class DictInfo:
    def __init__(self, dictionary):
        self.d = dictionary
        self.n = dictionary.markerSize
        self.max_corr = dictionary.maxCorrectionBits
        nm = dictionary.bytesList.shape[0]
        n = self.n
        bits = []
        for i in range(nm):
            img = cv2.aruco.generateImageMarker(dictionary, i, n + 2, borderBits=1)
            b = (img[1:-1, 1:-1] > 0).astype(np.uint8)
            rots = [b,
                    np.array([[b[c, n - 1 - r] for c in range(n)] for r in range(n)]),
                    b[::-1, ::-1],
                    np.array([[b[n - 1 - c, r] for c in range(n)] for r in range(n)])]
            bits.append(np.stack(rots).reshape(4, -1).astype(bool))
        self.bits = np.stack(bits)        # (nm, 4, n*n)


class DetectorCfg:
    """Subset of DetectorParameters() used by the default pipeline."""
    minDistanceToBorder = 3
    minMarkerDistanceRate = 0.125     # double
    minGroupDistance = f32(0.21)      # float
    markerBorderBits = 1
    perspectiveRemovePixelPerCell = 4
    perspectiveRemoveIgnoredMarginPerCell = 0.13
    maxErroneousBitsInBorderRate = 0.35
    minOtsuStdDev = 5.0
    errorCorrectionRate = 0.6
    validBitIdThreshold = f32(0.49)   # float


def _sqrt_norm(a, b):
    dx = f32(a[0]) - f32(b[0])
    dy = f32(a[1]) - f32(b[1])
    return np.sqrt(f32(dx * dx + dy * dy))


def _perimeter(c):
    p = f32(0)
    for i in range(4):
        p = f32(p + _sqrt_norm(c[i], c[(i + 1) % 4]))
    return p


def _avg_dist(m1, m2):
    best = f32(np.finfo(np.float32).max)
    for fc in range(4):
        d = f32(0)
        for c in range(4):
            mc = (c + fc) % 4
            dx = f32(m1[mc][0] - m2[c][0])
            dy = f32(m1[mc][1] - m2[c][1])
            d = f32(d + f32(dx * dx + dy * dy))
        d = f32(d / f32(4))
        best = min(best, d)
    return np.sqrt(f32(best))


def _module_size(c, marker_size, border_bits):
    s = f32(0)
    for i in range(4):
        s = f32(s + _sqrt_norm(c[i], c[(i + 1) % 4]))
    nmod = marker_size + border_bits * 2
    return f32(s / f32(f32(4) * f32(nmod)))


def _in_polygon(inner, outer):
    poly = np.array(outer, np.float32).reshape(-1, 1, 2)
    return all(cv2.pointPolygonTest(poly, (float(p[0]), float(p[1])), False) >= 0 for p in inner)


def extract_cell_ratio(gray, corners, n, P):
    cell = P.perspectiveRemovePixelPerCell
    nb = n + 2 * P.markerBorderBits
    margin = int(P.perspectiveRemoveIgnoredMarginPerCell * cell)
    S = nb * cell
    dst = np.array([[0, 0], [S - 1, 0], [S - 1, S - 1], [0, S - 1]], np.float32)
    M = cv2.getPerspectiveTransform(np.array(corners, np.float32), dst)
    img = cv2.warpPerspective(gray, M, (S, S), flags=cv2.INTER_NEAREST)
    inner = img[cell // 2:S - cell // 2, cell // 2:S - cell // 2]
    mean, std = cv2.meanStdDev(inner)
    if std[0, 0] < P.minOtsuStdDev:
        return np.full((nb, nb), f32(1.0) if mean[0, 0] > 127 else f32(0.0), np.float32), img
    _, b = cv2.threshold(img, 125, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    r = np.zeros((nb, nb), np.float32)
    side = cell - 2 * margin
    for y in range(nb):
        for x in range(nb):
            sq = b[y * cell + margin:y * cell + margin + side, x * cell + margin:x * cell + margin + side]
            r[y, x] = f32(np.count_nonzero(sq)) / f32(sq.size)
    return r, img


def identify_one(gray, corners, di: DictInfo, P):
    n = di.n
    ratio, _ = extract_cell_ratio(gray, corners, n, P)
    max_border = int(n * n * P.maxErroneousBitsInBorderRate)
    thr = P.validBitIdThreshold
    inv = f32(f32(1) - thr)
    nb = n + 2
    border = np.ones((nb, nb), bool)
    border[1:-1, 1:-1] = False
    berr = int(np.count_nonzero(ratio[border] > thr))
    if berr > max_border:
        return None
    inner = ratio[1:-1, 1:-1].reshape(-1)
    not0 = inner > thr
    not1 = inner < inv
    maxc = int(float(di.max_corr) * P.errorCorrectionRate)
    # errors: (bit==0 & not0) | (bit==1 & not1)
    for m in range(di.bits.shape[0]):
        best, rot = n * n + 1, -1
        for r in range(4):
            bm = di.bits[m, r]
            h = int(np.count_nonzero(np.where(bm, not1, not0)))
            if h < best:
                best, rot = h, r
                if h == 0:
                    break
        if best <= maxc:
            return m, rot
    return None


def detect_from_candidates(gray, cands_per_window, di: DictInfo, P=DetectorCfg):
    """cands_per_window: list (per window, in window order) of lists of 4-corner quads
    in *discovery* order (as streamed by the FPGA). Returns (corners, ids, rejected)
    in the same container format as cv2.aruco.ArucoDetector.detectMarkers."""
    H, W = gray.shape
    cands = []
    for lst in cands_per_window:
        for q in reversed(lst):                       # OpenCV order = reverse discovery
            c = [[f32(x), f32(y)] for x, y in q]
            dx1 = float(c[1][0]) - float(c[0][0]); dy1 = float(c[1][1]) - float(c[0][1])
            dx2 = float(c[2][0]) - float(c[0][0]); dy2 = float(c[2][1]) - float(c[0][1])
            if dx1 * dy2 - dy1 * dx2 < 0.0:
                c[1], c[3] = c[3], c[1]
            cands.append(c)
    # filterTooCloseCandidates
    tree = [dict(corners=c, perimeter=_perimeter(c), parent=-1, depth=0, close=[]) for c in cands]
    order = sorted(range(len(tree)), key=lambda i: -float(tree[i]["perimeter"]))   # stable
    tree = [tree[i] for i in order]
    N = len(tree)
    gid = [-1] * N
    groups = []
    sel = [True] * N
    rate = f32(P.minMarkerDistanceRate)
    for i in range(N):
        for j in range(i + 1, N):
            md = _avg_dist(tree[i]["corners"], tree[j]["corners"])
            if md < f32(tree[j]["perimeter"] * rate):
                sel[i] = sel[j] = False
                if gid[i] < 0 and gid[j] < 0:
                    gid[i] = gid[j] = len(groups)
                    groups.append([i, j])
                elif gid[i] > -1 and gid[j] == -1:
                    gid[j] = gid[i]
                    groups[gid[i]].append(j)
                elif gid[j] > -1 and gid[i] == -1:
                    gid[i] = gid[j]
                    groups[gid[j]].append(i)
        if sel[i]:
            sel[i] = False
            gid[i] = len(groups)
            groups.append([i])
    bd = P.minDistanceToBorder
    for g in groups:
        g.sort()
        cur = g[0]
        if any(x < bd or y < bd or x > W - 1 - bd or y > H - 1 - bd for x, y in tree[cur]["corners"]):
            continue
        sel[cur] = True
        for idx in g[1:]:
            dist = _avg_dist(tree[idx]["corners"], tree[cur]["corners"])
            ms = _module_size(tree[idx]["corners"], di.n, P.markerBorderBits)
            if dist > f32(P.minGroupDistance * ms):
                cur = idx
                tree[g[0]]["close"].append(tree[idx]["corners"])
    S = [tree[i] for i in range(N) if sel[i]]
    for i in range(len(S) - 1, -1, -1):
        for j in range(i - 1, -1, -1):
            if _in_polygon(S[i]["corners"], S[j]["corners"]):
                S[i]["parent"] = j
                S[j]["depth"] = max(S[j]["depth"], S[i]["depth"] + 1)
                break
    # identifyCandidates
    n = len(S)
    valid = [False] * n
    ids = [-1] * n
    rots = [0] * n
    was = [False] * n
    maxd = max([s["depth"] for s in S], default=0)
    depths = [[] for _ in range(maxd + 1)]
    for i, s in enumerate(S):
        depths[s["depth"]].append(i)
    depth = 0
    counter = 0
    while counter < n:
        for v in depths[depth]:
            was[v] = True
            r = identify_one(gray, S[v]["corners"], di, P)
            if r is None:
                for cc in S[v]["close"]:
                    r = identify_one(gray, cc, di, P)
                    if r is not None:
                        S[v]["corners"] = cc
                        break
            if r is not None:
                valid[v] = True
                ids[v], rots[v] = r
        for v in depths[depth]:
            if valid[v]:
                p = S[v]["parent"]
                while p != -1:
                    if not was[p]:
                        was[p] = True
                        counter += 1
                    p = S[p]["parent"]
            counter += 1
        depth += 1
    corners, out_ids, rejected = [], [], []
    for i in range(n):
        c = np.array(S[i]["corners"], np.float32)
        if valid[i]:
            r = rots[i]
            c = np.array([c[(k + 4 - r) % 4] for k in range(4)], np.float32)
            corners.append(c.reshape(1, 4, 2))
            out_ids.append(ids[i])
        else:
            rejected.append(c.reshape(1, 4, 2))
    ids_arr = np.array(out_ids, np.int32).reshape(-1, 1) if out_ids else None
    return tuple(corners), ids_arr, tuple(rejected)


def same_as_opencv(mine, ref):
    """Bit-exact comparison of two detectMarkers outputs. Returns (ok, message)."""
    (c1, i1, r1), (c2, i2, r2) = mine, ref
    if (i1 is None) != (i2 is None):
        if not ((i1 is None or len(i1) == 0) and (i2 is None or len(i2) == 0)):
            return False, "ids presence"
    if i1 is not None and i2 is not None and len(i1) and len(i2):
        if not np.array_equal(np.asarray(i1).reshape(-1), np.asarray(i2).reshape(-1)):
            return False, "ids differ"
    if len(c1) != len(c2):
        return False, "n corners %d vs %d" % (len(c1), len(c2))
    for a, b in zip(c1, c2):
        if np.asarray(a, np.float32).tobytes() != np.asarray(b, np.float32).reshape(1, 4, 2).tobytes():
            return False, "corner bits"
    if len(r1) != len(r2):
        return False, "n rejected %d vs %d" % (len(r1), len(r2))
    for a, b in zip(r1, r2):
        if np.asarray(a, np.float32).tobytes() != np.asarray(b, np.float32).reshape(1, 4, 2).tobytes():
            return False, "rejected bits"
    return True, "ok"
