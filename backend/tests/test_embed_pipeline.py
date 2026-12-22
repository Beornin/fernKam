"""embed_chunks keeps the GPU busy: it reads and preprocesses the next chunks while this one runs and
writes this one's rows while the next runs, and still gives every readable photo its own vector,
counts the unreadable ones, stops when cancelled and never leaves a write running after an error.
No database, no GPU (stand-in functions with delays).

Run directly: python backend/tests/test_embed_pipeline.py
"""
import asyncio
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fernkam import embed_index, indexing  # noqa: E402
from fernkam.api.routers import semantic  # noqa: E402

BAD = {3, 17, 18}   # photos that cannot be read


def rows(n=40):
    return [(i, "/a", f"{i}.jpg") for i in range(n)]


def stand_ins(decode_s=0.0, gpu_s=0.0, write_s=0.0, fail_at=None):
    written, calls = {}, {"infer": 0, "write": 0, "inferring": 0, "overlap": 0}

    def load(pid, album, fname, size):
        return None if pid in BAD else pid

    def prepare(images):
        time.sleep(decode_s)
        keep = [i for i, im in enumerate(images) if im is not None]
        return (np.array([[images[i]] for i in keep], dtype=np.float32) if keep else None), keep

    def infer(x, n):
        calls["infer"] += 1
        if fail_at is not None and calls["infer"] == fail_at:
            raise RuntimeError("out of GPU memory")
        time.sleep(gpu_s)
        assert len(x) == n
        return x * 2

    async def write(chunk, keep, vecs):
        calls["write"] += 1
        await asyncio.sleep(write_s)
        for i, v in zip(keep, vecs):
            written[chunk[i][0]] = float(v[0])

    return load, prepare, infer, write, written, calls


async def run(n=40, step=8, cancel_after=None, **delays):
    load, prepare, infer, write, written, calls = stand_ins(**delays)
    semantic.load_photo_image = load
    seen, done_at = [], 0

    async def progress(done, ok, skipped):
        seen.append((done, ok, skipped))

    async def cancelled():
        return cancel_after is not None and len(seen) >= cancel_after

    t0 = time.perf_counter()
    result = await embed_index.embed_chunks(None, rows(n), "md", step, prepare, infer, write, progress, cancelled)
    return result, written, seen, calls, time.perf_counter() - t0


def test_a_made_thumbnail_is_kept() -> None:
    """A video gets only "md" at import; SigLIP 2 reads "lg", which cost an ffmpeg run per video on
    every redo (9,234 videos in one folder, 0.40 s each). The picture is made once and kept."""
    import io
    from PIL import Image
    from fernkam import thumbnails as th

    webp = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(webp, "WEBP")
    disk, made = {}, []
    saved = th.read_thumbnail_from_disk, th.generate_thumbnail_bytes, th.write_thumbnail_to_disk
    th.read_thumbnail_from_disk = lambda pid, size: disk.get((pid, size))
    th.generate_thumbnail_bytes = lambda src, size: made.append(size) or webp.getvalue()
    th.write_thumbnail_to_disk = lambda pid, size, data: disk.__setitem__((pid, size), data)
    try:
        assert semantic.load_photo_image(7, "/a", "clip.mp4", "lg").size == (8, 8)
        assert semantic.load_photo_image(7, "/a", "clip.mp4", "lg").size == (8, 8)
        assert made == ["lg"], f"made {made}: the second look should have read it back"
        th.generate_thumbnail_bytes = lambda src, size: None   # an unreadable file is still None, and not kept
        assert semantic.load_photo_image(8, "/a", "bad.mp4", "lg") is None and (8, "lg") not in disk
    finally:
        th.read_thumbnail_from_disk, th.generate_thumbnail_bytes, th.write_thumbnail_to_disk = saved


async def main() -> None:
    indexing.set_limit(indexing.CPUS)

    # Every readable photo gets its own vector (twice its id), the others are counted.
    (ok, skipped), written, seen, calls, _ = await run()
    assert ok == 40 - len(BAD) and skipped == len(BAD), (ok, skipped)
    assert written == {i: i * 2.0 for i in range(40) if i not in BAD}, "a vector landed on the wrong photo"
    assert [d for d, _, _ in seen] == [8, 16, 24, 32, 40] and seen[-1][1:] == (ok, skipped), seen

    # A last chunk shorter than the others, and no rows at all.
    (ok, _), written, _, _, _ = await run(n=21, step=8)
    assert ok == 21 - len({3, 17, 18} & set(range(21))) and len(written) == ok
    assert (await run(n=0))[0] == (0, 0)

    # Cancelled: stops at the next chunk, and what was begun is written.
    (ok, _), written, seen, calls, _ = await run(cancel_after=2)
    assert len(seen) == 2 and calls["write"] == calls["infer"] and len(written) == ok, (seen, calls)

    # Overlap: decode, GPU and writes take turns one after another in 24 s of stand-in time on 40/8 = 5 chunks...
    d, g, w = 0.10, 0.10, 0.10
    *_, took = await run(decode_s=d, gpu_s=g, write_s=w)
    one_after_another = 5 * (d + g + w)
    assert took < one_after_another * 0.7, f"no overlap: {took:.2f}s, {one_after_another:.2f}s one after another"

    # The GPU fails mid-run: the error comes out, and no write is left running.
    try:
        await run(fail_at=3, write_s=0.2)
    except RuntimeError:
        await asyncio.sleep(0.4)
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()], "a write was left running"
    else:
        raise AssertionError("the GPU error was swallowed")

    print("ok - embedding pipeline (decode, GPU and writes overlap; every vector on its own photo)")


if __name__ == "__main__":
    test_a_made_thumbnail_is_kept()
    asyncio.run(main())
