"""Frame-rate matrix: every frame of every rate, checked against two oracles.

For each source rate we extract ALL frames and also decimated sets, and
`helpers.verify` checks every single image: pixel-decoded frame number,
exact time (Fraction) vs ffprobe, exact time vs n/rate for constant-rate
MP4, file name vs an independent rounding implementation, manifest rows.
"""

from fractions import Fraction

import pytest

from helpers import make_video, verify
from vsplit import split

RATES = [
    "1", "2", "5", "7", "10", "12", "13", "15",
    "24000/1001", "24", "25", "30000/1001", "30", "61/2",
    "48", "50", "60000/1001", "60", "72", "90", "96", "100",
    "120000/1001", "120", "144", "180", "200", "240", "250", "300",
]


def _frames_for(rate: Fraction) -> int:
    # ~8 s of video, at least 40 frames, at most 2400
    return max(40, min(2400, int(rate * 8)))


@pytest.mark.parametrize("rate", RATES)
def test_all_frames_exact(rate, vids, tmp_path):
    r = Fraction(rate)
    video = make_video(vids / f"rate_{rate.replace('/', '_')}.mp4", rate=rate, frames=_frames_for(r))
    res = split(video, tmp_path / "out", decimals=3)
    assert res.every == 1
    verify(res, video, nominal_rate=r)


@pytest.mark.parametrize("rate", RATES)
@pytest.mark.parametrize("target", [1, 6, 10])
def test_decimated_exact(rate, target, vids, tmp_path):
    r = Fraction(rate)
    video = make_video(vids / f"rate_{rate.replace('/', '_')}.mp4", rate=rate, frames=_frames_for(r))
    res = split(video, tmp_path / "out", fps=target, decimals=3)
    K = max(1, int(r / target + Fraction(1, 2)))
    assert res.every == K
    verify(res, video, nominal_rate=r)


@pytest.mark.parametrize("rate", ["30000/1001", "24000/1001", "60000/1001", "25", "240"])
@pytest.mark.parametrize("decimals", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
def test_every_decimals_setting(rate, decimals, vids, tmp_path):
    r = Fraction(rate)
    video = make_video(vids / f"rate_{rate.replace('/', '_')}.mp4", rate=rate, frames=_frames_for(r))
    # pick a step wide enough that names are unique at this many decimals
    step = Fraction(1, 10 ** decimals)
    K = max(1, int(-(-step * 2 * r // 1)))
    res = split(video, tmp_path / "out", every=K, decimals=decimals)
    verify(res, video, nominal_rate=r)


@pytest.mark.parametrize("rate", ["2000", "30000/1001"])
def test_names_that_would_collide_are_refused(rate, vids, tmp_path):
    from vsplit import VsplitError
    video = make_video(vids / f"collide_{rate.replace('/', '_')}.mp4", rate=rate, frames=60)
    decimals = 3 if rate == "2000" else 1
    with pytest.raises(VsplitError, match="collide"):
        split(video, tmp_path / "out", decimals=decimals)
    # nothing at all was left behind
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_1000fps_at_3_decimals_is_unique(vids, tmp_path):
    video = make_video(vids / "rate_1000.mp4", rate="1000", frames=400)
    res = split(video, tmp_path / "out", decimals=3)
    verify(res, video, nominal_rate=Fraction(1000))
    assert res.frames[1].path.name == "0.001.png"
