"""Rebuild either reference fixture in a separate environment, without retraining."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
CORES = HERE.parents[1] / "cores"
NPU = CORES / "tflite-exact-npu"
HAAR = CORES / "haar-exact"
MODEL = NPU / "models/net_w.tflite"
sys.path.insert(0, str(NPU))
sys.path.insert(0, str(HAAR / "sim"))
from golden import wafer_gen


def digest(data):
    return sha256(data).hexdigest()


def wafers():
    return np.stack([wafer_gen._one(np.random.default_rng(k), k)
                     for k in range(len(wafer_gen.CLASSES))])


def scenes():
    source = HAAR / "board/ulx3s/gen/img_96x72.hex"
    gray = np.frombuffer(bytes.fromhex(source.read_text()), np.uint8).reshape(72, 96)
    return {"portrait": gray, "flat": np.full_like(gray, 127)}


def npu_fixture():
    from compiler.tflite_parser import parse_tflite
    from golden import tflite_selfcheck as ref
    blob = MODEL.read_bytes()
    inputs = wafers()
    logits = ref.run(ref.interp(blob, ref.R.BUILTIN_REF), inputs)
    layers = parse_tflite(blob)["layers"]
    for layer in layers:
        # Keep only the layout. The test reads weights and biases from TFLite.
        for key, dtype in (("w", "i1"), ("bias", "<i4")):
            if key in layer:
                data = layer[key].astype(dtype).tobytes()
                if blob.count(data) != 1:
                    raise ValueError("cannot locate unique tensor payload")
                layer[key] = dict(offset=blob.index(data), shape=list(layer[key].shape))
        for key in ("s_in", "s_out", "s_w"):
            layer.pop(key, None)
        for key in ("M", "rs"):
            if key in layer:
                layer[key] = layer[key].tolist()
    return dict(tensorflow=ref.tf.__version__, model_sha256=digest(blob),
                input_sha256=digest(inputs.tobytes()), logits=logits.tolist(), layers=layers)


def haar_fixture():
    import cv2
    cv2.setNumThreads(1)
    xml = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    classifier = cv2.CascadeClassifier(str(xml))
    cases = {}
    for name, img in scenes().items():
        raw, boxes = [np.asarray(classifier.detectMultiScale(img, 1.1, n)).tolist() for n in (0, 3)]
        cases[name] = dict(input_sha256=digest(img.tobytes()), raw=raw, boxes=boxes)
    return dict(opencv=cv2.__version__, xml_sha256=digest(xml.read_bytes()), cases=cases)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("target", choices=("npu", "haar"))
    target = cli.parse_args().target
    fixture = npu_fixture() if target == "npu" else haar_fixture()
    (HERE / f"{target}.json").write_text(json.dumps(fixture, indent=2, default=int) + "\n")
