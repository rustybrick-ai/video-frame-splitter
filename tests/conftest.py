import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture(scope="session")
def vids(tmp_path_factory):
    """Shared folder for generated test videos (cached for the session).

    VSPLIT_TEST_CACHE keeps them between runs (they are deterministic).
    """
    cache = os.environ.get("VSPLIT_TEST_CACHE")
    if cache:
        d = Path(cache)
        d.mkdir(parents=True, exist_ok=True)
        return d
    return tmp_path_factory.getbasetemp().parent / "vsplit-videos"


def pytest_report_header(config):
    from vsplit.ffmpeg_tools import ffmpeg_path, ffmpeg_version
    return f"ffmpeg: {ffmpeg_version()} ({ffmpeg_path()})"
