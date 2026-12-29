"""v2.2: MobileNetV3-Small (keras.applications, no pretrained weights) on the synthetic 96x96 RGB shapes set.

usage: python models/train_mbv3.py          -> models/net_mbv3.tflite, models/accuracy.json["mbv3"]

keras.applications.MobileNetV3Small(alpha=0.75, 96x96x3, 4 classes, include_preprocessing=False,
classifier_activation=None): stem 3x3/2 + hard-swish, 11 bneck blocks (3x3 and 5x5 depthwise, stride 1 / 2,
squeeze-and-excite with hard-sigmoid, ReLU / hard-swish), 1x1 576*alpha conv + hard-swish, global average
pool, 1x1 1024 conv + hard-swish, 1x1 classifier conv. Trained from scratch on the shapes set (fixed seeds), so
every BatchNorm has real statistics: a randomly initialised MobileNetV3 quantizes to a degenerate int8 model
(logit scale ~1e-8, the output does not depend on the input; v2.2 gate G1 checks this).
The trained weights are copied into a batch-1 instance before conversion, so the graph ends in the classifier
CONV_2D + a static RESHAPE (no SHAPE / STRIDED_SLICE / PACK of a dynamic batch). The classifier outputs logits
(no SOFTMAX op; argmax is unchanged).
"""
import json
import os
import sys

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
import numpy as np  # noqa: E402
import tensorflow as tf  # noqa: E402
import keras  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from models.train_mbv2 import convert, int8_accuracy  # noqa: E402

CFG = dict(alpha=0.75, hw=96, classes=4, epochs=12, seed=31, lr=2e-3, batch=32)


def build(batch_size=None):
    inp = keras.Input((CFG["hw"], CFG["hw"], 3), batch_size=batch_size)
    return keras.applications.MobileNetV3Small(input_tensor=inp, alpha=CFG["alpha"], weights=None,
                                               classes=CFG["classes"], classifier_activation=None,
                                               include_preprocessing=False, minimalistic=False)


def main():
    d = np.load(os.path.join(ROOT, "data", "shapes.npz"))
    x, y, xt, yt = d["x_train"], d["y_train"], d["x_test"], d["y_test"]
    keras.utils.set_random_seed(CFG["seed"])
    m = build()
    # keras' MobileNetV3 BatchNorm momentum is 0.999: with ~1,500 steps the moving statistics stay near their
    # initial values (validation accuracy at chance, and a degenerate int8 model). 0.9 tracks the data.
    for layer in m.layers:
        if isinstance(layer, keras.layers.BatchNormalization):
            layer.momentum = 0.9
    m.compile(optimizer=keras.optimizers.Adam(CFG["lr"]),
              loss=keras.losses.SparseCategoricalCrossentropy(from_logits=True), metrics=["accuracy"])
    m.fit(x.astype(np.float32) / 255.0, y, batch_size=CFG["batch"], epochs=CFG["epochs"], verbose=2,
          validation_data=(xt.astype(np.float32) / 255.0, yt))
    fl = float(m.evaluate(xt.astype(np.float32) / 255.0, yt, verbose=0)[1])
    m1 = build(batch_size=1)
    m1.set_weights(m.get_weights())
    blob = convert(m1, x[:300])
    out = os.path.join(ROOT, "models", "net_mbv3.tflite")
    open(out, "wb").write(blob)
    q = int8_accuracy(blob, xt, yt)
    accp = os.path.join(ROOT, "models", "accuracy.json")
    acc = json.load(open(accp)) if os.path.exists(accp) else {}
    acc["mbv3"] = dict(float=fl, int8_ref=q, params=int(m.count_params()), cfg=CFG)
    json.dump(acc, open(accp, "w"), indent=1)
    print(f"MBV3 float {fl:.4f} int8 REF {q:.4f} params {m.count_params()} tflite {len(blob)} bytes")


if __name__ == "__main__":
    main()
