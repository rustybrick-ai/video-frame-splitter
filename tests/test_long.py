"""Long recordings: names must stay exact after hours, not drift or round.

(ffmpeg < 7 prints frame times with 6 significant digits, so a tool that
parses that text is already 5 ms off after 20 minutes and 50 ms after 3 hours.)
"""

from fractions import Fraction

import pytest

from helpers import expected_name, make_video, read_frame, verify
from vsplit import split

pytestmark = pytest.mark.slow

CASES = [
    # rate, hours, container, keep every K
    ("30000/1001", 1, "mp4", 300),
    ("30000/1001", 1, "ts", 299),
    ("24000/1001", 3, "mp4", 997),
    ("60000/1001", 1, "mov", 1000),
    ("25", 3, "mkv", 1013),
]


@pytest.mark.parametrize("rate,hours,ext,K", CASES)
def test_hours_long_video_exact(rate, hours, ext, K, vids, tmp_path):
    r = Fraction(rate)
    n = int(hours * 3600 * r)
    video = make_video(vids / f"long_{rate.replace('/', '_')}_{hours}h.{ext}", rate=rate, frames=n)
    res = split(video, tmp_path / "out", every=K, fmt="jpg", decimals=6)
    verify(res, video, nominal_rate=r)
    last = res.frames[-1]
    assert last.source_index == (n - 1) // K * K
    assert last.path.stem == expected_name(Fraction(last.source_index) / r, 6)
    assert read_frame(last.path) == last.source_index


def test_frame_one_hour_in_at_29_97(vids, tmp_path):
    r = Fraction(30000, 1001)
    video = make_video(vids / "long_30000_1001_1h.mp4", rate="30000/1001", frames=int(3600 * r))
    res = split(video, tmp_path / "out", every=1798, decimals=9)   # 1798 frames ~ 59.993 s
    by_n = {f.source_index: f for f in res.frames}
    f = by_n[1798 * 60]                              # frame 107880
    assert f.time == Fraction(107880 * 1001, 30000)  # 3599.596 s exactly
    assert f.path.name == "3599.596000000.png"
