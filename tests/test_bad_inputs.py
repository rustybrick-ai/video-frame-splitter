"""Messy real-world files: wrong first stream, raw streams, joined recordings,
resolution changes, broken files, unwritable output."""

import os
import sys
from fractions import Fraction

import pytest

from helpers import ffprobe_times, make_video, passthrough, read_frame, run, verify
from vsplit import UncertainTiming, VsplitError, split
from vsplit.cli import main
from vsplit.ffmpeg_tools import ffmpeg_path, probe

def ff(*args):
    run([ffmpeg_path(), "-hide_banner", "-v", "error", "-y", *map(str, args)])


@pytest.fixture
def video(vids):
    return make_video(vids / "bad_base.mp4", rate="30", frames=90)


def test_thumbnail_stream_before_real_video_is_skipped(video, tmp_path):
    thumb = tmp_path / "thumb.png"
    ff("-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", thumb)
    both = tmp_path / "thumb_first.mkv"
    ff("-i", thumb, "-i", video, "-map", "0", "-map", "1:v", "-c:v:0", "mjpeg", "-c:v:1", "copy", both)
    assert probe(both).width == 240                 # picks the real video, not the 64x64 thumb
    res = split(both, tmp_path / "out", every=10)
    assert len(res.frames) == 9
    for f in res.frames:
        assert read_frame(f.path) == f.source_index


def test_cover_art_is_not_a_video(tmp_path):
    cover = tmp_path / "cover.png"
    ff("-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", cover)
    song = tmp_path / "song.mp4"
    ff("-f", "lavfi", "-i", "sine=d=1", "-i", cover, "-map", "0", "-map", "1", "-c:a", "aac",
       "-c:v", "png", "-disposition:v:0", "attached_pic", song)
    with pytest.raises(VsplitError, match="no video stream"):
        split(song, tmp_path / "out")


@pytest.mark.parametrize("codec,fmt", [("libx264", "h264"), ("libx265", "hevc"), ("mpeg4", "m4v"),
                                       ("mjpeg", "mjpeg")])
def test_raw_stream_is_refused_unless_allowed(codec, fmt, tmp_path):
    from helpers import encoders
    if codec not in encoders():
        pytest.skip(codec)
    raw = tmp_path / f"dump.{fmt}.raw"
    ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=30", "-frames:v", "60", "-c:v", codec,
       "-f", fmt, raw)
    with pytest.raises(UncertainTiming, match="no timestamps"):
        split(raw, tmp_path / "out", every=1)
    assert not list((tmp_path / "out").glob("*.png"))
    res = split(raw, tmp_path / "out", every=1, allow_uncertain=True)
    assert len(res.frames) == 60
    assert res.warnings and "no timestamps" in res.warnings[0]


def test_normal_file_has_no_warnings(video, tmp_path):
    assert split(video, tmp_path / "out", every=30).warnings == []


def test_joined_recordings_are_refused_with_a_clear_reason(tmp_path):
    part = tmp_path / "part.ts"
    ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=30", "-t", "2", "-c:v", "libx264", part)
    joined = tmp_path / "joined.ts"
    joined.write_bytes(part.read_bytes() * 2)       # like `cat a.ts b.ts`
    with pytest.raises(VsplitError, match="jump backwards|same timestamp"):
        split(joined, tmp_path / "out")
    assert not list((tmp_path / "out").glob("*.png"))


def test_duplicate_timestamps_message_names_the_frames(tmp_path):
    dup = tmp_path / "dup.mkv"
    ff("-f", "lavfi", "-i", "testsrc2=s=64x48:r=30,setpts='floor(N/2)/15/TB'", "-frames:v", "20",
       "-c:v", "ffv1", *passthrough(), dup)
    with pytest.raises(VsplitError, match=r"Source frames \d+ and \d+ have the same timestamp"):
        split(dup, tmp_path / "out")


def test_resolution_change_mid_stream_is_refused(tmp_path):
    a, b = tmp_path / "a.ts", tmp_path / "b.ts"
    ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=30", "-t", "2", "-c:v", "libx264", a)
    ff("-f", "lavfi", "-i", "testsrc2=s=640x360:r=30", "-t", "2", "-c:v", "libx264",
       "-output_ts_offset", "2.1", b)
    both = tmp_path / "both.ts"
    both.write_bytes(a.read_bytes() + b.read_bytes())
    with pytest.raises(VsplitError, match=r"changes size at source frame 60 \(320x240 -> 640x360\)"):
        split(both, tmp_path / "out", every=1)
    assert not list((tmp_path / "out").glob("*.png"))


def test_collision_message_says_how_many_decimals(vids, tmp_path):
    fast = make_video(vids / "collide_2000.mp4", rate="2000", frames=60)
    with pytest.raises(VsplitError, match="Use 4 or more decimals"):
        split(fast, tmp_path / "out", decimals=3)


def test_unreadable_file_message_is_clean(video, tmp_path):
    cut = tmp_path / "unfinished.mp4"
    cut.write_bytes(video.read_bytes()[:-2000])      # recording that never wrote its index
    with pytest.raises(VsplitError) as e:
        split(cut, tmp_path / "out")
    assert "file:" not in str(e.value) and "unfinished.mp4" in str(e.value)


def test_bit_flipped_video_still_names_by_real_time(video, tmp_path):
    import random
    data = bytearray(video.read_bytes())
    rng = random.Random(3)
    for _ in range(40):
        i = rng.randrange(len(data) // 3, len(data) * 2 // 3)
        data[i] ^= 0xFF
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(bytes(data))
    try:
        res = split(broken, tmp_path / "out", every=1)
    except VsplitError:
        return
    oracle = ffprobe_times(broken)           # whatever decodes keeps its true time
    assert len(res.frames) == len(oracle)
    for f in res.frames:
        assert f.time == oracle[f.source_index]


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions")
def test_unwritable_output_folder_is_an_error_not_a_crash(video, tmp_path, capsys):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        assert main([str(video), "-o", str(ro / "out"), "-q"]) == 1
        assert "Permission denied" in capsys.readouterr().err
    finally:
        ro.chmod(0o755)


def test_directory_as_input(tmp_path):
    with pytest.raises(VsplitError, match="not found"):
        split(tmp_path, tmp_path / "out")


@pytest.mark.parametrize("name", ["new\nline", "x" * 200])
def test_extreme_file_names(name, video, tmp_path):
    if sys.platform == "win32" and "\n" in name:
        pytest.skip("Windows file names cannot contain newlines")
    v = tmp_path / f"{name}.mp4"
    v.write_bytes(video.read_bytes())
    res = split(v, tmp_path / "out", every=10)
    verify(res, v, nominal_rate=Fraction(30))


@pytest.mark.parametrize("offset", ["95441", "864000"])
def test_huge_or_wrapping_start_times(offset, tmp_path):
    ext = "ts" if offset == "95441" else "mkv"     # 95441 s: TS 33-bit clock wraps 2.7 s in
    v = tmp_path / f"late.{ext}"
    ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=30", "-t", "5", "-c:v", "libx264",
       "-output_ts_offset", offset, v)
    res = split(v, tmp_path / "out", every=1)
    assert len(res.frames) == 150
    assert res.frames[0].path.name == "0.000.png" and res.frames[-1].path.name == "4.967.png"
    gaps = {b.time - a.time for a, b in zip(res.frames, res.frames[1:])}
    assert max(gaps) - min(gaps) <= Fraction(1, 1000)   # no jump at the wrap


def test_trimmed_with_stream_copy(video, tmp_path):
    t = tmp_path / "trim.mp4"
    ff("-ss", "1.5", "-i", video, "-t", "1", "-c", "copy", t)
    res = split(t, tmp_path / "out", every=1)
    oracle = ffprobe_times(t)
    first = read_frame(res.frames[0].path)           # clip starts mid-video
    assert first > 0 and len(res.frames) == len(oracle)
    for f in res.frames:
        assert read_frame(f.path) == first + f.source_index
        assert f.time == oracle[f.source_index]


def test_still_image_and_gif(tmp_path):
    png, gif = tmp_path / "still.png", tmp_path / "anim.gif"
    ff("-f", "lavfi", "-i", "testsrc2=s=64x48", "-frames:v", "1", png)
    ff("-f", "lavfi", "-i", "testsrc2=s=64x48:r=10", "-t", "2", gif)
    assert [f.path.name for f in split(png, tmp_path / "a").frames] == ["0.000.png"]
    res = split(gif, tmp_path / "b", every=1)
    assert len(res.frames) == 20 and res.frames[-1].path.name == "1.900.png"


def test_pixel_format_change_mid_stream_is_refused(tmp_path):
    # same size, different pixel format: ffmpeg silently restarts its frame count
    a, b = tmp_path / "a.ts", tmp_path / "b.ts"
    ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=30", "-t", "2", "-c:v", "libx264",
       "-pix_fmt", "yuv420p", a)
    ff("-f", "lavfi", "-i", "testsrc2=s=320x240:r=30", "-t", "2", "-c:v", "libx264",
       "-pix_fmt", "yuv444p", "-output_ts_offset", "2.1", b)
    both = tmp_path / "both.ts"
    both.write_bytes(a.read_bytes() + b.read_bytes())
    with pytest.raises(VsplitError, match="format changes at source frame 60"):
        split(both, tmp_path / "out", every=1)
    with pytest.raises(VsplitError, match="format changes at source frame 60"):
        split(both, tmp_path / "out", every=4)


def test_unknown_frame_rate_with_fps_request_warns(video, tmp_path, monkeypatch):
    import dataclasses
    import vsplit.core
    real = vsplit.core.probe
    monkeypatch.setattr(vsplit.core, "probe", lambda v: dataclasses.replace(
        real(v), avg_fps=Fraction(0), r_fps=Fraction(0)))
    res = split(video, tmp_path / "out", fps=6)
    assert res.every == 1 and len(res.frames) == 90
    assert "does not state its frame rate" in res.warnings[0]


def test_cut_off_recording_with_broken_data(vids, tmp_path):
    # index says 300 frames, but the file stops after the first ~third of its data
    full = make_video(vids / "cutoff_src.mov", rate="30", frames=300, codec="mjpeg")
    data = full.read_bytes()
    moov = data.find(b"moov") - 4
    if moov < len(data) // 2:
        pytest.skip("index is at the start; cannot cut data without cutting the index")
    mdat = data.find(b"mdat") - 4
    cut = tmp_path / "cut.mov"
    keep = mdat + (moov - mdat) // 3
    cut.write_bytes(data[:keep] + b"\0" * (moov - keep) + data[moov:])   # data gone, index kept
    with pytest.raises(UncertainTiming, match="problems decoding"):
        split(cut, tmp_path / "out", every=1)
    res = split(cut, tmp_path / "out", every=1, allow_uncertain=True)
    assert len(res.frames) < 300
    assert any("index lists 300 frames" in w for w in res.warnings)


def test_complete_file_has_no_cut_off_warning(video, tmp_path):
    assert not split(video, tmp_path / "out", every=7).warnings


def test_ffmpeg_errors_are_readable(tmp_path, monkeypatch):
    import vsplit.core
    src = make_video(tmp_path / "v.mp4", rate="30", frames=30)
    monkeypatch.setitem(vsplit.core.FORMATS, "png", (".png", ["-c:v", "no_such_encoder"]))
    with pytest.raises(VsplitError) as e:
        split(src, tmp_path / "out")
    assert "showinfo" not in str(e.value) and "no_such_encoder" in str(e.value)


@pytest.mark.parametrize("ext", ["mkv", "mp4", "ts"])
def test_damaged_data_is_reported(ext, vids, tmp_path):
    # a block of zeros in the middle: the decoder conceals it with other
    # pictures, so the images there are unreliable and vsplit must say so
    video = make_video(vids / f"damage_base.{ext}", rate="25", frames=250, codec="h264_bf")
    data = bytearray(video.read_bytes())
    mid = len(data) // 2
    data[mid:mid + 20000] = bytes(20000)
    broken = tmp_path / f"broken.{ext}"
    broken.write_bytes(bytes(data))
    with pytest.raises(VsplitError):     # refused: damaged data, untrusted times
        split(broken, tmp_path / "out", every=1)
    assert not list((tmp_path / "out").glob("*.png"))


def test_long_hole_in_the_timeline_is_reported(vids, tmp_path):
    # frames 40 ms apart, with holes of 1.2 s (after frame 30) and 1.5 s (after 60):
    # the larger one is reported, judged against the usual spacing
    holed = make_video(vids / "hole2.mkv", rate="25", frames=100, codec="ffv1",
                       setpts="N/25+if(gte(N,31),1.16,0)+if(gte(N,61),1.46,0)")
    res = split(holed, tmp_path / "out", every=1)
    assert [w for w in res.warnings if "No frames between" in w] == [
        "No frames between 3.560 s and 5.060 s (1.5 s; frames are usually 40 ms apart). "
        "Unless the recording paused, the file is damaged there."]


def test_ordinary_variable_spacing_is_not_a_hole(vids, tmp_path):
    # phone-style: spacing jumps between 33 ms and 330 ms (10x), not beyond
    video = make_video(vids / "vfr_10x.mkv", rate="30", frames=60, codec="ffv1",
                       setpts="N/30+floor(N/10)*0.297")
    assert split(video, tmp_path / "out", every=1).warnings == []
