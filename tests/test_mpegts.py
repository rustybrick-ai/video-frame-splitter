"""MPEG transport streams (.ts / .mts / .m2ts): broadcast, camcorder and
recorder files, including damaged ones.

The truth for every image is the frame number drawn into its pixels: a
constant-rate source frame n was shown at n / rate. Damaged files are built by
editing the transport packets directly (tests/rawtimes.py reads them back).
"""

import random
from fractions import Fraction

import pytest

import rawtimes
from helpers import ffprobe_times, has_encoder, make_video, read_frame, run
from vsplit import UncertainTiming, VsplitError, split
from vsplit.ffmpeg_tools import ffmpeg_major_minor, ffmpeg_path, probe

TS = 188


def ff(*args):
    run([ffmpeg_path(), "-hide_banner", "-v", "error", "-y", *map(str, args)])


def need(codec):
    if not has_encoder(codec):
        pytest.skip(f"this ffmpeg cannot encode {codec}")


def new_ffmpeg():
    # ffprobe flags damaged transport packets only in newer builds
    if (ffmpeg_major_minor() or (99, 0)) < (7, 0):
        pytest.skip("needs ffmpeg 7 or newer")


def check_pixels(res, rate, exact=True):
    """Every image's time equals its pixel frame number / rate (relative to the first)."""
    rate = Fraction(rate)
    n0 = read_frame(res.frames[0].path)
    for f in res.frames:
        n = read_frame(f.path)
        truth = Fraction(n - n0) / rate
        if exact:
            assert f.time == truth, f"frame {n}: {f.time} != {truth}"
        else:          # rate not representable on the 90 kHz clock: muxer rounds to a tick
            assert abs(f.time - truth) < Fraction(1, 90000), f"frame {n}: {f.time} vs {truth}"
    return [read_frame(f.path) for f in res.frames]


def stored_times(video):
    """Every PES timestamp of the video stream, relative to the earliest."""
    pts = sorted(rawtimes.ts_video_pts(video))
    return {Fraction(p - pts[0], 90000) for p in pts}


# ---------------------------------------------------------------- transport packet edits
def video_pid(data):
    for o in range(0, len(data) - TS + 1, TS):
        p = o + 4 + (1 + data[o + 4] if data[o + 3] & 0x20 else 0)
        if data[o + 1] & 0x40 and data[p:p + 4] == b"\x00\x00\x01\xe0":
            return ((data[o + 1] & 0x1F) << 8) | data[o + 2]
    raise AssertionError("no video PES found")


def strip_timestamps(data, keep):
    """Remove PTS/DTS from the video PES headers where keep(i) is false.

    The bytes become header stuffing, which is legal: the PES then simply has
    no timestamp, as the standard allows.
    """
    data, vp, i = bytearray(data), video_pid(data), 0
    for o in range(0, len(data) - TS + 1, TS):
        if ((data[o + 1] & 0x1F) << 8 | data[o + 2]) != vp or not data[o + 1] & 0x40:
            continue
        p = o + 4 + (1 + data[o + 4] if data[o + 3] & 0x20 else 0)
        flags = data[p + 7] >> 6
        if flags and not keep(i):
            n = 10 if flags == 3 else 5
            data[p + 7] &= 0x3F
            data[p + 9:p + 9 + n] = b"\xff" * n
        i += 1
    return bytes(data)


def edit_video_packets(data, fn):
    """Rebuild the stream, passing each video packet through fn (returns bytes to write)."""
    vp, out = video_pid(data), bytearray()
    for o in range(0, len(data) - TS + 1, TS):
        pk = data[o:o + TS]
        out += fn(pk) if ((pk[1] & 0x1F) << 8 | pk[2]) == vp else pk
    return bytes(out)


@pytest.fixture
def base(vids):
    need("h264_bf")
    return make_video(vids / "ts_base.ts", rate="30", frames=300, codec="h264_bf")


# ---------------------------------------------------------------- normal transport streams
CASES = {
    # name: (codec, rate, extra encoder/muxer options)
    "mpeg2_bframes": ("mpeg2", "25", []),
    "mpeg2_interlaced": ("mpeg2", "25", ["-flags", "+ildct+ilme", "-vf", "setfield=tff"]),
    "h264_interlaced": ("h264_bf", "25", ["-x264-params", "interlaced=1:tff=1"]),
    "hevc_bframes": ("hevc", "50", []),
    "ntsc_23.976": ("h264_bf", "24000/1001", []),
    "ntsc_59.94": ("h264_bf", "60000/1001", []),
    "with_audio_constant_bitrate": ("h264_bf", "30", ["-muxrate", "20M"]),
    "clock_wraps_mid_file": ("h264_bf", "30", ["-output_ts_offset", "95440"]),
    "blu_ray_m2ts": ("h264_bf", "30", []),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_transport_stream_variants(name, vids, tmp_path):
    codec, rate, extra = CASES[name]
    need(codec)
    ext = "m2ts" if "m2ts" in name else "ts"
    video = make_video(vids / f"ts_{name}.{ext}", rate=rate, frames=300, codec=codec,
                       audio="audio" in name, extra_out=extra)
    res = split(video, tmp_path / "out", every=1)
    # 23.976 / 59.94 frames are 3753.75 / 1501.5 ticks of the 90 kHz clock
    ns = check_pixels(res, rate, exact=(Fraction(rate) * 90000).denominator == 1)
    assert ns == list(range(300))
    assert [f.time for f in res.frames] == ffprobe_times(video)
    assert {f.time for f in res.frames} <= stored_times(video)
    assert res.warnings == []


def test_smaller_program_first_largest_video_is_used(base, tmp_path):
    small = tmp_path / "small.ts"
    ff("-f", "lavfi", "-i", "testsrc2=s=160x32:r=25", "-t", "10", "-c:v", "mpeg2video", small)
    both = tmp_path / "two_programs.ts"
    ff("-i", small, "-i", base, "-map", "0:v", "-map", "1:v", "-c", "copy",
       "-program", "title=a:st=0", "-program", "title=b:st=1", both)
    res = split(both, tmp_path / "out", every=1)
    assert check_pixels(res, 30) == list(range(300))


def test_video_starting_long_after_audio(base, tmp_path):
    late = tmp_path / "late.ts"
    ff("-f", "lavfi", "-t", "40", "-i", "sine=f=440:sample_rate=48000", "-itsoffset", "30",
       "-i", base, "-map", "1:v", "-map", "0:a", "-c:v", "copy", "-c:a", "mp2", late)
    res = split(late, tmp_path / "out", every=1)
    assert check_pixels(res, 30) == list(range(300))


# ---------------------------------------------------------------- cut and padded files
def test_recording_picked_up_mid_stream(base, tmp_path):
    data = base.read_bytes()
    cut = tmp_path / "cut.ts"
    cut.write_bytes(data[len(data) // 3 + 77:])          # not on a packet boundary
    res = split(cut, tmp_path / "out", every=1)
    ns = check_pixels(res, 30)
    assert ns[0] > 0 and ns == list(range(ns[0], 300))   # starts at a keyframe, none lost after
    assert res.warnings == []      # skipping to the first keyframe is not damage


def test_recording_cut_off_mid_packet(base, tmp_path):
    data = base.read_bytes()
    cut = tmp_path / "cut.ts"
    cut.write_bytes(data[:len(data) * 2 // 3 + 55])
    res = split(cut, tmp_path / "out", every=1)
    ns = check_pixels(res, 30)
    # the frame in the cut packet is lost; it may display before the last good ones
    assert ns == sorted(set(ns)) and len(ns) >= 190


@pytest.mark.parametrize("prefix", ["zeros_4k", "zeros_1m", "junk_5k"])
@pytest.mark.parametrize("ext", ["ts", "m2ts"])
def test_zeros_or_junk_before_the_stream(prefix, ext, vids, tmp_path):
    # ffmpeg does not recognise these by content; vsplit retries as a transport stream
    need("h264_bf")
    src = make_video(vids / f"ts_base.{ext}", rate="30", frames=300, codec="h264_bf")
    pad = {"zeros_4k": bytes(4096), "zeros_1m": bytes(1 << 20),
           "junk_5k": bytes(random.Random(1).randrange(256) for _ in range(5000))}[prefix]
    video = tmp_path / f"padded.{ext}"
    video.write_bytes(pad + src.read_bytes())
    res = split(video, tmp_path / "out", every=1)
    assert check_pixels(res, 30) == list(range(300))


def test_zeros_hide_the_stream_from_ffmpeg_and_vsplit_retries(base, tmp_path):
    video = tmp_path / "padded.ts"
    video.write_bytes(bytes(65536) + base.read_bytes())
    assert probe(video).forced_format == "mpegts"


def test_unreadable_file_with_ts_name_still_errors_cleanly(tmp_path):
    bad = tmp_path / "noise.ts"
    bad.write_bytes(bytes(random.Random(2).randrange(256) for _ in range(200_000)))
    with pytest.raises(VsplitError, match="noise.ts"):
        split(bad, tmp_path / "out")


# ---------------------------------------------------------------- frames without timestamps
@pytest.mark.parametrize("pattern", ["every_other", "keyframes_only", "first_only"])
def test_frames_without_timestamp_are_refused(pattern, base, tmp_path):
    keep = {"every_other": lambda i: i % 2 == 0, "keyframes_only": lambda i: i % 60 == 0,
            "first_only": lambda i: i == 0}[pattern]
    video = tmp_path / "missing.ts"
    video.write_bytes(strip_timestamps(base.read_bytes(), keep))
    with pytest.raises(VsplitError, match="no timestamp of their own"):
        split(video, tmp_path / "out", every=1)
    assert not list((tmp_path / "out").glob("*.png"))


def test_program_stream_without_timestamps_is_refused(vids, tmp_path):
    # DVD-style .mpg/.vob: only some frames carry a timestamp
    need("mpeg2")
    video = make_video(vids / "ps_mpeg2.mpg", rate="25", frames=300, codec="mpeg2")
    with pytest.raises(VsplitError, match="no timestamp of their own"):
        split(video, tmp_path / "out", every=1)


# ---------------------------------------------------------------- damaged transport
@pytest.mark.parametrize("loss", [0.001, 0.01, 0.05])
def test_lost_packets_keep_stored_times_and_warn(loss, base, tmp_path):
    rng = random.Random(7)
    video = tmp_path / "lossy.ts"
    video.write_bytes(edit_video_packets(base.read_bytes(),
                                         lambda pk: b"" if rng.random() < loss else pk))
    try:
        split(video, tmp_path / "strict", every=1)
        damage_seen = False
    except UncertainTiming:
        damage_seen = True
        assert not list((tmp_path / "strict").glob("*.png"))
    # when allowed anyway, every name is a time the file actually stores
    res = split(video, tmp_path / "out", every=1, allow_uncertain=True)
    assert {f.time for f in res.frames} <= stored_times(video)
    assert [f.time for f in res.frames] == ffprobe_times(video)
    new_ffmpeg()
    assert damage_seen and any("problems decoding" in w for w in res.warnings)


def test_repeated_packets_are_refused_not_guessed(base, tmp_path):
    video = tmp_path / "doubled.ts"
    video.write_bytes(edit_video_packets(base.read_bytes(), lambda pk: pk + pk))
    with pytest.raises(VsplitError, match="same timestamp"):
        split(video, tmp_path / "out", every=1)
    assert not list((tmp_path / "out").glob("*.png"))


# ---------------------------------------------------------------- frame rate for --fps
@pytest.mark.parametrize("ext", ["ts", "mp4"])
def test_variable_frame_rate_gets_a_real_average_rate(ext, vids, tmp_path):
    # Phone video in TS: ffprobe gives no average rate and r_frame_rate is a
    # clock tick (90000/1), which once made fps=5 keep every 18000th frame.
    expr = "if(lt(N,60),N/30,if(lt(N,90),2+(N-60)/15,4+(N-90)/30))"
    video = make_video(vids / f"vfr_rate.{ext}", rate="30", frames=180, setpts=expr,
                       codec="h264_nob")
    assert abs(probe(video).fps - Fraction(179 * 30, 209)) < 1   # 180 frames in 6.97 s
    res = split(video, tmp_path / "out", fps=5)
    assert res.every == 5 and len(res.frames) == 36


def test_audio_stream_before_video_in_one_program(base, tmp_path):
    av = tmp_path / "audio_first.ts"
    ff("-f", "lavfi", "-i", "sine=sample_rate=48000", "-i", base, "-map", "0:a", "-map", "1:v",
       "-c:v", "copy", "-c:a", "aac", "-shortest", av)
    assert probe(av).index == 1
    res = split(av, tmp_path / "out", fps=5)
    assert res.every == 6
    assert check_pixels(res, 30) == list(range(0, 300, 6))
