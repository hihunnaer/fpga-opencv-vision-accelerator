"""v2.0 feasibility probe: can a tiny ViT for MNIST be converted to a pure-int8 TFLite model whose ops all
run on the BUILTIN_REF interpreter (no Flex ops, no float fallback)?

usage: python scripts/vit_probe.py [variant ...]   variants: ln (keras LayerNormalization), rms (hand RMSNorm),
                                                    noln (scaled residual, no norm)
Writes build/vit/<variant>.tflite and reports/vit_probe.md / .json (op list, dtypes, REF accuracy).
"""
import json
import os
import sys
import warnings

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
warnings.filterwarnings("ignore")
import numpy as np  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import keras  # noqa: E402
import tensorflow as tf  # noqa: E402
from tensorflow.lite.python import schema_py_generated as S  # noqa: E402

DIM, HEADS, BLOCKS, MLP = 32, 2, 2, 2
OPNAMES = {v: k for k, v in S.BuiltinOperator.__dict__.items() if not k.startswith("_")}


class PosEmb(keras.layers.Layer):
    def build(self, shape):
        self.p = self.add_weight(shape=(1, shape[1], shape[2]), initializer="random_normal", name="pos")

    def call(self, x):
        return x + self.p


class RMSNorm(keras.layers.Layer):
    def build(self, shape):
        self.g = self.add_weight(shape=(shape[-1],), initializer="ones", name="g")

    def call(self, x):
        return x * keras.ops.rsqrt(keras.ops.mean(keras.ops.square(x), axis=-1, keepdims=True) + 1e-5) * self.g


class LNMul(keras.layers.Layer):
    """Hand-written LayerNorm using d*d (MUL) instead of SQUARE (keras LayerNormalization's SQUARE stays float)."""
    def build(self, shape):
        self.g = self.add_weight(shape=(shape[-1],), initializer="ones", name="g")
        self.b = self.add_weight(shape=(shape[-1],), initializer="zeros", name="b")

    def call(self, x):
        d = x - keras.ops.mean(x, axis=-1, keepdims=True)
        v = keras.ops.mean(d * d, axis=-1, keepdims=True)
        return d * keras.ops.rsqrt(v + 1e-5) * self.g + self.b


def norm(kind):
    if kind == "lnmul":
        return LNMul()
    if kind == "ln":
        return keras.layers.LayerNormalization(epsilon=1e-5)
    if kind == "rms":
        return RMSNorm()
    return keras.layers.Rescaling(1.0)


def build(kind, batch_size=None):
    inp = keras.Input((28, 28, 1), batch_size=batch_size)
    x = keras.layers.Conv2D(DIM, 7, strides=7)(inp)          # 7x7 patches -> 4x4x32 (patch embedding)
    x = keras.layers.Reshape((16, DIM))(x)
    x = PosEmb()(x)
    for _ in range(BLOCKS):
        h = norm(kind)(x)
        h = keras.layers.MultiHeadAttention(num_heads=HEADS, key_dim=DIM // HEADS)(h, h)
        x = keras.layers.Add()([x, h if kind != "noln" else keras.layers.Rescaling(0.5)(h)])
        h = norm(kind)(x)
        h = keras.layers.Dense(DIM * MLP, activation="gelu")(h)
        h = keras.layers.Dense(DIM)(h)
        x = keras.layers.Add()([x, h if kind != "noln" else keras.layers.Rescaling(0.5)(h)])
    x = norm(kind)(x)
    x = keras.layers.GlobalAveragePooling1D()(x)
    out = keras.layers.Dense(10)(x)
    return keras.Model(inp, out)


def probe(kind, epochs=8):
    keras.utils.set_random_seed(0)
    d = np.load(os.path.join(ROOT, "data", "mnist.npz"))
    xtr = d["x_train"].astype(np.float32)[..., None] / 255.0
    xte = d["x_test"].astype(np.float32)[..., None] / 255.0
    m = build(kind)
    m.compile(optimizer=keras.optimizers.AdamW(2e-3, weight_decay=1e-4),
              loss=keras.losses.SparseCategoricalCrossentropy(from_logits=True), metrics=["accuracy"])
    m.fit(xtr, d["y_train"], batch_size=64, epochs=epochs, verbose=0)
    facc = float(np.mean(m.predict(xte, verbose=0).argmax(1) == d["y_test"]))
    m1 = build(kind, batch_size=1)
    m1.set_weights(m.get_weights())
    conv = tf.lite.TFLiteConverter.from_keras_model(m1)
    conv.optimizations = [tf.lite.Optimize.DEFAULT]
    rep = xtr[:500]
    conv.representative_dataset = lambda: ([rep[i:i + 1]] for i in range(len(rep)))
    conv.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    conv.inference_input_type = tf.int8
    conv.inference_output_type = tf.int8
    res = dict(variant=kind, float_acc=facc)
    try:
        blob = conv.convert()
    except Exception as e:  # noqa: BLE001
        res.update(convert_ok=False, error=str(e)[-800:])
        return res
    os.makedirs(os.path.join(ROOT, "build", "vit"), exist_ok=True)
    open(os.path.join(ROOT, "build", "vit", f"{kind}.tflite"), "wb").write(blob)
    model = S.ModelT.InitFromPackedBuf(bytearray(blob), 0)
    g = model.subgraphs[0]
    ops = []
    for op in g.operators:
        oc = model.operatorCodes[op.opcodeIndex]
        code = max(int(oc.builtinCode), int(oc.deprecatedBuiltinCode))
        name = OPNAMES.get(code, str(code))
        if oc.customCode:
            name = "CUSTOM:" + oc.customCode.decode()
        tin = [g.tensors[i].type for i in op.inputs if i >= 0]
        tout = [g.tensors[i].type for i in op.outputs]
        ops.append(dict(op=name, in_types=tin, out_types=tout))
    float_types = {S.TensorType.FLOAT32, S.TensorType.FLOAT16}
    nonint = [o for o in ops if any(t in float_types for t in o["in_types"] + o["out_types"])]
    hist = {}
    for o in ops:
        hist[o["op"]] = hist.get(o["op"], 0) + 1
    res.update(convert_ok=True, n_ops=len(ops), op_histogram=hist,
               float_ops=[o["op"] for o in nonint], custom_or_flex=[o["op"] for o in ops if o["op"].startswith("CUSTOM")],
               tensor_types=sorted({t for o in ops for t in o["in_types"] + o["out_types"]}))
    try:
        it = tf.lite.Interpreter(model_content=blob,
                                 experimental_op_resolver_type=tf.lite.experimental.OpResolverType.BUILTIN_REF)
        it.allocate_tensors()
        ii, oi = it.get_input_details()[0]["index"], it.get_output_details()[0]["index"]
        pred = []
        for i in range(len(xte)):
            it.set_tensor(ii, (d["x_test"][i].astype(np.int16) - 128).astype(np.int8)[None, ..., None])
            it.invoke()
            pred.append(int(np.argmax(it.get_tensor(oi)[0])))
        res.update(ref_ok=True, int8_ref_acc=float(np.mean(np.array(pred) == d["y_test"])))
    except Exception as e:  # noqa: BLE001
        res.update(ref_ok=False, ref_error=str(e)[-800:])
    return res


def main():
    kinds = sys.argv[1:] or ["ln", "rms", "noln"]
    out = [probe(k) for k in kinds]
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(dict(tensorflow=tf.__version__, keras=keras.__version__, config=dict(dim=DIM, heads=HEADS,
                   blocks=BLOCKS, mlp_ratio=MLP, patch=7, tokens=16), results=out),
              open(os.path.join(ROOT, "reports", "vit_probe.json"), "w"), indent=1)
    for r in out:
        print(json.dumps({k: v for k, v in r.items()}, indent=None)[:1500])


if __name__ == "__main__":
    main()
