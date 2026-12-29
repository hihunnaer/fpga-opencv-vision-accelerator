"""Train Net-ViT (v2.0): a tiny Vision Transformer for MNIST, converted to full-integer .tflite.

usage: python models/train_vit.py
Recipe (reports/vit_probe.md, adopted variant): 7x7 patches -> 16 tokens, dim 48, 2 encoder blocks, 2 heads,
MLP ratio 2, GELU, global average pooling. LayerNorm is written by hand with d*d (MUL) because keras
LayerNormalization emits SQUARE, which the int8 converter leaves in float. 40 epochs, +-2 px shifts,
cosine LR with linear warmup, AdamW, fixed seeds. Writes models/net_vit.tflite and updates models/accuracy.json.
"""
import json
import os
import sys

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
import numpy as np  # noqa: E402
import tensorflow as tf  # noqa: E402
import keras  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "models"))
from train import shift_batch  # noqa: E402

DIM, HEADS, BLOCKS, MLP, EPOCHS = 48, 2, 2, 2, 40


class PosEmb(keras.layers.Layer):
    def build(self, shape):
        self.p = self.add_weight(shape=(1, shape[1], shape[2]), initializer="random_normal", name="pos")

    def call(self, x):
        return x + self.p


class LNMul(keras.layers.Layer):
    """LayerNorm with d*d (MUL) instead of SQUARE; converts to pure int8 (MEAN, SUB, MUL, ADD, RSQRT)."""
    def build(self, shape):
        self.g = self.add_weight(shape=(shape[-1],), initializer="ones", name="g")
        self.b = self.add_weight(shape=(shape[-1],), initializer="zeros", name="b")

    def call(self, x):
        d = x - keras.ops.mean(x, axis=-1, keepdims=True)
        v = keras.ops.mean(d * d, axis=-1, keepdims=True)
        return d * keras.ops.rsqrt(v + 1e-5) * self.g + self.b


def build(batch_size=None):
    inp = keras.Input((28, 28, 1), batch_size=batch_size)
    x = keras.layers.Conv2D(DIM, 7, strides=7)(inp)          # patch embedding: 4x4 tokens
    x = keras.layers.Reshape((16, DIM))(x)
    x = PosEmb()(x)
    for _ in range(BLOCKS):
        h = LNMul()(x)
        h = keras.layers.MultiHeadAttention(num_heads=HEADS, key_dim=DIM // HEADS)(h, h)
        x = keras.layers.Add()([x, h])
        h = LNMul()(x)
        h = keras.layers.Dense(DIM * MLP, activation="gelu")(h)
        h = keras.layers.Dense(DIM)(h)
        x = keras.layers.Add()([x, h])
    x = LNMul()(x)
    x = keras.layers.GlobalAveragePooling1D()(x)
    return keras.Model(inp, keras.layers.Dense(10)(x))


def main():
    keras.utils.set_random_seed(0)
    d = np.load(os.path.join(ROOT, "data", "mnist.npz"))
    xtr = d["x_train"].astype(np.float32)[..., None] / 255.0
    ytr, xte, yte = d["y_train"], d["x_test"].astype(np.float32)[..., None] / 255.0, d["y_test"]
    bs = 64
    steps = int(np.ceil(len(xtr) / bs))
    sched = keras.optimizers.schedules.CosineDecay(initial_learning_rate=1e-4, decay_steps=EPOCHS * steps,
                                                   alpha=0.0, warmup_target=2e-3, warmup_steps=2 * steps)
    model = build()
    model.compile(optimizer=keras.optimizers.AdamW(learning_rate=sched, weight_decay=1e-4),
                  loss=keras.losses.SparseCategoricalCrossentropy(from_logits=True), metrics=["accuracy"])
    rng = np.random.default_rng(0)
    for ep in range(EPOCHS):
        model.fit(shift_batch(xtr, rng), ytr, batch_size=bs, epochs=1, verbose=0, shuffle=True)
        if ep % 5 == 4:
            print(f"epoch {ep + 1}: test {np.mean(model.predict(xte, verbose=0).argmax(1) == yte):.4f}", flush=True)
    float_acc = float(np.mean(np.argmax(model.predict(xte, verbose=0), 1) == yte))

    m1 = build(batch_size=1)
    m1.set_weights(model.get_weights())
    conv = tf.lite.TFLiteConverter.from_keras_model(m1)
    conv.optimizations = [tf.lite.Optimize.DEFAULT]
    rep = xtr[:500]
    conv.representative_dataset = lambda: ([rep[i:i + 1]] for i in range(len(rep)))
    conv.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    conv.inference_input_type = tf.int8
    conv.inference_output_type = tf.int8
    blob = conv.convert()
    with open(os.path.join(ROOT, "models", "net_vit.tflite"), "wb") as f:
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
    print(f"net_vit: float {float_acc:.4f} int8(REF) {int8_acc:.4f}")
    accp = os.path.join(ROOT, "models", "accuracy.json")
    acc = json.load(open(accp)) if os.path.exists(accp) else {}
    acc["net_vit"] = {"float_acc": float_acc, "int8_ref_acc": int8_acc, "epochs": EPOCHS, "n_test": int(len(yte)),
                      "tflite_bytes": len(blob),
                      "config": dict(patch=7, tokens=16, dim=DIM, blocks=BLOCKS, heads=HEADS, mlp_ratio=MLP)}
    with open(accp, "w") as f:
        json.dump(acc, f, indent=2)


if __name__ == "__main__":
    main()
