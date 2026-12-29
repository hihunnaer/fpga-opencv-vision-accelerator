#!/usr/bin/env python3
"""Procedural ray-cast scene for the dToF regression data.

World: x forward, y left, z up. Camera at (0, 0, cam_height), pitched by tilt_deg.
Surfaces: ground plane z = 0 (checkered reflectivity), a back wall x = D, axis-aligned boxes
standing on the ground and spheres. A scene is a seeded description independent of resolution;
`render(scene, W, H)` ray-casts it on any W x H scan grid (64x48 headline, 32x24 bulk, ... 320x240).

Returns true radial range (m, clipped to [range_min, range_max]) and Lambertian reflectivity per pixel.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import numpy as np
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))


def load_params(path: str | None = None) -> dict:
    with open(path or os.path.join(HERE, "params.yaml")) as f:
        return yaml.safe_load(f)


@dataclass
class Scene:
    seed: int
    wall_x: float
    wall_refl: float
    ground_refl: float
    boxes: list = field(default_factory=list)     # (lo[3], hi[3], refl)
    spheres: list = field(default_factory=list)   # (center[3], radius, refl)

    def describe(self) -> dict:
        return dict(seed=self.seed, wall_x=round(self.wall_x, 3), wall_refl=round(self.wall_refl, 3),
                    ground_refl=round(self.ground_refl, 3),
                    boxes=[dict(lo=[round(v, 3) for v in lo], hi=[round(v, 3) for v in hi],
                                refl=round(r, 3)) for lo, hi, r in self.boxes],
                    spheres=[dict(c=[round(v, 3) for v in c], r=round(rad, 3), refl=round(rf, 3))
                             for c, rad, rf in self.spheres])


def random_scene(seed: int, p: dict | None = None) -> Scene:
    p = p or load_params()
    s = p["scene"]
    rng = np.random.default_rng(seed)
    U = lambda lohi: float(rng.uniform(*lohi))  # noqa: E731
    sc = Scene(seed=seed, wall_x=U(s["wall_dist_m"]), wall_refl=U(s["refl"]),
               ground_refl=U(s["ground_refl"]))
    for _ in range(int(rng.integers(s["n_boxes"][0], s["n_boxes"][1] + 1))):
        cx, cy = U(s["box_x_m"]), U(s["box_y_m"])
        sx, sy, hz = U(s["box_size_m"]), U(s["box_size_m"]), U(s["box_height_m"])
        sc.boxes.append((np.array([cx - sx / 2, cy - sy / 2, 0.0]),
                         np.array([cx + sx / 2, cy + sy / 2, hz]), U(s["refl"])))
    for _ in range(int(rng.integers(s["n_spheres"][0], s["n_spheres"][1] + 1))):
        r = U(s["sphere_r_m"])
        z = r + (U([0.0, 1.5]) if rng.random() < 0.3 else 0.0)   # some float above the ground
        sc.spheres.append((np.array([U(s["sphere_x_m"]), U(s["sphere_y_m"]), z]), r, U(s["refl"])))
    return sc


def rays(W: int, H: int, p: dict) -> tuple[np.ndarray, np.ndarray]:
    """Camera origin (3,) and unit ray directions (H, W, 3) of a pinhole scan grid."""
    s = p["scene"]
    u = (np.arange(W) + 0.5) / W
    v = (np.arange(H) + 0.5) / H
    th = np.tan(np.radians(s["hfov_deg"]) / 2)
    tv = np.tan(np.radians(s["vfov_deg"]) / 2)
    yy = (1 - 2 * u)[None, :] * th * np.ones((H, 1))      # left positive
    zz = (1 - 2 * v)[:, None] * tv * np.ones((1, W))      # up positive
    d = np.stack([np.ones((H, W)), yy, zz], axis=-1)
    a = np.radians(s["tilt_deg"])                          # pitch about y
    R = np.array([[np.cos(a), 0, -np.sin(a)], [0, 1, 0], [np.sin(a), 0, np.cos(a)]])
    d = d @ R.T
    d /= np.linalg.norm(d, axis=-1, keepdims=True)
    return np.array([0.0, 0.0, s["cam_height_m"]]), d


def render(sc: Scene, W: int, H: int, p: dict | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Ray-cast. Returns (range_m[H,W] float64, refl[H,W] float64)."""
    p = p or load_params()
    s, ph = p["scene"], p["physics"]
    o, d = rays(W, H, p)
    INF = np.inf
    t_best = np.full((H, W), INF)
    refl = np.zeros((H, W))

    def take(t, rf):
        nonlocal t_best, refl
        m = (t > 1e-6) & (t < t_best)
        t_best = np.where(m, t, t_best)
        refl = np.where(m, rf, refl)

    with np.errstate(divide="ignore", invalid="ignore"):
        # ground plane z = 0 with a checker texture
        tg = np.where(d[..., 2] < 0, -o[2] / d[..., 2], INF)
        gx, gy = o[0] + tg * d[..., 0], o[1] + tg * d[..., 1]
        q = s["checker_m"]
        dark = ((np.floor(np.nan_to_num(gx / q, posinf=0)) + np.floor(np.nan_to_num(gy / q, posinf=0))) % 2) == 1
        take(tg, np.where(dark, 0.55 * sc.ground_refl, sc.ground_refl))
        # back wall x = D
        tw = np.where(d[..., 0] > 0, (sc.wall_x - o[0]) / d[..., 0], INF)
        take(tw, np.full((H, W), sc.wall_refl))
        # boxes (slab test)
        for lo, hi, rf in sc.boxes:
            t1 = (lo - o) / d
            t2 = (hi - o) / d
            tn = np.nanmax(np.minimum(t1, t2), axis=-1)
            tf = np.nanmin(np.maximum(t1, t2), axis=-1)
            hit = (tf >= tn) & (tf > 0)
            take(np.where(hit, np.where(tn > 0, tn, tf), INF), np.full((H, W), rf))
        # spheres
        for c, rad, rf in sc.spheres:
            oc = o - c
            b = (d * oc).sum(-1)
            disc = b * b - (oc @ oc - rad * rad)
            sq = np.sqrt(np.maximum(disc, 0))
            t = np.where(disc >= 0, np.where(-b - sq > 0, -b - sq, -b + sq), INF)
            take(t, np.full((H, W), rf))
    rng_m = np.clip(np.where(np.isfinite(t_best), t_best, ph["range_max_m"]),
                    ph["range_min_m"], ph["range_max_m"])
    refl = np.where(refl > 0, refl, s["refl"][0])
    return rng_m, refl


if __name__ == "__main__":
    import sys
    p = load_params()
    W, H = (int(sys.argv[1]), int(sys.argv[2])) if len(sys.argv) > 2 else (64, 48)
    for i in range(3):
        r, rf = render(random_scene(1000 + i, p), W, H, p)
        ls = p["physics"]["K"] * rf / r ** 2
        print(f"scene {i}: range {r.min():.2f}..{r.max():.2f} m  refl {rf.min():.2f}..{rf.max():.2f}  "
              f"lambda_s {ls.min():.4f}..{ls.max():.3f} (median {np.median(ls):.4f})")
