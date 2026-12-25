"""InsightFace-based face detection: where the faces in a picture are, and a 512-number print of each.
Who they are is worked out in face_match.py."""
from __future__ import annotations

import logging
import os
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

_app = None  # lazy InsightFace app singleton

# Dedicated thread pool for blocking InsightFace work so the FastAPI default
# executor (which serves all request handlers) is never starved by face scans.
# Single worker by default because the InsightFace model is shared and not
# thread-safe under concurrent .get() calls on CPU; with GPU we still serialize
# to keep VRAM predictable.
FACE_EXECUTOR = ThreadPoolExecutor(
    max_workers=int(os.getenv("FERNKAM_FACE_WORKERS", "1")),
    thread_name_prefix="face",
)


def _detect_providers() -> list[str]:
    """Return ONNX providers list, preferring CUDA when env+runtime allow it."""
    if os.getenv("FERNKAM_FACE_GPU", "1") == "0":
        return ["CPUExecutionProvider"]
    try:
        import onnxruntime as ort  # type: ignore
        avail = set(ort.get_available_providers())
        if "CUDAExecutionProvider" in avail:
            return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    except Exception:
        pass
    return ["CPUExecutionProvider"]


def _get_app():
    """Lazy-load InsightFace (downloads models on first call ~100 MB)."""
    global _app
    if _app is None:
        warnings.filterwarnings(
            "ignore",
            message="`estimate` is deprecated",
            category=FutureWarning,
            module="skimage",
        )
        from insightface.app import FaceAnalysis
        providers = _detect_providers()
        det_size = int(os.getenv("FERNKAM_FACE_DET_SIZE", "416"))
        print(
            f"[face] Loading InsightFace buffalo_l ({providers[0]}, det_size={det_size})...",
            flush=True,
        )
        # Only the two models used: finding faces and their embeddings. The other three (age and
        # sex, two landmark sets) were run for every photo and read by nothing. Same faces, boxes
        # and embeddings; 25.9 -> 15.5 ms per photo on the GPU thread.
        _app = FaceAnalysis(name="buffalo_l", providers=providers, allowed_modules=["detection", "recognition"])
        _app.prepare(ctx_id=0, det_size=(det_size, det_size))
        print(f"[face] InsightFace buffalo_l loaded ({providers[0]})", flush=True)
        logger.info("InsightFace buffalo_l model loaded providers=%s det=%d", providers, det_size)
    return _app


# ─────────────────────────── detection ──────────────────────────────────────

def decode_image(image_path: Path | str):
    """Decode an image file to a BGR ndarray.

    Tries cv2.imread first (fast). Falls back to PIL for 16-bit / compressed
    TIFFs that cv2 cannot handle. Returns None if all decoders fail.
    Runs in a regular thread pool — safe to parallelise across photos.
    """
    import cv2
    from fernkam import indexing

    path = Path(image_path)
    with indexing.disk(path):   # one big file at a time off a hard drive
        try:
            img = cv2.imread(str(path))
        except Exception:
            img = None
        if img is not None:
            return img

        try:
            from PIL import Image, ImageOps
            Image.MAX_IMAGE_PIXELS = None
            pil_img = Image.open(path)
            pil_img = ImageOps.exif_transpose(pil_img)
            if pil_img.mode != "RGB":
                pil_img = pil_img.convert("RGB")
            img = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
            return img
        except Exception:
            logger.warning("Could not read image: %s", path)
            return None


def laplacian_variance(crop_bgr) -> float:
    """Return Laplacian variance of a BGR crop — a fast blur proxy.

    Values below ~50–100 indicate motion blur or heavy JPEG artefacts.
    Returns 0.0 if cv2 is unavailable or crop is degenerate.
    """
    try:
        import cv2
        gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        return float(cv2.Laplacian(gray, cv2.CV_64F).var())
    except Exception:
        return 0.0


def run_face_inference(img_bgr) -> list[dict]:
    """Run InsightFace detection + embedding on an already-decoded BGR array.

    Returns list of {x, y, w, h, score, blur_score, embedding} dicts.
    Applies three quality gates (all configurable via env / .env):
      - min_det_score  : InsightFace detection confidence
      - min_face_px    : minimum crop dimension in pixels
      - min_blur_score : Laplacian variance threshold (0 = disabled)
    Must run in FACE_EXECUTOR to serialise GPU access.
    """
    from fernkam.config import get_settings
    s = get_settings()
    min_det   = s.min_det_score
    min_px    = s.min_face_px
    min_blur  = s.min_blur_score

    app = _get_app()
    faces = app.get(img_bgr)
    results = []
    for f in faces:
        det_score = float(f.det_score)
        if min_det > 0 and det_score < min_det:
            continue
        x1, y1, x2, y2 = [int(v) for v in f.bbox]
        w, h = x2 - x1, y2 - y1
        if min_px > 0 and (w < min_px or h < min_px):
            continue
        x1c, y1c = max(0, x1), max(0, y1)
        crop = img_bgr[y1c:y1c + h, x1c:x1c + w]
        blur = laplacian_variance(crop)
        if min_blur > 0 and blur < min_blur:
            continue
        results.append({
            "x": x1,
            "y": y1,
            "w": w,
            "h": h,
            "score": det_score,
            "blur_score": blur,
            "embedding": f.normed_embedding.astype(np.float32),
        })
    return results


# ─────────────────────────── serialisation ───────────────────────────────────

def embedding_to_bytes(emb: np.ndarray) -> bytes:
    """Serialize a float32 numpy array to raw bytes for storage."""
    return emb.astype(np.float32).tobytes()


# ─────────────────────────── pgvector helpers ────────────────────────────────

def embedding_to_pgvector(emb: np.ndarray) -> list[float]:
    """Convert a numpy embedding to a Python list[float] suitable for assigning
    directly to a `pgvector.sqlalchemy.Vector` column."""
    return [float(x) for x in emb.astype(np.float32).tolist()]


