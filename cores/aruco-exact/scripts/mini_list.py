#!/usr/bin/env python3
"""copy the first N frames of a sysvec directory listing (for the slower coverage build)."""
import json, os, shutil, sys
src, dst, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
os.makedirs(dst, exist_ok=True)
lines = [l for l in open(os.path.join(src, "list.txt")) if l.strip()][:n]
for l in lines:
    shutil.copy(os.path.join(src, l.split()[0]), dst)
open(os.path.join(dst, "list.txt"), "w").writelines(lines)
json.dump(json.load(open(os.path.join(src, "meta.json")))[:n], open(os.path.join(dst, "meta.json"), "w"))
