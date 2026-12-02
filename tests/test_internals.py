"""Direct tests of checks that real videos rarely trigger."""

import sys
from fractions import Fraction

import pytest

from vsplit import VsplitError, core
from vsplit.ffmpeg_tools import VideoInfo

SHOWINFO_TB = "[Parsed_showinfo_0 @ 0x1] [info] config in time_base: 1/90000, frame_rate: 30/1\n"


def frame_line(n, pts):
    return f"[Parsed_showinfo_0 @ 0x1] [info] n:{n:4d} pts:{pts:7d} pts_time:0 s:64x48 fmt:yuv420p\n"


def fake_ffmpeg(lines):
    """A command that prints ``lines`` to stderr like ffmpeg does."""
    text = "".join(lines)
    return [sys.executable, "-c", f"import sys; sys.stderr.write({text!r})"]


def test_damage_count_from_ffmpeg_log():
    times, tb, damage = core._run_ffmpeg(fake_ffmpeg([
        SHOWINFO_TB,
        "[h264 @ 0x2] [error] non-existing PPS 0 referenced\n",     # before 1st frame: skipping
        "[in#0/mpegts @ 0x3] [warning] Packet corrupt (stream = 0, dts = 1).\n",  # always counts
        frame_line(0, 3000),
        "[h264 @ 0x2] [warning] something harmless\n",
        "[h264 @ 0x2] [error] error while decoding MB 3 4\n",        # after: damage
        frame_line(1, 6000),
    ]), None, None, None)
    assert times == [(0, 3000, "64x48"), (1, 6000, "64x48")]
    assert tb == Fraction(1, 90000)
    assert damage == 2


def test_image_count_must_match_reported_frames(monkeypatch, vids, tmp_path):
    from helpers import make_video
    video = make_video(vids / "internals.mp4", rate="30", frames=30)
    real = core._run_ffmpeg

    def one_extra(*a):
        times, tb, damage = real(*a)
        return times + [(len(times), times[-1][1] + 1, times[-1][2])], tb, damage

    monkeypatch.setattr(core, "_run_ffmpeg", one_extra)
    with pytest.raises(VsplitError, match="refusing to guess"):
        core.split(video, tmp_path / "out", every=1)
    assert not list((tmp_path / "out").glob("*.png"))


def test_r_frame_rate_is_never_used_as_a_rate():
    info = VideoInfo(index=0, container="mpegts", width=64, height=48, codec="h264",
                     avg_fps=Fraction(0), r_fps=Fraction(90000), nb_frames=None,
                     duration=None, file_duration=None, rotation=0)
    assert info.fps == 0
