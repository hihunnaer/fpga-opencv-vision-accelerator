"""Train Net-M (MNIST) and Net-W (synthetic wafer maps) on CPU and convert to full-integer .tflite.

usage: python models/train.py [m|w|both]
Writes models/net_m.tflite, models/net_w.tflite, models/accuracy.json.
"""
import json
import os
import sys

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
import numpy as np  # noqa: E402
import tensorflow as tf  # noqa: E402
import keras  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build(kind, batch_size=None):
    inp = keras.Input((28, 28, 1), batch_size=batch_size)
    if kind == "ds":
        # Net-DS (v1.4): MobileNet-style depthwise-separable residual block
        x = keras.layers.Conv2D(16, 3, padding="same", activation="relu")(inp)
        p = keras.layers.MaxPooling2D(2)(x)
        y = keras.layers.DepthwiseConv2D(3, padding="same", activation="relu")(p)
        y = keras.layers.Conv2D(16, 1, padding="same")(y)
        x = keras.layers.ReLU()(keras.layers.Add()([p, y]))
        x = keras.layers.MaxPooling2D(2)(x)
        x = keras.layers.Flatten()(x)
        return keras.Model(inp, keras.layers.Dense(10)(x))
    c1, c2 = (16, 32) if kind == "mw" else (8, 16)
    x = keras.layers.Conv2D(c1, 3, padding="same", activation="relu")(inp)
    x = keras.layers.MaxPooling2D(2)(x)
    x = keras.layers.Conv2D(c2, 3, padding="same", activation="relu")(x)
    x = keras.layers.MaxPooling2D(2)(x)
    if kind in ("m", "mw"):
        x = keras.layers.Conv2D(32, 3, padding="same", activation="relu")(x)
        x = keras.layers.MaxPooling2D(2)(x)
        n = 10
    else:
        n = 9
    x = keras.layers.Flatten()(x)
    out = keras.layers.Dense(n)(x)
    return keras.Model(inp, out)


def shift_batch(x, rng):
    """random +-2 px shifts with zero fill, independently per image."""
    out = np.zeros_like(x)
    n = x.shape[0]
    sy = rng.integers(-2, 3, n)
    sx = rng.integers(-2, 3, n)
    for i in range(n):
        dy, dx = sy[i], sx[i]
        src = x[i, max(0, -dy):28 - max(0, dy), max(0, -dx):28 - max(0, dx)]
        out[i, max(0, dy):max(0, dy) + src.shape[0], max(0, dx):max(0, dx) + src.shape[1]] = src
    return out


def train(kind):
    keras.utils.set_random_seed(0)
    d = np.load(os.path.join(ROOT, "data", "wafer.npz" if kind == "w" else "mnist.npz"))
    xtr = d["x_train"].astype(np.float32)[..., None] / 255.0
    ytr = d["y_train"]
    xte = d["x_test"].astype(np.float32)[..., None] / 255.0
    yte = d["y_test"]
    epochs = 20 if kind == "w" else (15 if kind == "ds" else 30)
    shifts = kind != "w"
    bs = 64
    steps = int(np.ceil(len(xtr) / bs))
    sched = keras.optimizers.schedules.CosineDecay(
        initial_learning_rate=1e-4, decay_steps=epochs * steps, alpha=0.0,
        warmup_target=3e-3, warmup_steps=2 * steps)
    model = build(kind)
    model.compile(optimizer=keras.optimizers.AdamW(learning_rate=sched, weight_decay=1e-4),
                  loss=keras.losses.SparseCategoricalCrossentropy(from_logits=True),
                  metrics=["accuracy"])
    rng = np.random.default_rng(0)
    for ep in range(epochs):
        xe = shift_batch(xtr, rng) if shifts else xtr
        model.fit(xe, ytr, batch_size=bs, epochs=1, verbose=0, shuffle=True)
    float_acc = float(np.mean(np.argmax(model.predict(xte, verbose=0), 1) == yte))

    # rebuild with a fixed batch of 1 for a clean CONV/POOL/RESHAPE/FC graph
    m1 = build(kind, batch_size=1)
    m1.set_weights(model.get_weights())
    conv = tf.lite.TFLiteConverter.from_keras_model(m1)
    conv.optimizations = [tf.lite.Optimize.DEFAULT]
    rep = xtr[:500]

    def rep_ds():
        for i in range(len(rep)):
            yield [rep[i:i + 1]]

    conv.representative_dataset = rep_ds
    conv.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    conv.inference_input_type = tf.int8
    conv.inference_output_type = tf.int8
    blob = conv.convert()
    path = os.path.join(ROOT, "models", f"net_{kind}.tflite")
    with open(path, "wb") as f:
        f.write(blob)

    it = tf.lite.Interpreter(model_content=blob,
                             experimental_op_resolver_type=tf.lite.experimental.OpResolverType.BUILTIN_REF)
    it.allocate_tensors()
    ii, oi = it.get_input_details()[0]["index"], it.get_output_details()[0]["index"]
    pred = []
    for i in range(len(xte)):
        it.set_tensor(ii, (d["x_test"][i].astype(np.int16) - 128).astype(np.int8)[None, ..., None])
        it.invoke()
        pred.append(int(np.argmax(it.get_tensor(oi)[0])))
    int8_acc = float(np.mean(np.array(pred) == yte))
    print(f"net_{kind}: float {float_acc:.4f} int8(REF) {int8_acc:.4f}")
    return {"float_acc": float_acc, "int8_ref_acc": int8_acc, "epochs": epochs,
            "n_test": int(len(yte)), "tflite_bytes": len(blob)}


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "both"
    accp = os.path.join(ROOT, "models", "accuracy.json")
    acc = json.load(open(accp)) if os.path.exists(accp) else {}
    acc["tensorflow"] = tf.__version__
    acc["keras"] = keras.__version__
    for k in (["m", "w"] if which == "both" else [which]):  # "mw" = stretch: wider Net-M (16-32-32)
        acc[f"net_{k}"] = train(k)
    with open(accp, "w") as f:
        json.dump(acc, f, indent=2)
