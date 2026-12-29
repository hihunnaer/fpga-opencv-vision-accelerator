"""Single-operator .tflite models cut out of a real model, and 256-entry LUTs read out of the interpreter.

`extract(blob, op_index)` copies the model's flatbuffer with the schema object API (ModelT), keeps only operator
`op_index` and the tensors it references (with their exact quantization parameters and constant buffers), makes
its non-constant inputs the subgraph inputs and its outputs the subgraph outputs, and packs it again with
flatbuffers.Builder. `run(blob1, inputs)` invokes that one-op model on the BUILTIN_REF kernels.

`read_lut(blob, op_index)` feeds all 256 int8 values through a single-input elementwise int8 operator (GELU, RSQRT,
...) and returns the 256 outputs (index = q_in + 128). The table is TFLite's own result by construction, so no float
math (std::erf, 1/sqrt, rounding of float->int8) has to be reimplemented in Python (docs/design-decisions.md §v2.0).
"""
from __future__ import annotations

import copy
import functools
import os

import numpy as np

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")


def _schema():
    from tensorflow.lite.python import schema_py_generated as S
    return S


def extract(blob, op_index):
    import flatbuffers
    S = _schema()
    model = S.ModelT.InitFromPackedBuf(bytearray(blob), 0)
    g = model.subgraphs[0]
    op = copy.deepcopy(g.operators[op_index])
    used = [i for i in list(op.inputs) + list(op.outputs) if i >= 0]
    order = []
    for i in used:
        if i not in order:
            order.append(i)
    remap = {old: new for new, old in enumerate(order)}
    tensors = [copy.deepcopy(g.tensors[i]) for i in order]

    def is_const(t):
        b = model.buffers[t.buffer]
        return b is not None and b.data is not None and len(b.data) > 0

    op.inputs = [remap[i] if i >= 0 else -1 for i in op.inputs]
    op.outputs = [remap[i] for i in op.outputs]
    ins = []
    for i in op.inputs:
        if i >= 0 and not is_const(tensors[i]) and i not in ins:
            ins.append(i)
    g.tensors = tensors
    g.operators = [op]
    g.inputs = ins
    g.outputs = list(op.outputs)
    model.subgraphs = [g]
    model.signatureDefs = []
    model.metadata = []
    b = flatbuffers.Builder(1 << 16)
    b.Finish(model.Pack(b), file_identifier=b"TFL3")
    return bytes(b.Output())


def interpreter(blob1):
    import tensorflow as tf
    it = tf.lite.Interpreter(model_content=blob1,
                             experimental_op_resolver_type=tf.lite.experimental.OpResolverType.BUILTIN_REF)
    it.allocate_tensors()
    return it


def run(it, inputs):
    """inputs: list of int8 arrays in the order of the one-op model's inputs. Returns the first output (int64)."""
    det = it.get_input_details()
    for d, x in zip(det, inputs):
        it.set_tensor(d["index"], np.asarray(x).astype(np.int8).reshape(d["shape"]))
    it.invoke()
    return it.get_tensor(it.get_output_details()[0]["index"]).astype(np.int64)


@functools.lru_cache(maxsize=None)
def _lut_cached(blob, op_index):
    it = interpreter(extract(blob, op_index))
    det = it.get_input_details()
    assert len(det) == 1, "LUT read-out needs a single non-constant input"
    shape = det[0]["shape"]
    n = int(np.prod(shape))
    vals = np.arange(-128, 128, dtype=np.int64)
    lut = np.zeros(256, np.int64)
    for s in range(0, 256, n):
        chunk = np.full(n, vals[s], np.int64)
        k = min(n, 256 - s)
        chunk[:k] = vals[s:s + k]
        out = run(it, [chunk]).reshape(-1)
        lut[s:s + k] = out[:k]
    return lut


def read_lut(blob, op_index):
    """256-entry int8->int8 table of operator op_index, read out of BUILTIN_REF (index = q_in + 128)."""
    return _lut_cached(bytes(blob), int(op_index)).copy()
