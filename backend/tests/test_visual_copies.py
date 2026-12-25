"""Duplicates: a copy of another size, crop or brightness matches and another picture does not;
only a re-save or resize counts as plain; a shot's RAW, TIFF and JPEG are never copies; the best
of a bunch is kept and only sure copies are offered; the library view leaves out other frames,
edits and what is on Flickr. Run: PYTHONPATH=src python tests/test_visual_copies.py"""
import random
from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageEnhance

from fernkam.services.lookalikes import comparable, frames, group, picture, same_picture


def scene(seed: int, moved: int = 0) -> Image.Image:
    """A busy made-up photo; `moved` slides one big shape, as between two frames of a burst."""
    rnd = random.Random(seed)
    im = Image.new("RGB", (1600, 1200), (90, 110, 90))
    d = ImageDraw.Draw(im)
    for _ in range(220):
        x, y, w, h = rnd.randrange(1600), rnd.randrange(1200), rnd.randrange(20, 160), rnd.randrange(20, 160)
        colour = tuple(rnd.randrange(256) for _ in range(3))
        (d.rectangle if rnd.random() < 0.5 else d.ellipse)([x, y, x + w, y + h], fill=colour)
    d.ellipse([200 + moved, 250, 900 + moved, 950], fill=(230, 200, 40), outline=(0, 0, 0), width=14)
    return im


def thumb(im: Image.Image, fmt: str = "WEBP", quality: int = 82) -> tuple:
    im = im.copy()
    im.thumbnail((480, 480), Image.LANCZOS)
    out = BytesIO()
    im.save(out, fmt, quality=quality)
    return picture(out.getvalue())


def test_copies_match() -> None:
    original = scene(1)
    shot = Image.new("RGB", (1080, 2340))   # the photo on a phone screen, black above and below
    shot.paste(original.resize((1080, 810)), (0, 760))
    ImageDraw.Draw(shot).rectangle([40, 40, 400, 90], fill=(220, 220, 220))
    copies = {   # name: (the copy, is it a plain re-save or resize)
        "smaller and re-saved": (thumb(original.resize((640, 480)), "JPEG", 55), True),
        "cropped": (thumb(original.crop((160, 120, 1440, 1080))), False),
        "brightened": (thumb(ImageEnhance.Contrast(ImageEnhance.Brightness(original).enhance(1.25)).enhance(1.1)), False),
        "screenshot": (thumb(shot), False),
    }
    for name, (copy, plain) in copies.items():
        for a, b in ((copy, thumb(original)), (thumb(original), copy)):
            score, was_plain = same_picture(a, b)
            assert score >= 0.97 and was_plain == plain, f"{name}: {score:.3f} {was_plain}"
    assert same_picture(thumb(scene(2)), thumb(original))[0] < 0.9
    score, plain = same_picture(thumb(scene(1, moved=260)), thumb(original))
    assert score < 0.97 and not plain, "something moved"


def test_plain_pictures() -> None:
    """Nothing to line up: judged whole."""
    sky = Image.linear_gradient("L").resize((1200, 900)).convert("RGB")
    assert same_picture(thumb(sky), thumb(sky.resize((600, 450)), "JPEG", 70))[0] >= 0.97
    assert same_picture(thumb(sky), thumb(Image.new("RGB", (1200, 900), (30, 60, 200))))[0] == 0.0
    for size in (30, 90):   # the same sky with a small bird elsewhere in it: not a plain copy
        birds = [sky.copy(), sky.copy()]
        for im, x in zip(birds, (300, 800)):
            ImageDraw.Draw(im).polygon([(x, 400), (x + size, 400 + size // 3), (x + size // 3, 400 + size // 2)],
                                       fill=(20, 20, 20))
        assert not same_picture(thumb(birds[0]), thumb(birds[1]))[1], size


def photo(id: int, path: str, *, w: int = 4000, secs: int = 0, sha: str = "", **more) -> SimpleNamespace:
    folder, name = path.rsplit("/", 1)
    return SimpleNamespace(**{
        "id": id, "album_path": folder, "filename": name, "width": w, "height": w * 3 // 4,
        "taken_at": datetime(2026, 5, 1, 12) + timedelta(seconds=secs), "sha256": sha or f"sha{id}",
        "stack_id": None, "file_size": w * 500, "tagged": False, "faces": False, "on_flickr": False, **more})


def test_which_are_offered() -> None:
    big = thumb(scene(1))
    small = thumb(scene(1).resize((640, 480)), "JPEG", 70)
    meta = {p.id: p for p in (
        photo(1, "Portfolio/Birds/heron.jpg"),
        photo(2, "Portfolio/Birds/heron.tif"),                         # a version, wanted
        photo(3, "AB_TO_SORT/dump/IMG_1.jpg", sha="sha1"),             # the same file again
        photo(4, "AC_SORTED/2026/05/IMG_1 small.jpg", w=1600),         # a smaller copy of it
        photo(5, "AC_SORTED/2026/05/later.jpg", w=1600, secs=4),       # a burst frame
    )}
    assert not comparable(meta[1], meta[2]) and comparable(meta[1], meta[3])
    assert not comparable(meta[2], photo(6, "Portfolio/Birds/heron.nef"))
    pic = {1: big, 3: big, 4: small, 5: small}.get
    scores = {pair: (0.99, True) for pair in ((1, 4), (1, 5), (3, 4), (3, 5), (4, 5))} | {(1, 3): (1.0, True)}
    staging = group("staging", meta, scores, pic)
    assert [g["keep"] for g in staging] == [3], staging   # most pixels of the staged ones
    assert {e[0]: e[1] for e in staging[0]["extras"]} == {4: "smaller", 5: "check"}, staging
    incoming = group("incoming", meta, scores, pic)
    assert [g["keep"] for g in incoming] == [1]           # the filed one stays; no burst frame
    assert [(e[0], e[1]) for e in incoming[0]["extras"]] == [(3, "identical"), (4, "smaller")], incoming
    assert group("library", meta, scores, pic) == []
    # a photo with a named face is never offered up for one without
    meta[4].faces = True
    assert {e[0]: e[1] for e in group("incoming", meta, scores, pic)[0]["extras"]}[4] == "check"
    # a staged copy goes to the filed picture it is a plain copy of, not to a bigger look-alike
    meta = {p.id: p for p in (photo(1, "Portfolio/a.jpg"), photo(2, "Portfolio/a-cropped.jpg", w=1600),
                              photo(3, "AB_TO_SORT/x.jpg", w=1600))}
    found = group("incoming", meta, {(1, 3): (0.99, False), (2, 3): (0.99, True)}, {1: big, 2: small, 3: small}.get)
    assert [(g["keep"], [e[0] for e in g["extras"]]) for g in found] == [(2, [3])], found


def test_library_shows_true_repeats_only() -> None:
    big = thumb(scene(1))
    small = thumb(scene(1).resize((640, 480)), "JPEG", 70)
    meta = {p.id: p for p in (
        photo(1, "Ordered by Dates/2026/_DSC0012.jpg"),
        photo(2, "Ordered by Dates/2026/_DSC0013.jpg"),                  # the next frame
        photo(3, "Ordered by Dates/2026/shared.jpg", w=1600),            # a resized copy
        photo(4, "Ordered by Dates/2026/heron-web.jpg", w=1600, on_flickr=True),
        photo(5, "Ordered by Dates/2026/heron-edit.jpg", w=1600),        # an edit: not plain
        photo(8, "Portfolio/frog.tif"),                                   # an original...
        photo(9, "Portfolio/frog for flickr.tif", w=1600, on_flickr=True),  # ...and its Flickr copy
    )}
    assert frames(meta[1], meta[2]) and not frames(photo(6, "a/photo (1).jpg"), photo(7, "a/photo (2).jpg"))
    assert frames(photo(6, "a/_5_I8263-CR3.jpg"), photo(7, "a/_5_I8264-CR3.jpg"))
    pic = {1: big, 2: big, 3: small, 4: small, 5: small, 8: big, 9: small}.get
    scores = {(1, 2): (0.99, True), (1, 3): (0.99, True), (1, 4): (0.99, True), (1, 5): (0.99, False),
              (8, 9): (0.99, True)}
    library = group("library", meta, scores, pic)
    assert [(g["keep"], [e[:2] for e in g["extras"]]) for g in library] == [(1, [[3, "smaller"]])], library


if __name__ == "__main__":
    test_copies_match()
    test_plain_pictures()
    test_which_are_offered()
    test_library_shows_true_repeats_only()
    print("ok")
