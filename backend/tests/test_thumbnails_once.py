"""generate_thumbnails decodes a photo once for all four sizes and must give the very same bytes the
old way did (a separate open, rotate, shrink and WebP encode per size). The thumbnail refresh
compares a new thumbnail with the cached one, so a different encode would read as an edited photo.
No database.

Run directly: python backend/tests/test_thumbnails_once.py
"""
import io
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fernkam.thumbnails import SIZES, generate_thumbnail_bytes, generate_thumbnails  # noqa: E402

ORDER = ("sm", "md", "lg", "xl")


def old_way(src: Path, size: str):
    """generate_thumbnail_bytes as it was before: everything again for each size."""
    try:
        img = ImageOps.exif_transpose(Image.open(src))
        img.thumbnail(SIZES[size], Image.LANCZOS)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, "WEBP", quality=82, method=4)
        return buf.getvalue()
    except Exception:
        return None


def picture(w: int, h: int, mode: str = "RGB") -> Image.Image:
    rng = np.random.default_rng(w * h)
    x = np.linspace(0, 255, w, dtype=np.float32)[None, :, None]
    y = np.linspace(0, 255, h, dtype=np.float32)[:, None, None]
    a = (x * 0.5 + y * 0.5 + rng.normal(0, 12, (h, w, 3))).clip(0, 255).astype(np.uint8)
    return Image.fromarray(a).convert(mode)


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        turned = root / "turned.jpg"        # stored sideways, EXIF says turn it 90 degrees
        exif = Image.Exif()
        exif[0x0112] = 6
        picture(1600, 1000).save(turned, "JPEG", quality=90, exif=exif)
        picture(2400, 1600).save(root / "plain.jpg", "JPEG", quality=85)
        picture(700, 500, "RGBA").save(root / "small.png")                  # smaller than lg and xl
        picture(900, 600, "P").save(root / "palette.png")
        picture(900, 600, "L").save(root / "grey.tif")
        Image.fromarray((np.arange(900 * 600, dtype=np.uint32).reshape(600, 900) % 65535).astype(np.uint16)).save(
            root / "sixteen.tif")                                             # 16-bit grey
        (root / "notes.jpg").write_bytes(b"not a picture")

        for name in ("turned.jpg", "plain.jpg", "small.png", "palette.png", "grey.tif", "sixteen.tif"):
            path = root / name
            once = generate_thumbnails(path)
            for size in ORDER:
                want = old_way(path, size)
                assert once.get(size) == want, f"{name} {size}: not the bytes the old way gave"
                assert generate_thumbnail_bytes(path, size) == want, f"{name} {size}: single size changed"
            if once:
                assert set(once) == set(ORDER)

        up = Image.open(io.BytesIO(generate_thumbnails(turned)["md"]))
        assert up.size == (300, 480), f"EXIF rotation not applied: {up.size}"
        assert max(Image.open(io.BytesIO(generate_thumbnails(root / "plain.jpg")["sm"])).size) == 240
        assert list(generate_thumbnails(root / "plain.jpg", ("md",))) == ["md"]
        assert generate_thumbnails(root / "notes.jpg") == {} and generate_thumbnails(root / "gone.jpg") == {}
        assert generate_thumbnail_bytes(root / "notes.jpg", "md") is None

    print("ok - one decode, the same four thumbnails")


if __name__ == "__main__":
    main()
