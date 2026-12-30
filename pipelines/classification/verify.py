"""Run Net-W and Haar RTL simulations on deterministic classification examples."""
import json
from pathlib import Path
import subprocess

import numpy as np

from fixtures import HERE, MODEL, digest, scenes, wafers, wafer_gen
from compiler import emit
from golden import int_ref
import run_rtl

OUT = Path("build/classification")


def run_npu():
    fixture = json.loads((HERE / "npu.json").read_text())
    blob = MODEL.read_bytes()
    inputs = wafers()
    if digest(blob) != fixture["model_sha256"] or digest(inputs.tobytes()) != fixture["input_sha256"]:
        raise ValueError("Net-W or synthetic input changed, regenerate the reference first")

    # Read the original model tensors using the pinned parser layout.
    layers = fixture["layers"]
    for layer in layers:
        for key, dtype in (("w", "i1"), ("bias", "<i4")):
            if key in layer:
                tensor = layer[key]
                shape = tensor["shape"]
                layer[key] = np.frombuffer(blob, dtype, np.prod(shape), tensor["offset"]).reshape(shape).astype(np.int64)
        for key in ("M", "rs"):
            if key in layer:
                layer[key] = np.asarray(layer[key], dtype=np.int64)

    logits = np.array(fixture["logits"], dtype=np.int8)
    for image, expected in zip(inputs, logits, strict=True):
        np.testing.assert_array_equal(int_ref.run_model(layers, image), expected)
    classes = logits.argmax(axis=1)
    np.testing.assert_array_equal(classes, np.arange(len(wafer_gen.CLASSES)))

    target = OUT / "net_w"
    program = emit.compile_layers(layers)
    geometry = emit.write_program_dir(program, target)
    meta = dict(H=28, W=28, num_layers=len(geometry), layers=geometry,
                n_classes=logits.shape[1], n_images=len(inputs))
    (target / "meta.json").write_text(json.dumps(meta))
    inputs.tofile(target / "images.bin")
    answers = np.column_stack((classes, logits)).astype(np.int8)
    answers.tofile(target / "expected.bin")
    result_path = OUT / "npu_result.json"
    subprocess.run([OUT / "vnpu/npu_sim", "--prog", target, "--variant", "A",
                    "--readback", "0", "--seed", "17", "--gap-pct", "15", "--stall-pct", "30",
                    "--result-json", result_path], check=True, timeout=120)
    result = json.loads(result_path.read_text())["prog"]
    if result["images"] != len(inputs) or result["perf_compared"] != len(geometry):
        raise ValueError(f"incomplete NPU simulation: {result}")
    actual = np.fromfile(OUT / "net_w_rtl_out.bin", np.int8).reshape(answers.shape)
    np.testing.assert_array_equal(actual, answers)
    return dict(model="Net-W", images=len(inputs), logits=logits.size,
                classes=[wafer_gen.CLASSES[i] for i in actual[:, 0]],
                layer_cycles=result["perf_layer"], cycles=result["sim_cycles"], mismatches=0)


def run_haar():
    fixture = json.loads((HERE / "haar.json").read_text())
    frames = [dict(name=name, img=img) for name, img in scenes().items()]
    for frame in frames:
        if digest(frame["img"].tobytes()) != fixture["cases"][frame["name"]]["input_sha256"]:
            raise ValueError("Haar input changed, regenerate the reference first")

    # OpenCV 5 wheels may omit the legacy cascade API and XML data. The pinned
    # outputs remain usable, and a matching XML enables two more live checks.
    import cv2
    xml = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    live = hasattr(cv2, "CascadeClassifier") and xml.is_file() and digest(xml.read_bytes()) == fixture["xml_sha256"]
    if live:
        from fixtures import haar_fixture
        if haar_fixture()["cases"] != fixture["cases"]:
            raise ValueError("installed OpenCV disagrees with the pinned detections")

    report = run_rtl.run_frames(str(OUT / "vhaar/Vhaar_top"), frames, str(OUT / "haar"),
                                seed=17, in_pct=80, out_pct=50, golden=live, timeout=120)
    if not report["proto_ok"] or report["axis_errors"] != 0:
        raise ValueError(f'Haar AXI or framing error: {report["stderr"]}')
    results = {}
    for frame, result in zip(frames, report["results"], strict=True):
        name = frame["name"]
        expected = fixture["cases"][name]
        raw = result["rtl_raw"]
        if result["stats"]["errors"] or (live and not (result["stats_match"] and result["match"])):
            raise ValueError(f"Haar status or model mismatch: {name}")
        cfg = run_rtl.HD.Config(result["w"], result["h"])
        rects = run_rtl.HD.raw_detections(raw, cfg)
        boxes = run_rtl.HD.detections(raw, cfg)
        np.testing.assert_array_equal(rects, expected["raw"])
        np.testing.assert_array_equal(boxes, expected["boxes"])
        results[name] = dict(raw_windows=len(raw), boxes=boxes, cycles=result["stats"]["frame_cycles"])
    return dict(frames=len(frames), cases=results, live_opencv=live, cycles=report["total_cycles"], mismatches=0)


if __name__ == "__main__":
    metrics = dict(npu=run_npu(), haar=run_haar())
    (OUT / "metrics.json").write_text(json.dumps(metrics, indent=2, default=int) + "\n")
    print("Classification RTL PASS", json.dumps(metrics, default=int))
