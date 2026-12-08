"""Hand-written WAV files with exactly known samples (no encoder involved)."""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

PCM_GUID = bytes.fromhex("0100000000001000800000aa00389b71")
FLOAT_GUID = bytes.fromhex("0300000000001000800000aa00389b71")


def write_wav(path: Path, data: np.ndarray, sample_rate: int, *, channel_mask: int | None = None) -> Path:
    """Write ``data`` (frames, channels); int16 -> 16-bit PCM, float32 -> IEEE float.

    With ``channel_mask`` the header is WAVE_FORMAT_EXTENSIBLE and declares that speaker layout.
    """
    data = np.atleast_2d(data.T).T if data.ndim == 1 else data
    frames, channels = data.shape
    if data.dtype == np.int16:
        tag, bits, guid, raw = 1, 16, PCM_GUID, data.astype("<i2").tobytes()
    elif data.dtype == np.float32:
        tag, bits, guid, raw = 3, 32, FLOAT_GUID, data.astype("<f4").tobytes()
    else:
        raise TypeError("int16 or float32 only")
    block = channels * bits // 8
    if channel_mask is None:
        fmt = struct.pack("<HHIIHH", tag, channels, sample_rate, sample_rate * block, block, bits)
    else:
        fmt = struct.pack("<HHIIHHHHI", 0xFFFE, channels, sample_rate, sample_rate * block, block, bits, 22, bits, channel_mask) + guid
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
    if tag == 3 and channel_mask is None:
        body += b"fact" + struct.pack("<II", 4, frames)
    body += b"data" + struct.pack("<I", len(raw)) + raw + (b"\x00" if len(raw) & 1 else b"")
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return path


def as_float(data: np.ndarray) -> np.ndarray:
    """What a bit-exact decode of int16 ``data`` must produce."""
    return data.astype(np.float32) / np.float32(32768.0)
