"""ONNX Runtime face embedder.

Ek hi jagah model load hota hai aur reuse hota rehta hai (session banana mehnga
hai). ARM CPU par bhi theek chalta hai — Oracle Always Free VM ke 4 cores kaafi
hain.

Model: koi bhi face-recognition ONNX jo 112x112 RGB leta hai aur embedding deta
hai — MobileFaceNet ya InsightFace ka ArcFace (glintr100 / w600k_r50).
"""

from __future__ import annotations

import io
import os
import threading

import numpy as np
import onnxruntime as ort
from PIL import Image

MODEL_PATH = os.getenv("MODEL_PATH", "models/mobilefacenet.onnx")
INPUT_SIZE = int(os.getenv("MODEL_INPUT_SIZE", "112"))

# Kitne CPU threads inference ke liye. Oracle ARM par 4 sahi hai.
NUM_THREADS = int(os.getenv("ORT_THREADS", "4"))

_lock = threading.Lock()
_session = None
_input_name = None


def _load():
    global _session, _input_name
    if _session is not None and _input_name is not None:
        return _session, _input_name
    with _lock:
        if _session is None:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = NUM_THREADS
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            _session = ort.InferenceSession(
                MODEL_PATH, sess_options=opts, providers=["CPUExecutionProvider"]
            )
            _input_name = _session.get_inputs()[0].name
    assert _session is not None and _input_name is not None
    return _session, _input_name


def warm_up() -> None:
    """Pehli request slow na ho, isliye startup par ek dummy inference."""
    session, input_name = _load()
    dummy = np.zeros((1, 3, INPUT_SIZE, INPUT_SIZE), dtype=np.float32)
    session.run(None, {input_name: dummy})


def preprocess(image_bytes: bytes) -> np.ndarray:
    """JPEG/PNG bytes → (1,3,H,W) float32, [-1,1] normalized."""
    img = Image.open(io.BytesIO(image_bytes))
    img = img.convert("RGB").resize((INPUT_SIZE, INPUT_SIZE), Image.BILINEAR)
    arr = np.asarray(img, dtype=np.float32)
    arr = (arr - 127.5) / 127.5          # [-1, 1]
    arr = np.transpose(arr, (2, 0, 1))    # HWC → CHW
    return np.expand_dims(arr, axis=0)


def embed(image_bytes: bytes) -> np.ndarray:
    """Image → L2-normalized embedding (float32 1-D array)."""
    session, input_name = _load()
    tensor = preprocess(image_bytes)
    out = session.run(None, {input_name: tensor})[0]
    vec = np.asarray(out, dtype=np.float32).reshape(-1)
    return l2_normalize(vec)


def l2_normalize(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if norm == 0.0:
        return vec
    return (vec / norm).astype(np.float32)


def cosine_scores(query: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """query (D,) vs matrix (N,D) — dono already L2-normalized, to dot = cosine."""
    if matrix.size == 0:
        return np.empty((0,), dtype=np.float32)
    return matrix @ query


def percent_from_cosine(cos: float) -> float:
    """Cosine (-1..1) ko 0..100 par map karta hai.

    App ke MatchTier thresholds ke saath consistent rakhne ke liye yahi formula
    Dart side par bhi hona chahiye, warna server aur phone ke percent alag
    aayenge aur 40% wala threshold mismatch karega.
    """
    return max(0.0, min(100.0, (cos + 1.0) * 50.0))
