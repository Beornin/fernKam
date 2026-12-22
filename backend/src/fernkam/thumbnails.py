from __future__ import annotations

import os
import subprocess
import tempfile
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = None

from fernkam.config import get_settings
from fernkam.media_types import RAW_EXTENSIONS, VIDEO_EXTENSIONS  # noqa: F401 (re-exported for existing importers)

SIZES: dict[str, tuple[int, int]] = {
    "sm": (240, 240),
    "md": (480, 480),
    "lg": (960, 960),
    "xl": (1440, 1440),
    "xxl": (1920, 1920),
}


def _open_raw_as_pil(src: Path) -> "Image.Image":
    """Open a RAW camera file as PIL Image via embedded JPEG preview (fast), upright:
    the preview carries the camera's rotation in its own EXIF, which a re-encode drops."""
    import rawpy
    from io import BytesIO
    with rawpy.imread(str(src)) as raw:
        try:
            thumb = raw.extract_thumb()
            if thumb.format == rawpy.ThumbFormat.JPEG:
                return ImageOps.exif_transpose(Image.open(BytesIO(bytes(thumb.data))))
            else:
                import numpy as np
                return Image.fromarray(np.asarray(thumb.data, dtype="uint8"))
        except Exception:
            import numpy as np
            rgb = raw.postprocess()
            return Image.fromarray(rgb)


def photo_disk_path(album_path: str, filename: str) -> Path:
    """Resolve full path from DB album_path + filename."""
    settings = get_settings()
    library = Path(settings.library_root)
    # album_path is relative to library root (e.g. "/" or "Anniversaries/1st")
    rel = album_path.strip("/")
    if rel:
        return library / rel / filename
    return library / filename


def thumb_cache_path(photo_id: int, size: str) -> Path:
    settings = get_settings()
    cache = Path(settings.thumb_cache_dir)
    bucket = f"{photo_id % 1000:03d}"
    return cache / bucket / f"{photo_id}_{size}.webp"


# ── Disk-backed thumbnail cache ────────────────────────────────────────────
# Thumbnails used to live in a `photo_thumbnails` bytea column, which grew to
# 32 GB of a 34 GB database — 94% of it a regenerable cache. The cost was not
# read latency (Postgres served these in ~0.5-0.8 ms) but connection pressure:
# every thumbnail held one of the 50 pooled connections, so changing the grid's
# thumbnail size made ~42 tiles contend with the catalogue query populating that
# same grid. Measured, the catalogue query went 0.67 ms idle -> 19.19 ms under
# that burst, and 2.55 ms once thumbnails were served from disk instead.
#
# These are blocking; call them via run_in_executor.

def read_thumbnail_from_disk(photo_id: int, size: str) -> bytes | None:
    """Return cached thumbnail bytes, or None if not cached yet."""
    try:
        return thumb_cache_path(photo_id, size).read_bytes()
    except OSError:
        return None


def write_thumbnail_to_disk(photo_id: int, size: str, data: bytes) -> None:
    """Cache thumbnail bytes to disk, atomically.

    Written to a unique temp name and renamed into place so a concurrent
    reader never sees a half-written file.
    """
    dest = thumb_cache_path(photo_id, size)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def delete_thumbnails_from_disk(photo_ids: "Iterable[int]") -> int:
    """Remove every cached size for the given photos. Returns files removed.

    The old bytea column was cleaned up by ON DELETE CASCADE; on disk the
    deleting code path has to say so explicitly.
    """
    removed = 0
    for photo_id in photo_ids:
        for size in SIZES:
            try:
                thumb_cache_path(photo_id, size).unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def _visibly_different(a: bytes, b: bytes, tolerance: float = 1.5) -> bool:
    """Whether two thumbnails show a different picture: a new size, or a mean
    per-channel difference above `tolerance` (0-255). A re-encode or a small
    retouch stays under it; an exposure change or a crop does not."""
    from io import BytesIO
    from PIL import ImageChops, ImageStat
    ia = Image.open(BytesIO(a)).convert("RGB")
    ib = Image.open(BytesIO(b)).convert("RGB")
    if ia.size != ib.size:
        return True
    return max(ImageStat.Stat(ImageChops.difference(ia, ib)).mean) > tolerance


def refresh_thumbnail(photo_id: int, src: Path) -> str:
    """After a photo's file changed on disk: rebuild its thumbnail and report
    whether the picture itself changed. Blocking; call via run_in_executor.

    "same"        identical thumbnail — a metadata-only edit, nothing to do
    "refreshed"   trivially different (re-encode, tiny retouch) — cache replaced
    "changed"     the picture changed — cache replaced; faces and the search
                  embedding computed from the old pixels are stale
    "unavailable" no thumbnail could be made (unreadable file, no ffmpeg)
    """
    new = generate_thumbnail_bytes(src, "md")
    if not new:
        return "unavailable"
    old = read_thumbnail_from_disk(photo_id, "md")
    if old == new:
        return "same"
    changed = old is not None and _visibly_different(old, new)
    delete_thumbnails_from_disk([photo_id])  # other sizes regenerate on demand
    write_thumbnail_to_disk(photo_id, "md", new)
    return "changed" if changed else "refreshed"


def generate_thumbnail_bytes(
    src: Path,
    size: Literal["sm", "md", "lg", "xl", "xxl"] = "md",
) -> bytes | None:
    """Generate a WebP thumbnail for the given source path and return raw bytes.

    Returns None if the file cannot be read (video without ffmpeg, missing file, etc.).
    """
    ext = src.suffix.lower()
    if ext in VIDEO_EXTENSIONS:
        # ffmpeg needs a real file to write to, and the result is read back and
        # deleted immediately. This used to use thumb_cache_path(0, size) — a
        # single fixed path shared by EVERY video, so concurrent thumbnail
        # workers (see THUMB_CONCURRENCY in importers/filesystem.py) raced on
        # it: one would unlink the file while another was reading it
        # ("No such file or directory"), or Windows would hold it open
        # ("Permission denied"). Both surfaced as 500s from /media/thumbnail.
        # A unique per-call temp path removes the shared state entirely.
        cache_dir = Path(get_settings().thumb_cache_dir) / "tmp"
        cache_dir.mkdir(parents=True, exist_ok=True)
        dest_path = cache_dir / f"vthumb_{uuid.uuid4().hex}_{size}.webp"
        tmp = _video_thumbnail(src, dest_path, size)
        try:
            if tmp and tmp.exists():
                return tmp.read_bytes()
            return None
        finally:
            for leftover in {dest_path, tmp} - {None}:
                try:
                    leftover.unlink(missing_ok=True)
                except (OSError, PermissionError):
                    pass

    try:
        return _webp(_decoded(src), size)
    except Exception:
        return None


def _decoded(src: Path) -> "Image.Image":
    """The image decoded and upright (a RAW file: its embedded preview)."""
    from fernkam import indexing
    with indexing.disk(src):   # exif_transpose reads the pixels, so the lock covers the read
        img = _open_raw_as_pil(src) if src.suffix.lower() in RAW_EXTENSIONS else Image.open(src)
        return ImageOps.exif_transpose(img)


def _webp(img: "Image.Image", size: str) -> bytes:
    from io import BytesIO
    img = img.copy()   # the picture stays whole for the next size
    img.thumbnail(SIZES[size], Image.LANCZOS)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    buf = BytesIO()
    img.save(buf, "WEBP", quality=82, method=4)
    return buf.getvalue()


def generate_thumbnails(src: Path, sizes: Iterable[str] = ("sm", "md", "lg", "xl")) -> dict[str, bytes]:
    """Every size of one image from one decode: the same bytes four separate generate_thumbnail_bytes
    calls give, for a quarter of the decoding. Blocking. {} when the file cannot be read."""
    try:
        img = _decoded(src)
        return {size: _webp(img, size) for size in sizes}
    except Exception:
        return {}


def _resolve_ffmpeg() -> str | None:
    """Return a usable ffmpeg executable path, or None if not found."""
    import shutil
    settings = get_settings()
    if settings.ffmpeg_path and Path(settings.ffmpeg_path).exists():
        return settings.ffmpeg_path
    # Fall back to ffmpeg on system PATH
    found = shutil.which("ffmpeg")
    return found  # None if not found anywhere


def _resolve_ffprobe() -> str | None:
    """ffprobe next to the resolved ffmpeg (same install), else on PATH."""
    import shutil
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        return None
    sibling = Path(ffmpeg).with_name("ffprobe" + Path(ffmpeg).suffix)
    return str(sibling) if sibling.exists() else shutil.which("ffprobe")


def browser_playable_video(src: Path) -> bool:
    """True for H.264 in an MP4 container with AAC/MP3 (or no) audio — what
    every Chromium build, and so the pywebview window, plays natively.
    Blocking (ffprobe, ~50 ms); call via run_in_executor."""
    import json as _json
    if src.suffix.lower() not in (".mp4", ".m4v"):
        return False
    ffprobe = _resolve_ffprobe()
    if not ffprobe:
        return False
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name",
             "-of", "json", str(src)],
            capture_output=True, timeout=10,
        )
        if result.returncode != 0:
            return False
        streams = _json.loads(result.stdout).get("streams", [])
    except Exception:
        return False
    video = [s.get("codec_name") for s in streams if s.get("codec_type") == "video"]
    audio = [s.get("codec_name") for s in streams if s.get("codec_type") == "audio"]
    return video[:1] == ["h264"] and all(a in ("aac", "mp3") for a in audio)


def probe_video_duration(src: Path) -> float | None:
    """Return video duration in seconds using ffprobe, or None on failure."""
    import json as _json
    ffprobe = _resolve_ffprobe()
    if not ffprobe:
        return None
    try:
        result = subprocess.run(
            [
                ffprobe, "-v", "quiet", "-print_format", "json",
                "-show_streams", "-show_format", "-select_streams", "v:0", str(src),
            ],
            capture_output=True, timeout=15,
        )
        if result.returncode != 0:
            return None
        data = _json.loads(result.stdout)
        streams = data.get("streams", [])
        if streams and "duration" in streams[0]:
            return float(streams[0]["duration"])
        # Matroska/WebM (and some AVI) only record duration on the container.
        fmt_duration = data.get("format", {}).get("duration")
        return float(fmt_duration) if fmt_duration else None
    except Exception:
        return None


def _video_thumbnail(src: Path, dest: Path, size: str) -> Path | None:
    """Save a frame 1 s in (past a fade from black) as a WebP thumbnail; the
    first frame for clips shorter than that (phone motion clips, 0.1-0.9 s)."""
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        return None

    max_dim = SIZES[size][0]
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        for seek in ("1", "0"):
            # Seeking past the end still exits 0, leaving the temp file empty.
            result = subprocess.run(
                [
                    str(ffmpeg),
                    "-ss", seek,
                    "-i", str(src),
                    "-vframes", "1",
                    "-vf", f"scale={max_dim}:{max_dim}:force_original_aspect_ratio=decrease",
                    "-q:v", "3",
                    "-y",
                    str(tmp_path),
                ],
                capture_output=True,
                timeout=30,
            )
            if result.returncode == 0 and tmp_path.stat().st_size:
                break
        else:
            return None

        with Image.open(tmp_path) as img:
            img = img.convert("RGB")
            img.save(dest, "WEBP", quality=82, method=4)
        return dest
    except Exception:
        return None
    finally:
        tmp_path.unlink(missing_ok=True)
