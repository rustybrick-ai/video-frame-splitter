"""Output folder safety, unusual paths, bad inputs, cancellation."""

import sys
import threading
from fractions import Fraction

import pytest

from helpers import make_video, verify
from vsplit import Cancelled, OutputConflict, VsplitError, split


@pytest.fixture
def video(vids):
    return make_video(vids / "safety.mp4", rate="30", frames=60)


def test_default_output_folder_is_next_to_video(video, tmp_path):
    v = tmp_path / "clip.mp4"
    v.write_bytes(video.read_bytes())
    res = split(v, every=10)
    assert res.out_dir == tmp_path / "clip_frames"
    verify(res, v, nominal_rate=Fraction(30))


def test_second_run_refuses_to_mix_frames(video, tmp_path):
    split(video, tmp_path / "out", every=10)
    with pytest.raises(OutputConflict) as e:
        split(video, tmp_path / "out", every=5)
    assert len(e.value.existing) == 7          # 6 frames + manifest
    assert len(list((tmp_path / "out").glob("*.png"))) == 6   # untouched


def test_overwrite_replaces_only_vsplit_files(video, tmp_path):
    out = tmp_path / "out"
    split(video, out, every=10)
    (out / "notes.txt").write_text("keep me")
    (out / "photo_of_site.png").write_text("keep me too")    # not a time-named file
    (out / "sub").mkdir()
    res = split(video, out, every=20, overwrite=True)
    verify_names = {f.path.name for f in res.frames}
    assert verify_names == {"0.000.png", "0.667.png", "1.333.png"}
    assert (out / "notes.txt").read_text() == "keep me"
    assert (out / "photo_of_site.png").exists() and (out / "sub").is_dir()
    left = {p.name for p in out.glob("*.png")}
    assert left == verify_names | {"photo_of_site.png"}


def test_format_change_with_overwrite_removes_old_format(video, tmp_path):
    out = tmp_path / "out"
    split(video, out, every=10, fmt="png")
    split(video, out, every=10, fmt="jpg", overwrite=True)
    assert not list(out.glob("*.png")) and len(list(out.glob("*.jpg"))) == 6


def test_failed_run_keeps_previous_frames(vids, video, tmp_path):
    out = tmp_path / "out"
    split(video, out, every=10)
    before = sorted(p.name for p in out.iterdir())
    fast = make_video(vids / "collide_2000.mp4", rate="2000", frames=60)
    with pytest.raises(VsplitError, match="collide"):
        split(fast, out, every=1, decimals=3, overwrite=True)
    assert sorted(p.name for p in out.iterdir()) == before    # nothing lost, no staging left


def test_cancel_leaves_nothing(vids, tmp_path):
    video = make_video(vids / "cancel.mp4", rate="30", frames=900)
    cancel = threading.Event()

    def progress(done, total):
        if done >= 20:
            cancel.set()

    with pytest.raises(Cancelled):
        split(video, tmp_path / "out", every=1, progress=progress, cancel=cancel)
    assert list((tmp_path / "out").iterdir()) == []


def test_progress_reports_every_frame(video, tmp_path):
    calls = []
    split(video, tmp_path / "out", every=3, progress=lambda d, t: calls.append((d, t)))
    assert [d for d, _ in calls] == list(range(1, 21))
    assert all(t == 20 for _, t in calls)


NAMES = ["with space", "ünïcödé 日本", "percent%d%%", "quote'", "brackets[1]", "semi;colon",
         "-leading-dash", "comma,name", "dollar$HOME"]
if sys.platform != "win32":
    NAMES += ["colon:name", "back\\slash"]


@pytest.mark.parametrize("name", NAMES)
def test_unusual_paths(name, video, tmp_path):
    d = tmp_path / name
    d.mkdir()
    v = d / f"{name}.mp4"
    v.write_bytes(video.read_bytes())
    res = split(v, d / f"{name} out", every=10)
    verify(res, v, nominal_rate=Fraction(30))


def test_missing_video(tmp_path):
    with pytest.raises(VsplitError, match="not found"):
        split(tmp_path / "nope.mp4", tmp_path / "out")


@pytest.mark.parametrize("content", [b"", b"this is not a video" * 100])
def test_not_a_video(content, tmp_path):
    f = tmp_path / "fake.mp4"
    f.write_bytes(content)
    with pytest.raises(VsplitError):
        split(f, tmp_path / "out")


def test_audio_only_file(tmp_path):
    from helpers import run
    from vsplit.ffmpeg_tools import ffmpeg_path
    a = tmp_path / "audio.m4a"
    run([ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "sine=d=1", "-c:a", "aac", str(a)])
    with pytest.raises(VsplitError, match="no video stream"):
        split(a, tmp_path / "out")


def test_truncated_video_fails_cleanly_or_names_what_it_decoded(vids, tmp_path):
    full = make_video(vids / "trunc_src.mkv", rate="30", frames=120, codec="ffv1")
    cut = tmp_path / "cut.mkv"
    data = full.read_bytes()
    cut.write_bytes(data[: len(data) // 2])
    try:
        res = split(cut, tmp_path / "out", every=1)
    except VsplitError:
        return
    # if ffmpeg decodes part of it, every image it wrote must still be correct
    # (MKV stores whole milliseconds)
    from helpers import read_frame
    for f in res.frames:
        assert read_frame(f.path) == f.source_index
        assert f.time == Fraction(round(Fraction(f.source_index * 1000, 30)), 1000)


def test_output_path_is_a_file(video, tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    with pytest.raises(VsplitError, match="not a folder"):
        split(video, f)


@pytest.mark.parametrize("kw,msg", [
    (dict(fps=0), "fps"), (dict(fps=-1), "fps"), (dict(every=0), "every"),
    (dict(every=2.5), "every"), (dict(fps=5, every=2), "either"), (dict(rotate=45), "rotate"),
    (dict(fmt="gif"), "format"), (dict(decimals=10), "decimals"), (dict(decimals=-1), "decimals"),
])
def test_bad_options(kw, msg, video, tmp_path):
    with pytest.raises(VsplitError, match=msg):
        split(video, tmp_path / "out", **kw)
    assert not (tmp_path / "out").exists()


def test_missing_ffmpeg(monkeypatch, video, tmp_path):
    from vsplit import FFmpegNotFound
    monkeypatch.setenv("VSPLIT_FFPROBE", str(tmp_path / "no-such-ffprobe"))
    with pytest.raises(FFmpegNotFound):
        split(video, tmp_path / "out")
