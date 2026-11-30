"""Bidirectional metadata sync between image files (XMP) and the database.

DigiKam parity:
  - DB → File  : write tags, rating, caption, face regions into the file itself
                 (embedded XMP; no sidecar files are ever written)
  - File → DB  : read XMP from file and update DB (pick up external edits)
  - Conflicts  : three-way merge against photos.synced_meta (see sync_merge)

File format (DigiKam-compatible XMP):
  - XMP:Subject / XMP:HierarchicalSubject (tags)
  - XMP:Rating, XMP:Label (rating, color label)
  - XMP:Title, XMP:Description (title, caption)
  - XMP-mwg-rs:RegionInfo (face regions, MWG standard)
  - IPTC:Keywords (tags, for Lightroom compat)
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_EXIFTOOL_PATHS = [
    "/usr/bin/exiftool",
    "/usr/local/bin/exiftool",
]

_GPS_INVALID = frozenset({"undef", "undefined", "none", "n/a", ""})


def _gps_float(val) -> Optional[float]:
    """Convert exiftool GPS value to float, or None for absent / invalid values.

    Exiftool returns '' or 'undef' for GPS fields when no GPS data is present
    (even with -n flag), which would crash a NUMERIC column insert.
    """
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if s.lower() in _GPS_INVALID:
        return None
    try:
        return float(s)
    except (ValueError, TypeError):
        return None


COLOR_LABEL_FROM_NAME: dict[str, int] = {
    "red": 1, "orange": 2, "yellow": 3, "green": 4,
    "blue": 5, "purple": 6, "gray": 7, "grey": 7,
}
COLOR_LABEL_TO_NAME: dict[int, str] = {
    1: "Red", 2: "Orange", 3: "Yellow", 4: "Green",
    5: "Blue", 6: "Purple", 7: "Gray",
}


def _et() -> Optional[str]:
    from fernkam.config import get_settings
    configured = get_settings().exiftool_path
    if configured and Path(configured).exists():
        return configured
    et = shutil.which("exiftool")
    if et:
        return et
    for p in _EXIFTOOL_PATHS:
        if Path(p).exists():
            return p
    return None


def _run_et(args: list[str], timeout: int = 120) -> Optional[dict]:
    """Run exiftool and return parsed JSON output, or None on error."""
    et = _et()
    if not et:
        logger.warning("exiftool not found")
        return None
    try:
        result = subprocess.run([et, "-json", "-struct", *args],
                                capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=timeout)
        if result.returncode != 0:
            logger.warning("exiftool error: %s", result.stderr.decode(errors="replace"))
            return None
        data = json.loads(result.stdout.decode("utf-8", errors="replace"))
        return data[0] if data else {}
    except Exception as exc:
        logger.warning("exiftool exception: %s", exc)
        return None


async def read_file_metadata_async(file_path: Path) -> dict:
    """Async wrapper - runs blocking exiftool in thread executor."""
    import asyncio
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, read_file_metadata, file_path)


# ═══════════════════════════ READ FROM FILE ══════════════════════════════════

# Tag arguments requested from exiftool for a metadata read. Shared by the
# single-file and batched (stay_open) code paths so they stay identical.
_ET_TAGS: list[str] = [
    "-n",  # numeric output (no unit strings)
    # Image info
    "-ImageWidth", "-ImageHeight", "-Orientation", "-ColorComponents",
    # Dates
    "-DateTimeOriginal", "-CreateDate", "-MediaCreateDate",
    "-SubSecTimeOriginal", "-FocusShiftShooting",   # burst grouping; Nikon focus-shift stacks
    # GPS
    "-GPSLatitude", "-GPSLongitude", "-GPSAltitude",
    # File info
    "-FileSize", "-MIMEType",
    # Camera/lens
    "-Make", "-Model", "-SerialNumber",
    "-LensMake", "-LensModel", "-LensInfo",
    # Exposure
    "-ExposureTime", "-FNumber", "-ISO", "-FocalLength", "-FocalLengthIn35mmFormat",
    "-ShutterSpeedValue", "-ApertureValue", "-ExposureBiasValue",
    "-Flash", "-WhiteBalance", "-ExposureMode", "-ExposureProgram",
    "-MeteringMode", "-SceneCaptureType",
    # Color / quality
    "-ColorSpace", "-BitsPerSample",
    # XMP/IPTC tags, rating, caption
    "-Subject", "-HierarchicalSubject", "-Rating", "-Label",
    "-Title", "-Description", "-Caption-Abstract",
    "-XPTitle", "-ImageDescription",
    # Face regions (MWG)
    "-struct", "-RegionInfo",
    # Only reported when the file could not be read; see parse_exif_dict.
    "-Error",
]


_job = None  # Windows job object holding child processes; never closed on purpose


def _die_with_this_process(proc: subprocess.Popen) -> None:
    """Windows: kill `proc` when this process ends, however it ends.

    The child goes into a job object with KILL_ON_JOB_CLOSE. The job handle is
    never closed, so Windows closes it (killing the child) when this process
    exits: a clean exit, taskkill /F from the launcher, os._exit, or a crash.
    Without it, every fernKam session left its exiftool -stay_open process
    running (5 found after three days). Never raises; failing means the old
    behaviour, not a failed read.
    """
    global _job
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        if _job is None:
            class _Basic(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class _Extended(ctypes.Structure):
                _fields_ = [("Basic", _Basic), ("IoInfo", ctypes.c_ulonglong * 6),
                            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

            info = _Extended()
            info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            job = k32.CreateJobObjectW(None, None)
            # 9 = JobObjectExtendedLimitInformation
            if not job or not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise OSError(ctypes.get_last_error())
            _job = job
        if not k32.AssignProcessToJobObject(_job, int(proc._handle)):
            raise OSError(ctypes.get_last_error())
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not tie exiftool to fernKam's lifetime: %s", exc)


class ExifToolSession:
    """Persistent ``exiftool -stay_open`` process for fast batched reads.

    exiftool's process startup dominates the per-file cost; keeping one process
    alive and feeding it argfiles via stdin removes that overhead and lets us
    read many files in a single ``-execute``. Thread-safe via an internal lock
    (the stay_open pipe is a single serial channel).
    """

    def __init__(self, exiftool_path: str):
        self._et = exiftool_path
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._seq = 0

    def _ensure(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [self._et, "-stay_open", "True", "-@", "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,  # discard tag-warning noise; failures show as empty results
            bufsize=0,
        )
        _die_with_this_process(self._proc)

    def execute(self, args: list[str]) -> Optional[str]:
        """Run one exiftool command and return raw stdout text (None on failure)."""
        with self._lock:
            try:
                self._ensure()
                assert self._proc and self._proc.stdin and self._proc.stdout
                self._seq += 1
                tag = str(self._seq)
                payload = "\n".join(args) + f"\n-execute{tag}\n"
                self._proc.stdin.write(payload.encode("utf-8"))
                self._proc.stdin.flush()
                sentinel = f"{{ready{tag}}}".encode()
                out = bytearray()
                while True:
                    line = self._proc.stdout.readline()
                    if not line:
                        self._proc = None  # process died
                        return None
                    if line.strip() == sentinel:
                        break
                    out += line
                return out.decode("utf-8", errors="replace")
            except Exception as exc:
                logger.warning("exiftool stay_open error: %s", exc)
                self.close()
                return None

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.write(b"-stay_open\nFalse\n")
                proc.stdin.flush()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


_et_session: Optional[ExifToolSession] = None
_et_session_lock = threading.Lock()


def _get_et_session() -> Optional[ExifToolSession]:
    global _et_session
    et = _et()
    if not et:
        return None
    if _et_session is None:
        with _et_session_lock:
            if _et_session is None:
                _et_session = ExifToolSession(et)
    return _et_session


def _norm_sourcefile(s: str) -> str:
    """Normalise a path for matching exiftool's SourceFile output to our paths."""
    return str(s).replace("\\", "/").rstrip("/").lower()


def read_many_metadata(paths: list[Path], chunk_size: int = 100) -> dict[Path, dict]:
    """Read metadata for many files via one persistent exiftool process.

    Files are processed in chunks (one ``-execute`` per chunk, JSON-array
    output). Returns ``{Path: parsed_metadata}``. Falls back to per-file reads
    when the stay_open session is unavailable or a chunk fails to parse.
    """
    results: dict[Path, dict] = {}
    if not paths:
        return results
    session = _get_et_session()
    if session is None:
        return {p: read_file_metadata(p) for p in paths}

    for i in range(0, len(paths), chunk_size):
        chunk = paths[i:i + chunk_size]
        norm_map: dict[str, Path] = {}
        args = ["-json", *_ET_TAGS]
        for p in chunk:
            args.append(str(p))
            norm_map[_norm_sourcefile(str(p))] = p
        raw = session.execute(args)
        if not raw:
            for p in chunk:
                results[p] = read_file_metadata(p)
            continue
        try:
            data = json.loads(raw)
        except Exception:
            for p in chunk:
                results[p] = read_file_metadata(p)
            continue
        seen: set[Path] = set()
        for obj in data:
            p = norm_map.get(_norm_sourcefile(obj.get("SourceFile", "")))
            if p is None:
                continue
            results[p] = parse_exif_dict(obj, p)
            seen.add(p)
        for p in chunk:
            if p not in seen:
                results.setdefault(p, {})
    return results


async def read_many_metadata_async(paths: list[Path], chunk_size: int = 100) -> dict[Path, dict]:
    """Async wrapper - runs batched exiftool reads in a thread executor."""
    import asyncio
    from functools import partial
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, partial(read_many_metadata, paths, chunk_size))


def _as_text(val, max_len: Optional[int] = None) -> Optional[str]:
    """Coerce an exiftool value to a string safe for a text/varchar column.

    exiftool returns raw JSON types, so a field that is *usually* text can come
    back as a number (a TIFF whose Title is the bare value -7877) or as a list
    (repeated tags). Passing those straight to asyncpg raises DataError
    ("expected str, got int") and aborts the whole photo insert, so the file
    silently never gets catalogued.
    """
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        val = ", ".join(str(v) for v in val if v is not None)
    elif not isinstance(val, str):
        val = str(val)
    val = val.strip()
    if not val:
        return None
    return val[:max_len] if max_len else val


def parse_exif_dict(meta: dict, file_path: Path) -> dict:
    """Convert a raw exiftool JSON object into fernKam's structured metadata.

    Returns {} when exiftool could not read the file (it reports an object
    carrying only "Error"). Callers treat {} as "unknown", which matters: read
    as real metadata, it would look like a file with every field cleared.
    """
    if meta is None or meta.get("Error"):
        return {}

    # Tags
    subj = meta.get("Subject") or []
    if isinstance(subj, str):
        subj = [subj]
    hier = meta.get("HierarchicalSubject") or []
    if isinstance(hier, str):
        hier = [hier]

    # Rating
    rating_raw = meta.get("Rating")
    rating = int(rating_raw) if rating_raw is not None else None

    # Color label
    label_raw = (meta.get("Label") or "").lower()
    color_label = COLOR_LABEL_FROM_NAME.get(label_raw)

    # Face regions (MWG)
    faces = []
    region_info = meta.get("RegionInfo") or {}
    region_list = region_info.get("RegionList") or []
    for r in region_list:
        area = r.get("Area") or {}
        faces.append({
            "name": r.get("Name", ""),
            "type": r.get("Type", "Face"),
            "cx": float(area.get("X", 0)),
            "cy": float(area.get("Y", 0)),
            "nw": float(area.get("W", 0)),
            "nh": float(area.get("H", 0)),
        })

    file_mtime = datetime.fromtimestamp(file_path.stat().st_mtime, tz=timezone.utc)

    # Parse taken_at from EXIF date fields
    taken_at = None
    for date_field in ["DateTimeOriginal", "CreateDate", "MediaCreateDate", "TrackCreateDate"]:
        raw = meta.get(date_field)
        if raw:
            try:
                taken_at = datetime.strptime(str(raw)[:19], "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc)
                break
            except (ValueError, TypeError):
                pass

    # File size: try exiftool first, then stat
    file_size_raw = meta.get("FileSize")
    file_size = int(file_size_raw) if file_size_raw is not None else None
    if file_size is None:
        try:
            file_size = file_path.stat().st_size
        except OSError:
            pass

    # Camera make/model — cameras.make/model/serial are String(128), so coerce
    # non-string exiftool values and clamp the length (see _as_text).
    camera_make = _as_text(meta.get("Make") or meta.get("DeviceManufacturer"), 128)
    camera_model = _as_text(meta.get("Model") or meta.get("DeviceModelName"), 128)
    camera_serial = _as_text(meta.get("SerialNumber") or meta.get("CameraSerialNumber"), 128)
    camera_info = {"make": camera_make, "model": camera_model, "serial": camera_serial} if (camera_make or camera_model) else None

    # Lens make/model — lenses.make/model are String(128).
    lens_make = _as_text(meta.get("LensMake"), 128)
    lens_model = _as_text(meta.get("LensModel") or meta.get("Lens") or meta.get("LensInfo"), 128)
    lens_info = {"make": lens_make, "model": lens_model} if (lens_make or lens_model) else None

    # Build structured exif snapshot (omit large/binary fields)
    _SKIP = {"SourceFile", "ExifToolVersion", "FilePermissions", "ThumbnailImage",
             "PreviewImage", "JpgFromRaw", "OtherImage", "ICC_Profile"}
    exif_dump = {k: v for k, v in meta.items() if k not in _SKIP and not isinstance(v, (bytes, bytearray))}

    return {
        "tags": list(subj),
        "tag_paths": [h.replace("|", "/") for h in hier],
        "rating": rating,
        "color_label": color_label,
        # photos.title/caption are Text (unbounded) but still must be str —
        # a numeric Title in a TIFF was aborting the whole insert.
        "title": _as_text(meta.get("Title") or meta.get("XPTitle")),
        "caption": _as_text(meta.get("Description") or meta.get("ImageDescription") or meta.get("Caption-Abstract")),
        "faces": faces,
        "img_w": meta.get("ImageWidth") or meta.get("ExifImageWidth"),
        "img_h": meta.get("ImageHeight") or meta.get("ExifImageHeight"),
        "width": meta.get("ImageWidth") or meta.get("ExifImageWidth"),
        "height": meta.get("ImageHeight") or meta.get("ExifImageHeight"),
        "file_size": file_size,
        "taken_at": taken_at,
        "latitude": _gps_float(meta.get("GPSLatitude")),
        "longitude": _gps_float(meta.get("GPSLongitude")),
        "altitude": _gps_float(meta.get("GPSAltitude")),
        "orientation": meta.get("Orientation"),
        "camera": camera_info,
        "lens": lens_info,
        "exif": exif_dump,
        "file_mtime": file_mtime,
    }


def read_file_metadata(file_path: Path) -> dict:
    """Read all relevant metadata from a file via exiftool.

    Returns a dict with keys:
      tags: list[str]
      tag_paths: list[str]   (hierarchical, pipe-separated)
      rating: int | None
      color_label: int | None
      title: str | None
      caption: str | None
      faces: list[{name, cx, cy, nw, nh}]  (normalized MWG coords)
      img_w: int | None
      img_h: int | None
      file_mtime: datetime
    """
    meta = _run_et([*_ET_TAGS, str(file_path)])
    if meta is None:
        return {}
    return parse_exif_dict(meta, file_path)


# ═══════════════════════════ WRITE TO FILE ═══════════════════════════════════

def write_file_metadata(
    file_path: Path,
    *,
    tags: Optional[list[str]] = None,
    tag_paths: Optional[list[str]] = None,
    rating: Optional[int] = None,
    color_label: Optional[int] = None,
    title: Optional[str] = None,
    caption: Optional[str] = None,
    faces: Optional[list[dict]] = None,   # {name, x, y, w, h} pixel coords
    img_w: Optional[int] = None,
    img_h: Optional[int] = None,
) -> bool:
    """Write metadata to file via exiftool. Returns True on success."""
    et = _et()
    if not et:
        return False

    payload: dict = {"SourceFile": str(file_path)}

    if tags is not None:
        payload["Subject"] = tags
        payload["Keywords"] = tags
        if tag_paths:
            payload["HierarchicalSubject"] = [t.replace("/", "|") for t in tag_paths]

    if rating is not None:
        payload["Rating"] = max(0, min(5, rating))
        payload["RatingPercent"] = max(0, min(5, rating)) * 20

    if color_label is not None:
        payload["Label"] = COLOR_LABEL_TO_NAME.get(color_label, "")

    if title is not None:
        payload["Title"] = title

    if caption is not None:
        payload["Description"] = caption
        payload["Caption-Abstract"] = caption

    if faces is not None and img_w and img_h:
        region_list = []
        for f in faces:
            if None in (f.get("x"), f.get("y"), f.get("w"), f.get("h")):
                continue
            cx = round((f["x"] + f["w"] / 2) / img_w, 6)
            cy = round((f["y"] + f["h"] / 2) / img_h, 6)
            nw = round(f["w"] / img_w, 6)
            nh = round(f["h"] / img_h, 6)
            entry: dict = {
                "Area": {"X": cx, "Y": cy, "W": nw, "H": nh, "Unit": "normalized"},
                "Type": "Face",
            }
            if f.get("name"):
                entry["Name"] = f["name"]
            region_list.append(entry)
        payload["RegionInfo"] = {
            "AppliedToDimensions": {"W": img_w, "H": img_h, "Unit": "pixel"},
            "RegionList": region_list,
        }

    _clear_stale_tmp([str(file_path)])
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            json.dump([payload], fh, ensure_ascii=False)

        result = subprocess.run(
            [et, "-overwrite_original", f"-json={tmp_path}", str(file_path)],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=30,
        )
        if result.returncode != 0:
            logger.warning("exiftool write failed for %s: %s",
                           file_path.name,
                           result.stderr.decode(errors="replace"))
            return False
        return True
    except Exception as exc:
        logger.warning("exiftool write exception for %s: %s", file_path.name, exc)
        return False
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


# ═══════════════════════════ BATCH HELPERS ═══════════════════════════════════

def hierarchical_names(path: str, names: dict[str, str]) -> str:
    """A tag's keyword path for the file, "Wildlife/Frogs/Cope's Gray Treefrog (...)", from its
    ancestors' names instead of the database's ltree labels ("Cope_s_Gray_Treefrog__..."), so
    digiKam, Lightroom and Windows show the real names. A level keeps its label unless the name
    reads back to exactly that label (sync_merge.tag_key), and a name holding the separators "/" or
    "|" always keeps it: reading the file then gives the same tag, never a second one."""
    from fernkam.sync_merge import ltree_label

    labels = path.split(".")
    out = []
    for i, label in enumerate(labels):
        name = (names.get(".".join(labels[: i + 1])) or "").strip()
        out.append(name if name and "/" not in name and "|" not in name and ltree_label(name) == label else label)
    return "/".join(out)


async def tag_names_for(db, tags: list) -> dict[str, str]:
    """{ltree path: name} for each level of these tags' paths: what hierarchical_names needs."""
    from sqlalchemy import text

    prefixes: set[str] = set()
    for t in tags:
        labels = str(t.path).split(".")
        prefixes.update(".".join(labels[: i + 1]) for i in range(len(labels)))
    if not prefixes:
        return {}
    rows = await db.execute(text("SELECT path::text, name FROM tags WHERE path::text = ANY(:p)"), {"p": sorted(prefixes)})
    return {r[0]: r[1] for r in rows}


def build_photo_payload(photo, tags: list, faces: list, path_names: Optional[dict[str, str]] = None) -> Optional[dict]:
    """Build an exiftool JSON payload dict for one photo.

    Returns None if the source file does not exist.
    Named faces (confirmed + DigiKam-imported region_name) are written as
    MWG-RS regions so DigiKam reads them back correctly.
    """
    from fernkam.thumbnails import photo_disk_path

    src = photo_disk_path(photo.album_path, photo.filename)
    if not src.exists():
        return None

    payload: dict = {"SourceFile": str(src)}

    tag_names = [t.name for t in tags]
    tag_paths = [hierarchical_names(str(t.path), path_names) if path_names is not None else str(t.path).replace(".", "/")
                 for t in tags]

    # Merge confirmed person names into Subject/HierarchicalSubject (DigiKam style)
    for f in faces:
        if f.x is None:
            continue
        person_name = f.person_tag.name if f.person_tag else (f.region_name or "")
        if person_name and person_name not in tag_names:
            tag_names.append(person_name)
            tag_paths.append(f"People/{person_name}")

    # What the file held at the last read/write (sync_merge). A field fernKam
    # has emptied must be cleared in the file too, or the old value survives
    # every write-back. Only fields the file actually has are cleared, so files
    # without, say, a title don't gain an empty one. exiftool's JSON import
    # cannot delete a tag: "" leaves an empty value (read back as none), an
    # empty list removes a list tag, and None would write the text "null".
    in_file = getattr(photo, "synced_meta", None) or {}

    if tag_names:
        payload["Subject"] = tag_names
        payload["Keywords"] = tag_names
        payload["HierarchicalSubject"] = [t.replace("/", "|") for t in tag_paths]
    elif in_file.get("tags"):
        payload["Subject"] = payload["Keywords"] = payload["HierarchicalSubject"] = []

    # Research keywords (Latin name, family, "herps", state ...) go in the flat keyword fields only.
    # Tags are read back from HierarchicalSubject, so they never return as tags; without it they would.
    research = getattr(photo, "research", None) or {}
    if tag_names and research.get("keywords"):
        have = {n.lower() for n in tag_names}
        payload["Subject"] = payload["Keywords"] = tag_names + [k for k in research["keywords"] if k.lower() not in have]
    for field, value in (research.get("dwc") or {}).items():   # Darwin Core: scientific name, family, county ...
        payload[f"XMP-dwc:{field}"] = value

    if photo.rating is not None and photo.rating >= 0:
        payload["Rating"] = max(0, min(5, photo.rating))
        payload["RatingPercent"] = max(0, min(5, photo.rating)) * 20

    if photo.color_label:
        payload["Label"] = COLOR_LABEL_TO_NAME.get(photo.color_label, "")
    elif in_file.get("color_label"):
        payload["Label"] = ""

    if photo.title:
        payload["Title"] = photo.title
    elif in_file.get("title"):
        payload["Title"] = ""

    if photo.caption:
        payload["Description"] = photo.caption
        payload["Caption-Abstract"] = photo.caption
    elif in_file.get("caption"):
        payload["Description"] = payload["Caption-Abstract"] = ""

    # Face regions: DigiKam stops reading at the first entry with empty Name,
    # so only write faces that have a name.
    img_w = photo.width or 0
    img_h = photo.height or 0
    face_regions = []
    for f in faces:
        if f.x is None or not img_w or not img_h:
            continue
        person_name = f.person_tag.name if f.person_tag else (f.region_name or "")
        if not person_name.strip():
            continue
        cx = round((f.x + f.w / 2) / img_w, 6)
        cy = round((f.y + f.h / 2) / img_h, 6)
        nw = round(f.w / img_w, 6)
        nh = round(f.h / img_h, 6)
        face_regions.append({
            "Area": {"X": cx, "Y": cy, "W": nw, "H": nh, "Unit": "normalized"},
            "Type": "Face",
            "Name": person_name,
        })

    if face_regions:
        payload["RegionInfo"] = {
            "AppliedToDimensions": {"W": img_w, "H": img_h, "Unit": "pixel"},
            "RegionList": face_regions,
        }

    return payload


def _clear_stale_tmp(sources: list[str], min_age_s: float = 600) -> None:
    """Remove "<file>_exiftool_tmp" left by a write that was cut off (fernKam closed mid-file):
    exiftool refuses to write a file while one exists. Only beside an intact original, and only
    an old one, so a write still running is never touched."""
    now = time.time()
    for src in sources:
        tmp = src + "_exiftool_tmp"
        try:
            if os.path.exists(src) and now - os.path.getmtime(tmp) > min_age_s:
                os.remove(tmp)
                logger.info("removed a leftover %s", tmp)
        except OSError:   # none there (the usual case), or in use
            pass


def write_metadata_batch(payloads: list[dict]) -> tuple[list[str], dict[str, str]]:
    """Write metadata for a batch of photos in a single exiftool call.

    Each payload must be a dict with a "SourceFile" key and whatever XMP fields
    should be written.  One exiftool process handles the whole batch, which
    amortises the ~200 ms startup overhead over many files.

    Returns (written SourceFiles, {failed SourceFile: reason}). exiftool exits
    non-zero if *any* file fails; that used to mark the whole batch failed, so
    the good files stayed "needs sync" and were rewritten every pass. `-efile`
    makes exiftool list exactly the files it could not write.
    """
    sources = [p["SourceFile"] for p in payloads]
    et = _et()
    if not et:
        return [], {src: "exiftool not found" for src in sources}
    if not payloads:
        return [], {}
    _clear_stale_tmp(sources)

    # `-json=FILE` alone only supplies tag values — exiftool still needs the
    # target files as arguments (matched back to each JSON entry by its
    # SourceFile key). Passed via an `-@` argfile rather than the command
    # line directly, since a batch of long library paths can exceed Windows'
    # ~32k command-line length limit.
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".json")
    argfile_fd, argfile_path = tempfile.mkstemp(suffix=".args")
    errfile_fd, errfile_path = tempfile.mkstemp(suffix=".err")
    os.close(errfile_fd)
    os.unlink(errfile_path)  # exiftool creates it only if something failed
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            json.dump(payloads, fh, ensure_ascii=False)

        with os.fdopen(argfile_fd, "w", encoding="utf-8") as afh:
            afh.write("-overwrite_original\n")
            afh.write(f"-json={tmp_path}\n")
            afh.write(f"-efile\n{errfile_path}\n")
            for src in sources:
                afh.write(f"{src}\n")

        # Rewriting a big TIFF on a hard drive takes seconds and a batch holds
        # up to 200 files: allow 1 s per 10 MB, at least 5 min. A flat 5 min
        # killed exiftool mid-file on batches of film scans, leaving
        # "<file>_exiftool_tmp" behind, after which every write to it failed.
        size = sum(os.path.getsize(s) for s in sources if os.path.exists(s))
        try:
            result = subprocess.run(
                [et, "-@", argfile_path],
                capture_output=True, stdin=subprocess.DEVNULL, timeout=max(300, size / 10e6),
            )
        except subprocess.TimeoutExpired:
            # Killed mid-file: its partial copy would block the next pass.
            for src in sources:
                if os.path.exists(src):   # the original is replaced only after a full write
                    try:
                        os.remove(src + "_exiftool_tmp")
                    except OSError:
                        pass
            logger.warning("exiftool batch write timed out (%d files, %.1f GB)", len(sources), size / 1e9)
            return [], {src: "timed out; will retry" for src in sources}
        stderr = result.stderr.decode(errors="replace")
        if result.returncode == 0:
            return sources, {}

        failed_names: set[str] = set()
        try:
            with open(errfile_path, encoding="utf-8", errors="replace") as fh:
                failed_names = {_norm_sourcefile(line.strip()) for line in fh if line.strip()}
        except OSError:
            pass
        if not failed_names:
            # Non-zero exit but no per-file errors (bad JSON, exiftool crash):
            # nothing can be trusted as written.
            logger.warning("exiftool batch write failed (%d files): %s", len(payloads), stderr[:500])
            return [], {src: stderr.strip()[:200] or f"exiftool exit {result.returncode}" for src in sources}

        # "Error: <reason> - <file>" lines, for telling the user why.
        reasons: dict[str, str] = {}
        for line in stderr.splitlines():
            if line.startswith("Error:") and " - " in line:
                msg, _, name = line[len("Error:"):].rpartition(" - ")
                reasons[_norm_sourcefile(name.strip())] = msg.strip()
        written = [src for src in sources if _norm_sourcefile(src) not in failed_names]
        failed = {src: reasons.get(_norm_sourcefile(src), "write failed")
                  for src in sources if _norm_sourcefile(src) in failed_names}
        for src, why in failed.items():
            logger.warning("exiftool could not write %s: %s", src, why)
        return written, failed
    except Exception as exc:
        logger.warning("exiftool batch write exception: %s", exc)
        return [], {src: str(exc) for src in sources}
    finally:
        for p in (tmp_path, argfile_path, errfile_path):
            try:
                os.unlink(p)
            except OSError:
                pass


def _current_stats(paths: list[str]) -> dict[str, tuple[datetime, int]]:
    """Blocking: on-disk (mtime, size) of each path that still exists."""
    out: dict[str, tuple[datetime, int]] = {}
    for p in paths:
        try:
            st = os.stat(p)
            out[p] = (datetime.fromtimestamp(st.st_mtime, tz=timezone.utc), st.st_size)
        except OSError:
            pass
    return out


async def mark_files_synced(db, written: list[tuple[int, str]]) -> None:
    """Record a successful XMP write-back for (photo_id, file path) pairs.

    Clears the dirty flag and stores each file's *new* mtime as
    file_modified_at_sync. Without the mtime, every written file looked
    externally modified to the next library scan, which re-read it with
    exiftool and copied its fields back over the database — reverting any
    rating or caption changed in the app since the write-back.

    Also reads each file back and stores what it now holds as the merge
    ancestor (synced_meta), so the next scan can tell a later edit by another
    program from what fernKam just wrote. Does not commit.
    """
    import asyncio
    from sqlalchemy import text
    from fernkam.sync_merge import file_state

    if not written:
        return
    loop = asyncio.get_running_loop()
    paths = [path for _, path in written]
    stats = await loop.run_in_executor(None, _current_stats, paths)
    read_back = await loop.run_in_executor(None, read_many_metadata, [Path(p) for p in paths])
    # Writing metadata into a file changes its bytes; keep sha256 current for
    # duplicate detection and move matching.
    from fernkam.importers.filesystem import _sha256_path
    digests = await asyncio.gather(*[loop.run_in_executor(None, _sha256_path, Path(p)) for p in paths])
    now = datetime.now(timezone.utc)
    params = []
    for (pid, path), digest in zip(written, digests):
        meta = read_back.get(Path(path))
        mtime, size = stats.get(path, (None, None))
        params.append({"pid": pid, "mt": mtime, "size": size, "now": now, "sha": digest,
                       "snap": json.dumps(file_state(meta)) if meta else None})
    await db.execute(text(
        "UPDATE photos SET meta_synced_at = :now, file_sync_dirty = false, "
        "file_modified_at_sync = COALESCE(:mt, file_modified_at_sync), "
        "file_size = COALESCE(:size, file_size), sha256 = COALESCE(:sha, sha256), "
        "synced_meta = COALESCE(CAST(:snap AS jsonb), synced_meta) WHERE id = :pid"
    ), params)


# ═══════════════════════════ DB ↔ FILE SYNC ══════════════════════════════════

class SyncResult:
    def __init__(self) -> None:
        self.photos_processed = 0
        self.tags_updated = 0
        self.faces_updated = 0
        self.errors: list[str] = []

    def __repr__(self) -> str:
        return (f"SyncResult(photos={self.photos_processed}, "
                f"tags={self.tags_updated}, faces={self.faces_updated}, "
                f"errors={len(self.errors)})")


