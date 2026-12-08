"""Locating and invoking FFmpeg / FFprobe safely.

All media tools are invoked with argument lists (never a shell string), and
input paths are passed as absolute ``file:`` URLs so that a file name can never
be interpreted as an option or as another FFmpeg protocol.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path


class MediaToolError(RuntimeError):
    """FFmpeg/FFprobe is missing or failed to run."""


_ENV_OVERRIDES = {"ffmpeg": "AWB_FFMPEG", "ffprobe": "AWB_FFPROBE"}


def find_tool(name: str) -> str:
    """Return the executable for ``ffmpeg`` or ``ffprobe``.

    ``AWB_FFMPEG`` / ``AWB_FFPROBE`` environment variables take precedence over ``PATH``.
    """
    override = os.environ.get(_ENV_OVERRIDES[name])
    if override:
        if not Path(override).is_file():
            raise MediaToolError(f"{_ENV_OVERRIDES[name]} points to a missing file: {override}")
        return override
    found = shutil.which(name)
    if not found:
        raise MediaToolError(
            f"'{name}' was not found on PATH. Install FFmpeg (https://ffmpeg.org/download.html) "
            f"or set {_ENV_OVERRIDES[name]}."
        )
    return found


@lru_cache(maxsize=None)
def tool_version(name: str) -> str:
    """Version string reported by ``<tool> -version`` (e.g. ``6.1.1-3ubuntu5``)."""
    exe = find_tool(name)
    try:
        out = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:  # pragma: no cover - environment failure
        raise MediaToolError(f"Could not run {name}: {exc}") from exc
    first_line = out.stdout.splitlines()[0] if out.stdout else ""
    parts = first_line.split()
    # "ffprobe version 6.1.1-3ubuntu5 Copyright (c) ..."
    if len(parts) >= 3 and parts[1] == "version":
        return parts[2]
    return "unknown"


def media_url(path: Path) -> str:
    """Absolute ``file:`` URL for FFmpeg; protects against option/protocol injection."""
    return "file:" + str(Path(path).resolve())


def input_args(path: Path, *, decoder_override: str | None = None) -> list[str]:
    """FFmpeg/FFprobe arguments that open ``path`` as the input, and nothing else.

    ``decoder_override`` forces an audio decoder (``-c:a``) for the few files whose
    header FFmpeg misreads; it comes from the probe, never from user input.
    """
    args: list[str] = []
    if decoder_override:
        args += ["-c:a", decoder_override]
    return [*args, "-i", media_url(path)]


def scrub_paths(message: str, path: Path, label: str | None = None) -> str:
    """Replace the absolute path in tool messages with ``label`` (default: the base name).

    Keeps local paths out of reports and logs; ``label`` lets callers show the name the
    user knows the file by when it is stored under a different internal name.
    """
    resolved = str(Path(path).resolve())
    name = label or Path(path).name
    return message.replace("file:" + resolved, name).replace(resolved, name)
