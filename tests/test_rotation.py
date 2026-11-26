"""Rotation: every combination of stored (phone) rotation and requested rotation.

The pixel oracle checks the image is turned exactly the right way: size,
orientation marker, and the frame-number bars read along the rotated axis.
"""

from fractions import Fraction

import pytest

from helpers import make_video, read_frame, verify
from vsplit import preview, split
from vsplit.ffmpeg_tools import probe


@pytest.mark.parametrize("tag", [0, 90, 180, 270])
@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_stored_plus_requested_rotation(tag, rotate, vids, tmp_path):
    video = make_video(vids / f"rot_tag{tag}.mp4", rate="30", frames=60, rotate_tag=tag)
    assert probe(video).rotation == tag
    res = split(video, tmp_path / "out", every=5, rotate=rotate)
    verify(res, video, cw=(tag + rotate) % 360, nominal_rate=Fraction(30))


@pytest.mark.parametrize("tag", [90, 270])
@pytest.mark.parametrize("rotate", [0, 90])
def test_autorotate_off_ignores_stored_rotation(tag, rotate, vids, tmp_path):
    video = make_video(vids / f"rot_tag{tag}.mp4", rate="30", frames=60, rotate_tag=tag)
    res = split(video, tmp_path / "out", every=5, rotate=rotate, autorotate=False)
    verify(res, video, cw=rotate, nominal_rate=Fraction(30))


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("fmt", ["jpg", "tiff"])
def test_rotation_with_other_formats(rotate, fmt, vids, tmp_path):
    video = make_video(vids / "rot_tag0.mp4", rate="30", frames=60)
    res = split(video, tmp_path / "out", every=10, rotate=rotate, fmt=fmt)
    verify(res, video, cw=rotate, nominal_rate=Fraction(30))


@pytest.mark.parametrize("tag", [0, 90])
@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_preview_matches_extraction(tag, rotate, vids, tmp_path):
    video = make_video(vids / f"rot_tag{tag}.mp4", rate="30", frames=60, rotate_tag=tag)
    png = preview(video, rotate=rotate)
    p = tmp_path / "prev.png"
    p.write_bytes(png)
    read_frame(p, cw=(tag + rotate) % 360)   # same orientation as extracted frames


def test_preview_on_clip_shorter_than_5s(vids, tmp_path):
    video = make_video(vids / "tiny_3.mp4", rate="30", frames=3)
    p = tmp_path / "prev.png"
    p.write_bytes(preview(video))
    assert read_frame(p) in (0, 1, 2)
