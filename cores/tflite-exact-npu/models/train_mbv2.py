"""v2.1: MobileNetV2 (inverted residuals) on the synthetic 96x96 RGB shapes set, full-integer .tflite.

usage: python models/train_mbv2.py                 -> models/net_mbv2.tflite (trained, the delivered program)
       python models/train_mbv2.py variant SEED OUT -> a random MobileNetV2 variant (G3), short training

Architecture (Sandler et al. 2018, keras.applications layout): 3x3/2 stem conv -> inverted residual blocks
(expand 1x1 + ReLU6 -> depthwise 3x3 (stride 1/2) + ReLU6 -> project 1x1 linear, residual ADD when stride 1
and Cin == Cout) -> 1x1 conv + ReLU6 -> global average pool -> FC. Channel counts use keras' _make_divisible
with the width multiplier. SAME padding everywhere (TFLite emits CONV_2D / DEPTHWISE_CONV_2D with SAME;
stride-2 SAME on an even input pads 0 top / left and 1 bottom / right). BatchNorm is folded by the converter.
Fixed seeds; inputs are uint8 / 255 so the int8 input tensor has scale 1/255 and zero point -128.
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

# keras.applications.MobileNetV2 block table (t, c, n, s)
MBV2_BLOCKS = [(1, 16, 1, 1), (6, 24, 2, 2), (6, 32, 3, 2), (6, 64, 4, 2), (6, 96, 3, 1), (6, 160, 3, 2),
               (6, 320, 1, 1)]
MAIN_CFG = dict(alpha=0.35, hw=96, blocks=MBV2_BLOCKS, last=1280, first=32, classes=4, epochs=16, seed=21)


def make_div(v, d=8):
    n = max(d, int(v + d / 2) // d * d)
    if n < 0.9 * v:
        n += d
    return n


def build(cfg):
    a = cfg["alpha"]
    inp = keras.Input((cfg["hw"], cfg["hw"], 3))

    def cbr(x, c, k, s, act=True):
        x = keras.layers.Conv2D(c, k, strides=s, padding="same", use_bias=False)(x)
        x = keras.layers.BatchNormalization(momentum=0.9)(x)
        return keras.layers.ReLU(6.0)(x) if act else x

    x = cbr(inp, make_div(cfg["first"] * a), 3, cfg.get("stem_stride", 2))
    cin = make_div(cfg["first"] * a)
    for t, c, n, s in cfg["blocks"]:
        cout = make_div(c * a)
        for i in range(n):
            st = s if i == 0 else 1
            h = x
            if t != 1:
                h = cbr(h, cin * t, 1, 1)
            h = keras.layers.DepthwiseConv2D(3, strides=st, padding="same", use_bias=False)(h)
            h = keras.layers.BatchNormalization(momentum=0.9)(h)
            h = keras.layers.ReLU(6.0)(h)
            h = cbr(h, cout, 1, 1, act=False)
            x = keras.layers.Add()([x, h]) if (st == 1 and cin == cout) else h
            cin = cout
    x = cbr(x, cfg["last"], 1, 1)
    x = keras.layers.GlobalAveragePooling2D()(x)
    return keras.Model(inp, keras.layers.Dense(cfg["classes"])(x))


def convert(model, rep_u8):
    conv = tf.lite.TFLiteConverter.from_keras_model(model)
    conv.optimizations = [tf.lite.Optimize.DEFAULT]
    rep = rep_u8.astype(np.float32) / 255.0
    conv.representative_dataset = lambda: ([rep[i:i + 1]] for i in range(len(rep)))
    conv.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    conv.inference_input_type = tf.int8
    conv.inference_output_type = tf.int8
    return conv.convert()


def int8_accuracy(blob, x, y):
    it = tf.lite.Interpreter(model_content=blob,
                             experimental_op_resolver_type=tf.lite.experimental.OpResolverType.BUILTIN_REF)
    it.allocate_tensors()
    i, o = it.get_input_details()[0]["index"], it.get_output_details()[0]["index"]
    ok = 0
    for k in range(len(x)):
        it.set_tensor(i, (x[k:k + 1].astype(np.int16) - 128).astype(np.int8))
        it.invoke()
        ok += int(np.argmax(it.get_tensor(o)[0]) == y[k])
    return ok / len(x)


def train(cfg, x, y, xt, yt, quiet=False):
    keras.utils.set_random_seed(cfg["seed"])
    m = build(cfg)
    m.compile(optimizer=keras.optimizers.Adam(cfg.get("lr", 2e-3)),
              loss=keras.losses.SparseCategoricalCrossentropy(from_logits=True), metrics=["accuracy"])
    if cfg["epochs"]:
        m.fit(x.astype(np.float32) / 255.0, y, batch_size=32, epochs=cfg["epochs"], verbose=0 if quiet else 2,
              validation_data=(xt.astype(np.float32) / 255.0, yt))
    return m


def main():
    d = np.load(os.path.join(ROOT, "data", "shapes.npz"))
    x, y, xt, yt = d["x_train"], d["y_train"], d["x_test"], d["y_test"]
    if len(sys.argv) > 1 and sys.argv[1] == "variant":
        from models.mbv2_variants import variant_cfg
        cfg = variant_cfg(int(sys.argv[2]))
        hw = cfg["hw"]
        if hw != 96:   # nearest-neighbour resample of the shapes set to the variant's input size
            idx = (np.arange(hw) * 96 // hw)
            x, xt = x[:, idx][:, :, idx], xt[:, idx][:, :, idx]
        m = train(cfg, x[:cfg["n_train"]], y[:cfg["n_train"]], xt[:200], yt[:200], quiet=True)
        blob = convert(m, x[:200])
        open(sys.argv[3], "wb").write(blob)
        print(json.dumps(dict(cfg={k: v for k, v in cfg.items()}, bytes=len(blob))))
        return
    cfg = MAIN_CFG
    m = train(cfg, x, y, xt, yt)
    fl = float(m.evaluate(xt.astype(np.float32) / 255.0, yt, verbose=0)[1])
    blob = convert(m, x[:300])
    out = os.path.join(ROOT, "models", "net_mbv2.tflite")
    open(out, "wb").write(blob)
    q = int8_accuracy(blob, xt, yt)
    accp = os.path.join(ROOT, "models", "accuracy.json")
    acc = json.load(open(accp)) if os.path.exists(accp) else {}
    acc["mbv2"] = dict(float=fl, int8_ref=q, params=int(m.count_params()), cfg={k: v for k, v in cfg.items()})
    json.dump(acc, open(accp, "w"), indent=1)
    print(f"MBV2 float {fl:.4f} int8 REF {q:.4f} params {m.count_params()} tflite {len(blob)} bytes")


if __name__ == "__main__":
    main()
