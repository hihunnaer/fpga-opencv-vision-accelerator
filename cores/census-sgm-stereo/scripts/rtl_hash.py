"""sha256 over rtl/*.sv + rtl/*.svh (sorted by name): ties every report to the RTL it was made from."""
import glob
import hashlib
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def rtl_sha256():
    h = hashlib.sha256()
    for f in sorted(glob.glob(os.path.join(ROOT, "rtl", "*.sv")) + glob.glob(os.path.join(ROOT, "rtl", "*.svh"))):
        h.update(os.path.basename(f).encode())
        h.update(open(f, "rb").read())
    return h.hexdigest()


if __name__ == "__main__":
    sys.stdout.write(rtl_sha256() + "\n")
