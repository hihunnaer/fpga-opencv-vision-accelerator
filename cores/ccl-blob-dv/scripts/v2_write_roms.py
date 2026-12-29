"""Regenerate the v2 ROM modules of the default sensor (rtl/v2/rom_32x1024/: ring cos/sin, azimuth cos/sin and, since
v2.1, the per-ring up / wrap A constant) and print the per-ring constants. Same as `python golden/rimg_model.py --roms`."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import rimg_bfs as B  # noqa: E402
from golden import rimg_model as M  # noqa: E402

M.write_roms(os.path.join(ROOT, "rtl", "v2", "rom_32x1024"), 32, 1024)
a = M.aup_rom(32, 1024)
b = B.up_constants(32, 1024)
print("A_UP per ring (model):", list(map(int, a)))
print("A_UP per ring (BFS, independent):", b)
print("single A_UP register (psi = azimuth step):", M.Cfg().a_up)
sys.exit(0 if list(map(int, a)) == b else 1)
