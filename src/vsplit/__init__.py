"""vsplit: split a video into frames named by their exact time in seconds."""

from .core import (
    FORMATS, MANIFEST, ROTATIONS, Frame, SplitResult, decimation_factor,
    default_out_dir, format_seconds, preview, split,
)
from .errors import Cancelled, FFmpegNotFound, OutputConflict, UncertainTiming, VsplitError

__version__ = "1.0.0"

__all__ = [
    "split", "preview", "format_seconds", "decimation_factor", "default_out_dir",
    "Frame", "SplitResult", "FORMATS", "ROTATIONS", "MANIFEST",
    "VsplitError", "FFmpegNotFound", "OutputConflict", "UncertainTiming", "Cancelled", "__version__",
]
