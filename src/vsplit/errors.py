"""Exceptions raised by vsplit."""

from __future__ import annotations


class VsplitError(Exception):
    """Any failure the user can act on (bad input, ffmpeg error, ...)."""


class FFmpegNotFound(VsplitError):
    """ffmpeg / ffprobe could not be located."""


class OutputConflict(VsplitError):
    """The output folder already holds frames from an earlier run."""

    def __init__(self, message: str, existing: list) -> None:
        super().__init__(message)
        self.existing = existing


class Cancelled(VsplitError):
    """The run was cancelled by the caller."""
