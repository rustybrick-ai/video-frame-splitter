"""Random variable-frame-rate timelines, checked frame by frame.

Each video gets a random but known timeline: frame spacing from one clock
tick to seconds, periodic jitter, periodic jumps, and start offsets up to
1000 hours (and across the MPEG-TS clock wrap). For every saved image the
frame number is read from its pixels, and its time must equal the time the
file stores for that frame: read from the file's bytes (MP4/MOV/TS), or the
formula itself for MKV, which stores it exactly.
"""

import random
from fractions import Fraction

import pytest

import rawtimes
from helpers import expected_name, make_video, read_frame
from vsplit import VsplitError, split


FRAMES = 90
SEEDS = range(30)


def timeline(seed, ext):
    """(expression for setpts in seconds, exact time of frame N, codec)."""
    rng = random.Random(seed)
    unit = 1000 if ext == "mkv" else 90000           # MKV stores milliseconds
    base = rng.choice([1, 2, 7, 33, 40] if unit == 1000 else [1, 7, 1501, 3000, 3003, 3600, 45000])
    q = rng.choice([1, 2, 7, 13])
    jitter = rng.randrange(0, (base - 1) // (q - 1) + 1) if q > 1 else 0
    every, jump = rng.choice([(1, 0), (10, 0), (10, unit * 5), (30, unit // 3), (45, unit * 2)])
    offset = rng.choice([0, 1, 12345, unit * 3600, unit * 3600 * 1000])
    if ext == "ts" and rng.random() < 0.3:
        offset = 95440 * 90000                       # 33-bit clock wraps during the clip

    def ticks(n):
        return offset + base * n + jitter * ((n * 5) % q) + jump * (n // every)

    expr = (f"({offset}+{base}*N+{jitter}*mod(N*5,{q})+{jump}*floor(N/{every}))/{unit}")
    codec = rng.choice(["h264_nob", "h264_bf"])
    return expr, (lambda n: Fraction(ticks(n) - ticks(0), unit)), codec


@pytest.mark.parametrize("ext", ["mkv", "mp4", "mov", "ts"])
@pytest.mark.parametrize("seed", SEEDS)
def test_random_timeline(seed, ext, vids, tmp_path):
    expr, exact, codec = timeline(seed, ext)
    video = make_video(vids / f"rt_{seed}.{ext}", rate="30", frames=FRAMES, setpts=expr,
                       codec=codec)
    if ext == "mkv":
        truth = [exact(n) for n in range(FRAMES)]
    else:
        # the file's own stored times (muxers may round a time by a tick)
        track = rawtimes.ts_video_pts(video) if ext == "ts" else None
        if track is not None:
            pts = sorted(track)
            truth = [Fraction(p - pts[0], 90000) for p in pts]
        else:
            truth, why = rawtimes.mp4_presented(rawtimes.mp4_tracks(video)[0])
            assert why is None
        if len(truth) != FRAMES:
            pytest.skip("this ffmpeg's encoder dropped a frame making the test video")
        if len(set(truth)) < FRAMES:
            # frames 1 tick apart leave the encoder no room to reorder B-frames,
            # and the muxer writes duplicate times: an invalid file, which
            # vsplit must refuse or warn about, never name silently
            with pytest.raises(VsplitError, match="no timestamp of their own|same timestamp"):
                split(video, tmp_path / "bad", every=1, decimals=9)
            assert not list((tmp_path / "bad").glob("*.png"))
            return
        assert all(abs(t - exact(n)) <= Fraction(1, 90000) for n, t in enumerate(truth))

    res = split(video, tmp_path / "all", every=1, decimals=9)
    assert len(res.frames) == FRAMES
    for f in res.frames:
        n = read_frame(f.path)
        assert f.time == truth[n], f"frame {n}: {f.time} != {truth[n]}"
        assert f.path.stem == expected_name(truth[n], 9)

    # every K-th frame keeps the same exact times
    k = random.Random(seed).choice([2, 3, 7])
    res = split(video, tmp_path / "k", every=k, decimals=9)
    assert [read_frame(f.path) for f in res.frames] == list(range(0, FRAMES, k))
    assert [f.time for f in res.frames] == truth[::k]

    # default 3 decimals: either all names are right, or vsplit refuses
    # exactly when two frames would share a name
    collide = len({expected_name(t, 3) for t in truth}) < FRAMES
    try:
        res = split(video, tmp_path / "d3", every=1)
    except VsplitError as e:
        assert collide and "collide" in str(e)
    else:
        assert not collide
        assert [f.path.stem for f in res.frames] == [expected_name(t, 3) for t in truth]
