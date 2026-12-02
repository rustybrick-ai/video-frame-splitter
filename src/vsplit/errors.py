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


class UncertainTiming(VsplitError):
    """Some frame times cannot be trusted, so nothing was written.

    ``reasons`` lists why. Pass ``allow_uncertain=True`` to split anyway; the
    reasons are then returned as warnings.
    """

    def __init__(self, message: str, reasons: list) -> None:
        super().__init__(message)
        self.reasons = reasons


class Cancelled(VsplitError):
    """The run was cancelled by the caller."""
