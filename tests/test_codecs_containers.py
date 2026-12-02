"""Codecs, containers, variable frame rate, audio, odd sizes, 10-bit."""

from fractions import Fraction

import pytest

from helpers import has_encoder, make_video, verify
from vsplit import split

COMBOS = [
    ("h264", "mp4"), ("h264", "mov"), ("h264", "mkv"), ("h264", "ts"), ("h264", "m2ts"),
    ("h264", "avi"), ("h264", "flv"), ("h264_bf", "mp4"), ("h264_bf", "ts"), ("h264_bf", "mkv"),
    ("hevc", "mp4"), ("hevc", "mkv"), ("hevc", "ts"), ("hevc10", "mp4"),
    ("mpeg4", "avi"), ("mpeg4", "mp4"), ("vp9", "webm"), ("vp9", "mkv"), ("vp8", "webm"),
    ("av1", "mkv"), ("mjpeg", "avi"), ("mjpeg", "mov"), ("prores", "mov"), ("ffv1", "mkv"),
]
RATES = ["30000/1001", "25", "60"]


def _need(codec):
    if not has_encoder(codec):
        pytest.skip(f"this ffmpeg cannot encode {codec}")


@pytest.mark.parametrize("codec,ext", COMBOS)
@pytest.mark.parametrize("rate", RATES)
def test_codec_container(codec, ext, rate, vids, tmp_path):
    _need(codec)
    n = 40 if codec == "av1" else 150
    video = make_video(vids / f"cc_{codec}_{rate.replace('/', '_')}.{ext}", rate=rate,
                       frames=n, codec=codec)
    # containers with exact time bases must give exactly n / rate
    exact = ext in ("mp4", "mov", "ts", "m2ts", "avi")
    for every in (1, 7):
        res = split(video, tmp_path / f"out{every}", every=every)
        verify(res, video, nominal_rate=Fraction(rate) if exact else None)


@pytest.mark.parametrize("ext", ["mp4", "mkv", "ts", "mov"])
def test_variable_frame_rate_exact(ext, vids, tmp_path):
    # irregular but strictly increasing times in whole milliseconds:
    # t(N) = (33N + (7N mod 13)) / 1000 s
    expr = "(N*33+mod(N*7,13))/1000"
    video = make_video(vids / f"vfr_ms.{ext}", rate="30", frames=300, setpts=expr)
    res = split(video, tmp_path / "out", every=1, decimals=3)
    oracle = verify(res, video)          # names == the file's own timestamps
    # MKV stores these times exactly, so also check against the formula.
    # (ffmpeg's MP4/MOV/TS writers can move a time by one 90 kHz tick; the
    # file then really holds that time, which verify() already checked.)
    if ext == "mkv":
        for n, t in enumerate(oracle):
            assert t == Fraction(33 * n + (7 * n) % 13, 1000)


@pytest.mark.parametrize("ext", ["mp4", "mkv", "mov", "ts"])
def test_phone_style_frame_rate_drop(ext, vids, tmp_path):
    # 30 fps for 2 s, then 15 fps (low light), then 30 fps again
    expr = "if(lt(N,60),N/30,if(lt(N,90),2+(N-60)/15,4+(N-90)/30))"
    video = make_video(vids / f"vfr_phone.{ext}", rate="30", frames=180, setpts=expr,
                       codec="h264_nob")
    res = split(video, tmp_path / "a", fps=6)
    verify(res, video)
    res = split(video, tmp_path / "b", every=30)
    verify(res, video)
    names = [f.path.stem for f in res.frames]
    assert names == ["0.000", "1.000", "2.000", "4.000", "5.000", "6.000"]


@pytest.mark.parametrize("delay", [0.5, 1.234567, 0.033])
@pytest.mark.parametrize("ext", ["mp4", "mkv", "ts", "mov"])
def test_audio_starting_before_video(delay, ext, vids, tmp_path):
    video = make_video(vids / f"av_{delay}.{ext}", rate="30", frames=150, audio=True,
                       video_delay=delay)
    res = split(video, tmp_path / "out", every=1)
    verify(res, video)
    assert res.frames[0].path.name == "0.000.png"     # time zero = first video frame


@pytest.mark.parametrize("size", [(241, 67), (242, 64), (480, 129)])
@pytest.mark.parametrize("fmt", ["png", "jpg", "tiff"])
def test_odd_sizes_and_formats(size, fmt, vids, tmp_path):
    from helpers import COL, BITS
    w, h = size
    if w < BITS * COL:
        pytest.skip("too narrow for the frame-number bars")
    video = make_video(vids / f"size_{w}x{h}.mkv", rate="25", frames=50, codec="ffv1", size=size)
    res = split(video, tmp_path / "out", every=3, fmt=fmt)
    verify(res, video, size=size)


@pytest.mark.parametrize("fmt", ["png", "jpg", "tiff"])
def test_formats(fmt, vids, tmp_path):
    video = make_video(vids / "fmt.mp4", rate="30", frames=60)
    res = split(video, tmp_path / "out", every=2, fmt=fmt)
    verify(res, video, nominal_rate=Fraction(30))
    assert all(f.path.suffix == {"png": ".png", "jpg": ".jpg", "tiff": ".tiff"}[fmt]
               for f in res.frames)


def test_ten_bit_source_to_png_keeps_depth(vids, tmp_path):
    _need("hevc10")
    video = make_video(vids / "cc_hevc10_25.mp4", rate="25", frames=150, codec="hevc10")
    res = split(video, tmp_path / "out", every=25)
    verify(res, video)
    header = res.frames[0].path.read_bytes()[:26]
    assert header[24] == 16        # PNG bit depth: 16 bits per channel, not cut to 8


@pytest.mark.parametrize("frames", [1, 2, 3])
def test_tiny_videos(frames, vids, tmp_path):
    video = make_video(vids / f"tiny_{frames}.mp4", rate="30", frames=frames)
    res = split(video, tmp_path / "a", every=1)
    verify(res, video, nominal_rate=Fraction(30))
    assert len(res.frames) == frames
    res = split(video, tmp_path / "b", every=100)      # K larger than the video
    verify(res, video)
    assert [f.path.name for f in res.frames] == ["0.000.png"]


def test_target_fps_above_source_keeps_all(vids, tmp_path):
    video = make_video(vids / "rate_25_small.mp4", rate="25", frames=50)
    res = split(video, tmp_path / "out", fps=120)
    assert res.every == 1 and len(res.frames) == 50
    verify(res, video, nominal_rate=Fraction(25))


@pytest.mark.parametrize("fmt", ["png", "jpg", "tiff"])
@pytest.mark.parametrize("ext", ["mp4", "mkv", "mov"])
def test_frames_closer_than_declared_rate(fmt, ext, vids, tmp_path):
    # The file declares 30 fps, but the first frames are only 5-30 ms apart
    # (t = N^2/200 s). ffmpeg's default encoder clock ticks at the declared
    # rate, so those frames land on one tick and the JPEG encoder aborts.
    # Phones hit this too: 60 fps clips with frames 16.06 ms apart (< 1/60 s).
    video = make_video(vids / f"closer.{ext}", rate="30", frames=60, setpts="N*N/200")
    res = split(video, tmp_path / "out", every=1, fmt=fmt)
    verify(res, video)          # every frame present, each with its exact time


@pytest.mark.parametrize("timescale", [600, 11360, 12800, 15360, 30000, 1000000])
def test_unusual_mp4_timescales(timescale, vids, tmp_path):
    # timescales seen in real files; times must be exact whatever the base
    video = make_video(vids / f"tscale_{timescale}.mp4", rate="30", frames=150,
                       extra_out=["-video_track_timescale", str(timescale)])
    res = split(video, tmp_path / "out", every=1, decimals=6)
    assert res.time_base == Fraction(1, timescale)
    exact = timescale % 30 == 0          # 11360 / 12800 ticks per frame are not whole
    verify(res, video, nominal_rate=Fraction(30) if exact else None)


def test_non_square_pixels_keep_the_stored_size(vids, tmp_path):
    # e.g. DV/DVD 720x480 with SAR 320:321: images keep the stored pixels
    video = make_video(vids / "sar.mp4", rate="30", frames=60,
                       extra_out=["-aspect", "720:479"])
    res = split(video, tmp_path / "out", every=1)
    verify(res, video, nominal_rate=Fraction(30))


def test_identical_consecutive_frames_are_all_kept(tmp_path):
    from helpers import run
    from vsplit.ffmpeg_tools import ffmpeg_path
    still = tmp_path / "still.mp4"
    run([ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "color=gray:s=64x48:r=30",
         "-frames:v", "90", "-c:v", "libx264", str(still)])
    res = split(still, tmp_path / "out", every=1)
    assert len(res.frames) == 90
    assert res.frames[-1].path.name == "2.967.png"
