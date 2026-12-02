"""Seeded fuzzing: corrupt videos in many ways and check what must always hold.

Damaged files may be refused, warned about, or decoded with concealed
pictures. Whatever happens, vsplit must never crash, never leave images
behind when it refuses, and every name must be a time the file stores.
"""

import random

import pytest

import rawtimes
from helpers import expected_name, make_video, read_manifest
from vsplit import VsplitError, split

pytestmark = pytest.mark.slow


def mutate(data, rng, kind):
    data = bytearray(data)
    n = len(data)
    if kind == "truncate":
        return bytes(data[:rng.randrange(n // 20, n)])
    if kind == "flip":
        for _ in range(rng.choice([1, 10, 100])):
            data[rng.randrange(n)] ^= 1 << rng.randrange(8)
        return bytes(data)
    if kind == "zero":
        o, size = rng.randrange(n), rng.choice([188, 4096, 65536])
        data[o:o + size] = bytes(len(data[o:o + size]))
        return bytes(data)
    if kind == "delete":
        o = rng.randrange(n)
        return bytes(data[:o] + data[o + rng.choice([1, 188, 4096, 50000]):])
    if kind == "repeat":
        o, size = rng.randrange(n), rng.choice([188, 4096, 50000])
        return bytes(data[:o + size] + data[o:])
    raise ValueError(kind)


SOURCES = [("h264_bf", "mp4"), ("h264_bf", "mkv"), ("h264_bf", "ts"), ("hevc", "ts"),
           ("mpeg2", "ts"), ("h264", "mov")]
KINDS = ["truncate", "flip", "zero", "delete", "repeat"]


@pytest.mark.parametrize("codec,ext", SOURCES)
@pytest.mark.parametrize("kind", KINDS)
def test_corrupted_files_never_misname_or_crash(codec, ext, kind, vids, tmp_path):
    from helpers import has_encoder
    if not has_encoder(codec):
        pytest.skip(f"this ffmpeg cannot encode {codec}")
    src = make_video(vids / f"fuzz_{codec}.{ext}", rate="25", frames=150, codec=codec)
    rng = random.Random(f"{codec}{ext}{kind}")
    for i in range(4):
        video = tmp_path / f"m{i}.{ext}"
        video.write_bytes(mutate(src.read_bytes(), rng, kind))
        out = tmp_path / f"out{i}"
        try:
            res = split(video, out, every=1)
        except VsplitError:
            assert not [p for p in out.rglob("*") if p.is_file()], "files left after refusal"
            continue
        on_disk = sorted(p.name for p in out.iterdir())
        assert on_disk == sorted([f.path.name for f in res.frames] + ["frame_times.csv"])
        times = [f.time for f in res.frames]
        assert times == sorted(set(times))
        for f, row in zip(res.frames, read_manifest(res.manifest)):
            assert f.path.stem == expected_name(f.time, 3)
            assert row["file"] == f.path.name and row["time_s"] == expected_name(f.time, 9)
        if ext == "ts" and not res.warnings:
            # unless vsplit says the file is damaged, every frame's pts is a
            # PES timestamp the file really stores
            assert {f.pts for f in res.frames} <= set(rawtimes.ts_video_pts(video))
