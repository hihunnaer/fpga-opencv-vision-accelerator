"""Render a union-find merge animation from an RTL trace (Verilator VCD of cca_core): the provisional
labels written to the label row buffer, the row buffer itself, and the merger table (parent pointers)
evolving cycle by cycle, on a spiral and a W shape.  Output: docs/img/uf_merge_<name>.gif
"""
import os
import subprocess
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import imageio.v2 as imageio  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import stimgen as G  # noqa: E402

BUILD = os.path.join(ROOT, "build", "core_trace")
WANT = {"clk", "x", "y", "st", "lb_we", "lb_wa", "lb_wd", "mt_we", "mt_wa", "mt_wd", "i_valid", "i_ready",
        "i_abort"}


def build():
    if not os.path.exists(os.path.join(BUILD, "Vcca_core")):
        subprocess.check_call(["verilator", "--cc", "--exe", "--build", "-O1", "--trace", "-Wno-fatal", "-Wno-lint",
                               "--Mdir", BUILD, "--top-module", "cca_core", "-GMAX_LABELS=64", "-GMAX_W=32",
                               "-CFLAGS", "-DCORE_TRACE",
                               f"{ROOT}/rtl/sdp_ram.sv", f"{ROOT}/rtl/eof_scanner.sv", f"{ROOT}/rtl/cca_core.sv",
                               f"{ROOT}/tb/core/core_tb.cpp", "-o", "Vcca_core"], stdout=subprocess.DEVNULL)
    return os.path.join(BUILD, "Vcca_core")


def parse_vcd(path):
    ids, scope, rows, cur = {}, [], [], {}
    with open(path) as f:
        it = iter(f)
        for line in it:
            p = line.split()
            if not p:
                continue
            if p[0] == "$scope":
                scope.append(p[2])
            elif p[0] == "$upscope":
                scope.pop()
            elif p[0] == "$var":
                name = p[4]
                if len(scope) >= 2 and scope[-1] == "cca_core" and name in WANT:
                    ids.setdefault(p[3], name)
            elif p[0] == "$enddefinitions":
                break
        t = None
        for line in it:
            line = line.strip()
            if not line:
                continue
            if line[0] == "#":
                if t is not None and cur.get("clk") == 0:   # pre-edge values = what the edge commits
                    rows.append(dict(cur))
                t = int(line[1:])
                continue
            if line[0] == "b":
                v, i = line[1:].split()
                if i in ids:
                    cur[ids[i]] = int(v, 2) if set(v) <= {"0", "1"} else 0
            elif line[0] in "01xz":
                i = line[1:]
                if i in ids:
                    cur[ids[i]] = 1 if line[0] == "1" else 0
    return rows


def render(name, mask, outpath):
    exe = build()
    h, w = mask.shape
    fin = os.path.join(BUILD, f"{name}.txt")
    with open(fin, "w") as f:
        f.write(f"{w} {h} 0 -1\n" + "".join(map(str, mask.ravel().tolist())) + "\n")
    vcd = os.path.join(BUILD, f"{name}.vcd")
    env = dict(os.environ, VCD=vcd)
    subprocess.check_call([exe, fin, os.path.join(BUILD, f"{name}.out"), "1", "0", "0"], env=env,
                          stderr=subprocess.DEVNULL)
    rows = parse_vcd(vcd)
    lab = np.zeros((h, w), np.int64)
    lb = np.zeros(w, np.int64)
    mt = {}
    frames = []
    yrow = 0
    cyc = 0
    for r in rows:
        if r.get("st", 0) in (11, 12):      # EOF scan: stop
            break
        ev = []
        if r.get("lb_we"):
            xa = r.get("lb_wa", 0)
            yy = yrow
            if xa < w:
                lab[yy, xa] = r.get("lb_wd", 0)
                lb[xa] = r.get("lb_wd", 0)
                if xa == w - 1:
                    yrow += 1
        if r.get("mt_we"):
            a, d = r.get("mt_wa", 0), r.get("mt_wd", 0)
            if d and a:
                ev.append(("new" if a == d else ("union" if mt.get(a, a) == a else "compress"), a, d))
                mt[a] = d
        stalled = r.get("i_ready", 1) == 0
        cyc += 1
        frames.append((lab.copy(), lb.copy(), dict(mt), ev, stalled, cyc))
    # keep event frames + periodic frames, cap length
    keep = [f for k, f in enumerate(frames) if f[3] or k % 3 == 0]
    keep = keep[:: max(1, len(keep) // 160)]
    keep += [frames[-1]] * 12
    imgs = []
    nl = max([max(f[2].keys(), default=0) for f in frames] + [1])
    cmap = plt.get_cmap("tab20")
    for lab_, lb_, mt_, ev, stalled, cyc in keep:
        fig, ax = plt.subplots(1, 3, figsize=(11, 4.2), gridspec_kw=dict(width_ratios=[1.2, 0.35, 1.2]))
        rgb = np.ones((h, w, 3))
        for (yy, xx), v in np.ndenumerate(lab_):
            if v:
                root = v
                seen = 0
                while mt_.get(root, root) != root and seen < 64:
                    root = mt_[root]; seen += 1
                rgb[yy, xx] = cmap(root % 20)[:3]
            elif mask[yy, xx]:
                rgb[yy, xx] = (0.85, 0.85, 0.85)
        ax[0].imshow(rgb, interpolation="nearest")
        for (yy, xx), v in np.ndenumerate(lab_):
            if v:
                ax[0].text(xx, yy, str(v), ha="center", va="center", fontsize=6)
        ax[0].set_title(f"{name}: provisional labels, colour = current root\ncycle {cyc}"
                        + ("  [stall]" if stalled else ""), fontsize=9)
        ax[0].set_xticks([]); ax[0].set_yticks([])
        ax[1].imshow(np.array([[cmap(v % 20)[:3] if v else (1, 1, 1)] for v in lb_]), aspect="auto")
        for i, v in enumerate(lb_):
            ax[1].text(0, i, str(v), ha="center", va="center", fontsize=6)
        ax[1].set_title("label row\nbuffer LB", fontsize=9); ax[1].set_xticks([]); ax[1].set_yticks([])
        ls = sorted(mt_)
        for l in ls:
            p = mt_[l]
            col = cmap(l % 20) if p == l else (0.6, 0.6, 0.6)
            ax[2].scatter([l], [0], color=col, s=40, zorder=3)
            if p != l:
                ax[2].annotate("", xy=(p, 0), xytext=(l, 0),
                               arrowprops=dict(arrowstyle="->", color="0.3", connectionstyle="arc3,rad=-0.4"))
        for kind, a, d in ev:
            ax[2].text(0.02, 0.92, f"{kind}: MT[{a}] <= {d}", transform=ax[2].transAxes, fontsize=9,
                       color={"new": "green", "union": "red", "compress": "purple"}[kind])
        ax[2].set_xlim(0.5, nl + 0.5); ax[2].set_ylim(-1, 1.2); ax[2].set_yticks([])
        ax[2].set_title("merger table MT (arrow = parent, union by smaller root)", fontsize=9)
        fig.tight_layout()
        fig.canvas.draw()
        imgs.append(np.asarray(fig.canvas.buffer_rgba())[..., :3].copy())
        plt.close(fig)
    imageio.mimsave(outpath, imgs, duration=0.12, loop=0)
    return len(imgs)


def main():
    os.makedirs(os.path.join(ROOT, "docs", "img"), exist_ok=True)
    sp = G.spiral(14, 14, 0, gap=2)
    ww = G.w_shape(10, 17, 0, arms=5)
    n1 = render("spiral", sp, os.path.join(ROOT, "docs", "img", "uf_merge_spiral.gif"))
    n2 = render("w_shape", ww, os.path.join(ROOT, "docs", "img", "uf_merge_w.gif"))
    print("frames", n1, n2)


if __name__ == "__main__":
    main()
