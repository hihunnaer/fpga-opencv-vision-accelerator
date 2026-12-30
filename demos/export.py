"""Assemble a static Pages site or a network-independent copy of the demo."""
import argparse
from base64 import b64encode
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs"
FILES = {"board": "inspection/input.png", "edges": "inspection/edges.png",
         "boxes": "inspection/preview.png", "features": "localization/preview.png",
         "depth": "depth/preview.png", "reference": "detection/reference.png",
         "test": "detection/test.png", "cnn": "detection/detections.png",
         "chart": "compression/image.jpg", "noise": "compression/texture.jpg"}


def asset(name):
    return DOC / "assets" / (name + Path(FILES[name]).suffix)


def refresh():
    build = ROOT / "build"
    stats = {}
    for name in ["inspection", "localization", "depth", "detection", "compression"]:
        report = json.loads((build / name / "metrics.json").read_text())
        stats[name] = {k:report[k] for k in ("cycles", "width", "height", "frames")}
    if ((build / FILES["boxes"]).read_bytes() != (ROOT / "examples/blobs.png").read_bytes()
            or json.loads((build / "detection/metrics.json").read_text()).get("centre_matches") != 4):
        raise ValueError("Regenerate the default workloads before publishing the demo")
    for name, loc in FILES.items():
        shutil.copyfile(build / loc, asset(name))
    (DOC / "assets/results.js").write_text("const results = " + json.dumps(stats, indent=2) + ";\n")


def offline():
    page = (DOC / "index.html").read_text()
    for name in ("results", "viewer"):
        tag = f'<script src="assets/{name}.js"></script>'
        page = page.replace(tag, "<script>" + (DOC / f"assets/{name}.js").read_text() + "</script>")
    for name in FILES:
        path = asset(name)
        mime = "jpeg" if path.suffix == ".jpg" else "png"
        page = page.replace("assets/" + path.name,
                            f"data:image/{mime};base64," + b64encode(path.read_bytes()).decode())
    target = ROOT / "dist/vision-platform.html"
    target.parent.mkdir(exist_ok=True)
    target.write_text(page)
    print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="update docs assets after make benchmark")
    if parser.parse_args().refresh:
        refresh()
    offline()
