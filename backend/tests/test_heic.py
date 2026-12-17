"""iPhone HEIC photos open like any other: a thumbnail comes out. No database.

Run directly: python backend/tests/test_heic.py
"""
import sys
import tempfile
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image

from fernkam.thumbnails import generate_thumbnail_bytes


def test_heic_thumbnail() -> None:
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "IMG_0001.HEIC"
        Image.new("RGB", (800, 600), "orange").save(src, "HEIF")
        data = generate_thumbnail_bytes(src, "md")
        assert data, "no thumbnail from a HEIC"
        assert max(Image.open(BytesIO(data)).size) <= 600


if __name__ == "__main__":
    test_heic_thumbnail()
    print("ok")
