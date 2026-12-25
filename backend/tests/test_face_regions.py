"""A face region in a file sits on the image as stored; fernKam's face boxes sit on the picture as
shown (face detection, crops, the viewer). For every EXIF Orientation, a black box drawn on the
stored pixels must come out where Pillow shows it (exif_transpose, as thumbnails are drawn), and
writing the box back must give the file's region again. No database.

Run directly: python backend/tests/test_face_regions.py
"""
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image, ImageDraw, ImageOps

from fernkam.metadata_sync import box_to_region, face_name, region_to_box

W, H = 60, 40                    # stored size
BOX = (10, 5, 22, 13)            # stored pixels, x0 y0 x1 y1 (exclusive)
REGION = ((BOX[0] + BOX[2]) / 2 / W, (BOX[1] + BOX[3]) / 2 / H, (BOX[2] - BOX[0]) / W, (BOX[3] - BOX[1]) / H)


def shown_box(orientation: int) -> tuple[int, int, int, int]:
    img = Image.new("L", (W, H), 255)
    ImageDraw.Draw(img).rectangle((BOX[0], BOX[1], BOX[2] - 1, BOX[3] - 1), fill=0)
    exif = img.getexif()
    exif[0x0112] = orientation
    buf = BytesIO()
    img.save(buf, "PNG", exif=exif.tobytes())
    x0, y0, x1, y1 = ImageOps.invert(ImageOps.exif_transpose(Image.open(buf))).getbbox()
    return x0, y0, x1 - x0, y1 - y0


def test_regions_follow_orientation() -> None:
    for o in range(1, 9):
        got = region_to_box(*REGION, o, W, H)
        want = shown_box(o)
        assert all(abs(g - w) <= 1 for g, w in zip(got, want)), (o, got, want)
        back = box_to_region(*got, o, W, H)
        assert all(abs(b - r) < 0.02 for b, r in zip(back, REGION)), (o, back, REGION)


def test_region_written_on_the_shown_picture_is_kept() -> None:
    # AppliedToDimensions = the shown size of a sideways photo: already on the shown picture.
    assert region_to_box(0.5, 0.25, 0.1, 0.1, 6, 4000, 3000, applied=(3000, 4000)) == (1350, 800, 300, 400)


def test_only_confirmed_names_go_into_the_file() -> None:
    face = lambda status, person, region=None: SimpleNamespace(status=status, person_tag=person and SimpleNamespace(name=person), region_name=region)
    assert face_name(face("confirmed", "Alice")) == "Alice"
    assert face_name(face("suggested", "Alice")) == face_name(face("unconfirmed", None)) == "", "a guess is not a name"
    assert face_name(face("unknown", None, " Bob ")) == "Bob", "named by the program that wrote the region"


if __name__ == "__main__":
    test_regions_follow_orientation()
    test_region_written_on_the_shown_picture_is_kept()
    test_only_confirmed_names_go_into_the_file()
    print("ok")
