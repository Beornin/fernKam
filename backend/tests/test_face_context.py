"""Face Review's whole-photo view: the box lands on the face, also when the photo is stored sideways.

Run: PYTHONPATH=src python tests/test_face_context.py
"""
from io import BytesIO

from PIL import Image

from fernkam.api.routers.media import _boxed

buf = BytesIO()
Image.new("RGB", (720, 960), (90, 90, 90)).save(buf, "WEBP")   # an upright 3:4 preview

for stored in [(3000, 4000), (4000, 3000)]:   # stored upright, or sideways and turned to be shown
    # a face at x 600-900, y 2000-2300 of the 3000x4000 picture as shown: 72-108, 240-276 at 360x480
    im = Image.open(BytesIO(_boxed(buf.getvalue(), (600, 2000, 300, 300), stored, 480))).convert("RGB")
    assert im.size == (360, 480), im.size
    for x, y in [(70, 258), (109, 258), (90, 238), (90, 277)]:   # left, right, top, bottom edges
        r, g, b = im.getpixel((x, y))
        assert r > 180 and g > 140 and b < 120, (stored, (x, y), (r, g, b))
    assert all(abs(c - 90) < 12 for c in im.getpixel((90, 258))), "the face itself is left alone"
    assert all(abs(c - 90) < 12 for c in im.getpixel((200, 100))), "nothing else is drawn"

print("ok - the whole-photo view boxes the right spot, upright or sideways")
