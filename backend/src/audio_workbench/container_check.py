"""Read-only header checks that FFprobe does not make.

FFprobe reports what it can *read*. For several containers that hides damage: when a
WAV file is cut short, FFprobe quietly derives the duration from the bytes that are
left, so the report looks healthy. This module reads the few header bytes that say how
much audio the file *claims* to hold and compares that with what is present.

It also reads the WAVE ``fmt`` chunk, because FFprobe does not expose the number of
valid bits of a WAVE_FORMAT_EXTENSIBLE file and can pick the wrong decoder for it, and
the mode flag of a WavPack file, because FFprobe does not say whether it is lossless.

Everything here opens the file read-only, reads a bounded number of small header
blocks (never the audio itself) and never raises for malformed input: a header that
cannot be understood simply yields no facts.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, Literal

MAX_CHUNKS = 4096  # upper bound on chunk headers walked in one file
OGG_MAX_PAGE_BYTES = 27 + 255 + 255 * 255
_UNKNOWN_32 = 0xFFFFFFFF

_KS_GUID_TAIL = bytes.fromhex("000000001000800000aa00389b71")  # KSDATAFORMAT_SUBTYPE_* base
_AMBISONIC_GUID_TAIL = bytes.fromhex("00002107d3118644c8c1ca000000")  # B-format sub-types
_W64_GUID_TAIL = bytes.fromhex("f3acd3118cd100c04f8edb8a")
_W64_RIFF = b"riff" + bytes.fromhex("2e91cf11a5d628db04c10000")

WAVE_FORMAT_PCM = 0x0001
WAVE_FORMAT_IEEE_FLOAT = 0x0003
WAVE_FORMAT_EXTENSIBLE = 0xFFFE

# AIFF-C compression types that store plain (uncompressed) samples -> bytes per sample.
# None means "use the COMM sample size".
_AIFC_LINEAR: dict[bytes, int | None] = {
    b"NONE": None, b"twos": None, b"sowt": None, b"raw ": None,
    b"in24": 3, b"in32": 4, b"fl32": 4, b"FL32": 4, b"fl64": 8, b"FL64": 8,
}


@dataclass(frozen=True)
class WaveFormat:
    """Fields of a WAVE ``fmt`` chunk (RIFF, RF64/BW64 or Sony Wave64)."""

    format_tag: int
    channels: int
    sample_rate_hz: int
    avg_bytes_per_second: int
    block_align: int
    bits_per_sample: int  # size of one stored sample ("container" bits)
    extensible: bool = False
    valid_bits_per_sample: int | None = None  # WAVE_FORMAT_EXTENSIBLE only
    channel_mask: int | None = None
    sub_format: Literal["pcm", "float", "other"] = "other"  # resolved through the extensible GUID
    big_endian: bool = False  # RIFX

    @property
    def is_linear(self) -> bool:
        """True for uncompressed integer or float PCM, where one block is exactly one frame."""
        return self.sub_format in ("pcm", "float") and self.block_align > 0 and self.sample_rate_hz > 0


@dataclass(frozen=True)
class DataExtent:
    """Where the audio data sits and how much of the declared amount is present."""

    container: Literal["wav", "rf64", "w64", "aiff"]
    data_offset: int
    declared_bytes: int | None  # None: the header does not declare a size (streamed file)
    present_bytes: int
    bytes_per_frame: int | None = None  # set only for uncompressed PCM
    sample_rate_hz: float | None = None
    avg_bytes_per_second: int | None = None  # WAVE header value; an average for compressed data
    #: Bytes inside the RIFF chunk, after the declared audio data, that do not form valid chunks
    #: (plain RIFF/RIFX WAVE only). Players read only the declared data, so these are ignored.
    unchunked_bytes: int = 0

    @property
    def missing_bytes(self) -> int:
        if self.declared_bytes is None:
            return 0
        return max(0, self.declared_bytes - self.present_bytes)

    @property
    def missing_frames(self) -> int | None:
        """Whole or partial frames that are declared but not present (uncompressed PCM only)."""
        if not self.missing_bytes or not self.bytes_per_frame or self.declared_bytes is None:
            return None
        return self.declared_bytes // self.bytes_per_frame - self.present_bytes // self.bytes_per_frame

    @property
    def missing_seconds(self) -> float | None:
        frames = self.missing_frames
        if frames is None or not self.sample_rate_hz:
            return None
        return frames / self.sample_rate_hz

    @property
    def present_frames(self) -> int | None:
        if not self.bytes_per_frame:
            return None
        usable = self.present_bytes if self.declared_bytes is None else min(self.present_bytes, self.declared_bytes)
        return usable // self.bytes_per_frame


@dataclass(frozen=True)
class HeaderFacts:
    wave_format: WaveFormat | None = None
    data_extent: DataExtent | None = None
    ogg_ends_with_eos: bool | None = None  # None: not Ogg, or the last page could not be found
    wavpack_hybrid: bool | None = None  # None: not a WavPack (.wv) file


def inspect_headers(path: Path) -> HeaderFacts:
    """Return what the container header itself declares. Never raises for bad content."""
    try:
        size = Path(path).stat().st_size
        with open(path, "rb") as fh:
            magic = fh.read(16)
            if magic[:4] in (b"RIFF", b"RIFX", b"RF64", b"BW64") and magic[8:12] == b"WAVE":
                return _riff_wave(fh, size, magic[:4])
            if magic == _W64_RIFF:
                return _wave64(fh, size)
            if magic[:4] == b"FORM" and magic[8:12] in (b"AIFF", b"AIFC"):
                return _aiff(fh, size, compressed_variant=magic[8:12] == b"AIFC")
            if magic[:4] == b"OggS":
                return HeaderFacts(ogg_ends_with_eos=_ogg_last_page_has_eos(fh, size))
            if magic[:4] == b"wvpk":
                return HeaderFacts(wavpack_hybrid=_wavpack_is_hybrid(magic + fh.read(16)))
    except (OSError, struct.error, ValueError, ArithmeticError):
        pass
    return HeaderFacts()


# --------------------------------------------------------------------------- #
# WAVE (RIFF, RF64/BW64, Wave64)
# --------------------------------------------------------------------------- #


def _parse_fmt(body: bytes, endian: str = "<") -> WaveFormat | None:
    if len(body) < 16:
        return None
    tag, channels, rate, avg, align, bits = struct.unpack(endian + "HHIIHH", body[:16])
    extensible = tag == WAVE_FORMAT_EXTENSIBLE and len(body) >= 40
    valid_bits = mask = None
    if extensible:
        valid_bits, mask = struct.unpack(endian + "HI", body[18:24])
        guid = body[24:40]
        code = struct.unpack("<H", guid[:2])[0]
        known_family = guid[2:] in (_KS_GUID_TAIL, _AMBISONIC_GUID_TAIL)
        sub = {WAVE_FORMAT_PCM: "pcm", WAVE_FORMAT_IEEE_FLOAT: "float"}.get(code, "other") if known_family else "other"
    else:
        sub = {WAVE_FORMAT_PCM: "pcm", WAVE_FORMAT_IEEE_FLOAT: "float"}.get(tag, "other")
    return WaveFormat(
        format_tag=tag, channels=channels, sample_rate_hz=rate, avg_bytes_per_second=avg, block_align=align,
        bits_per_sample=bits, extensible=extensible, valid_bits_per_sample=valid_bits, channel_mask=mask,
        sub_format=sub,  # type: ignore[arg-type]
        big_endian=endian == ">",
    )


def _wave_extent(container: str, fmt: WaveFormat | None, data_offset: int, declared: int | None, size: int) -> DataExtent:
    linear = fmt is not None and fmt.is_linear
    return DataExtent(
        container=container,  # type: ignore[arg-type]
        data_offset=data_offset,
        declared_bytes=declared,
        present_bytes=max(0, size - data_offset),
        bytes_per_frame=fmt.block_align if fmt and linear else None,
        sample_rate_hz=float(fmt.sample_rate_hz) if fmt and linear else None,
        avg_bytes_per_second=fmt.avg_bytes_per_second if fmt and fmt.avg_bytes_per_second > 0 else None,
    )


def _riff_wave(fh: BinaryIO, size: int, magic: bytes) -> HeaderFacts:
    endian = ">" if magic == b"RIFX" else "<"
    is_rf64 = magic in (b"RF64", b"BW64")
    fmt: WaveFormat | None = None
    ds64_data_bytes: int | None = None
    pos = 12
    for _ in range(MAX_CHUNKS):
        fh.seek(pos)
        header = fh.read(8)
        if len(header) < 8:
            break
        chunk_id = header[:4]
        chunk_size = struct.unpack(endian + "I", header[4:])[0]
        body = pos + 8
        if chunk_id == b"ds64":
            block = fh.read(16)
            if len(block) == 16:
                ds64_data_bytes = struct.unpack("<QQ", block)[1]
        elif chunk_id == b"fmt ":
            fmt = _parse_fmt(fh.read(min(chunk_size, 40)), endian)
        elif chunk_id == b"data":
            declared: int | None
            if is_rf64 and ds64_data_bytes is not None and chunk_size in (0, _UNKNOWN_32):
                declared = ds64_data_bytes
            elif chunk_size == _UNKNOWN_32 or (chunk_size == 0 and size > body):
                declared = None  # streamed / written to a pipe: the size was never filled in
            else:
                declared = chunk_size
            extent = _wave_extent("rf64" if is_rf64 else "wav", fmt, body, declared, size)
            if not is_rf64 and declared is not None and not extent.missing_bytes:
                riff_end = _riff_end(fh, endian, size)
                if riff_end is not None:
                    stray = _unchunked_after(fh, body + declared + (declared & 1), riff_end, endian)
                    if stray:
                        extent = replace(extent, unchunked_bytes=stray)
            return HeaderFacts(wave_format=fmt, data_extent=extent)
        pos = body + chunk_size + (chunk_size & 1)
    return HeaderFacts(wave_format=fmt)


def _riff_end(fh: BinaryIO, endian: str, size: int) -> int | None:
    """End of the RIFF chunk as its header declares it, limited to the file; None if not declared."""
    fh.seek(4)
    raw = fh.read(4)
    if len(raw) < 4:
        return None
    riff_size = struct.unpack(endian + "I", raw)[0]
    if riff_size in (0, _UNKNOWN_32):
        return None
    return min(size, 8 + riff_size)


def _unchunked_after(fh: BinaryIO, pos: int, end: int, endian: str) -> int:
    """Bytes in ``[pos, end)`` that do not form a sequence of valid chunks (0 when they all do).

    A chunk is valid when its ID is printable ASCII and its body ends within ``end``. Chunks
    that usually follow the audio (LIST, id3, bext, ...) are skipped; so is one pad byte.
    """
    for _ in range(MAX_CHUNKS):
        if end - pos <= 1:
            return 0
        if end - pos < 8:
            return end - pos
        fh.seek(pos)
        header = fh.read(8)
        if len(header) < 8:
            return 0
        chunk_id = header[:4]
        chunk_size = struct.unpack(endian + "I", header[4:])[0]
        if not all(0x20 <= b <= 0x7E for b in chunk_id) or pos + 8 + chunk_size > end:
            return end - pos
        pos += 8 + chunk_size + (chunk_size & 1)
    return 0


def _wave64(fh: BinaryIO, size: int) -> HeaderFacts:
    fmt: WaveFormat | None = None
    pos = 40  # riff GUID (16) + size (8) + wave GUID (16)
    for _ in range(MAX_CHUNKS):
        fh.seek(pos)
        header = fh.read(24)
        if len(header) < 24:
            break
        guid = header[:16]
        chunk_size = struct.unpack("<Q", header[16:])[0]  # includes the 24-byte header
        if chunk_size < 24 or guid[4:] != _W64_GUID_TAIL:
            break
        if guid[:4] == b"fmt ":
            fmt = _parse_fmt(fh.read(min(chunk_size - 24, 40)))
        elif guid[:4] == b"data":
            return HeaderFacts(wave_format=fmt, data_extent=_wave_extent("w64", fmt, pos + 24, chunk_size - 24, size))
        pos += (chunk_size + 7) & ~7
    return HeaderFacts(wave_format=fmt)


# --------------------------------------------------------------------------- #
# AIFF / AIFF-C
# --------------------------------------------------------------------------- #


def _extended_to_float(raw: bytes) -> float | None:
    """Decode an 80-bit IEEE 754 extended value (the AIFF sample-rate field)."""
    if len(raw) != 10:
        return None
    sign_exponent, mantissa = struct.unpack(">HQ", raw)
    exponent = sign_exponent & 0x7FFF
    if exponent in (0, 0x7FFF) or mantissa == 0:
        return None
    try:
        value = math.ldexp(mantissa, exponent - 16383 - 63)
    except OverflowError:  # an exponent no sample rate can have (larger than a double holds)
        return None
    return -value if sign_exponent & 0x8000 else value


def _aiff(fh: BinaryIO, size: int, *, compressed_variant: bool) -> HeaderFacts:
    bytes_per_frame: int | None = None
    sample_rate: float | None = None
    sound: tuple[int, int] | None = None  # (data offset, declared bytes)
    comm_seen = False
    pos = 12
    for _ in range(MAX_CHUNKS):
        fh.seek(pos)
        header = fh.read(8)
        if len(header) < 8:
            break
        chunk_id = header[:4]
        chunk_size = struct.unpack(">I", header[4:])[0]
        body = pos + 8
        if chunk_id == b"COMM":
            comm_seen = True
            comm = fh.read(min(chunk_size, 22))
            if len(comm) >= 18:
                channels, _frames, sample_bits = struct.unpack(">HIH", comm[:8])
                sample_rate = _extended_to_float(comm[8:18])
                sample_bytes: int | None = (sample_bits + 7) // 8
                if compressed_variant:
                    kind = comm[18:22]
                    sample_bytes = (_AIFC_LINEAR[kind] or sample_bytes) if kind in _AIFC_LINEAR else None
                if channels and sample_bytes:
                    bytes_per_frame = channels * sample_bytes
        elif chunk_id == b"SSND":
            head = fh.read(8)
            if len(head) == 8 and chunk_size >= 8:
                offset = struct.unpack(">I", head[:4])[0]
                if offset <= chunk_size - 8:
                    sound = (body + 8 + offset, chunk_size - 8 - offset)
        if sound is not None and comm_seen:
            break  # both chunks seen (COMM may legally follow SSND)
        pos = body + chunk_size + (chunk_size & 1)
    if sound is None:
        return HeaderFacts()
    data_offset, declared = sound
    linear = bytes_per_frame is not None and bool(sample_rate)
    return HeaderFacts(
        data_extent=DataExtent(
            container="aiff",
            data_offset=data_offset,
            declared_bytes=declared,
            present_bytes=max(0, size - data_offset),
            bytes_per_frame=bytes_per_frame if linear else None,
            sample_rate_hz=sample_rate if linear else None,
        )
    )


# --------------------------------------------------------------------------- #
# WavPack
# --------------------------------------------------------------------------- #

WAVPACK_HYBRID_FLAG = 0x8


def _wavpack_is_hybrid(block_header: bytes) -> bool | None:
    """Whether the first WavPack block is in hybrid mode.

    WavPack has a lossless mode and a "hybrid" mode whose main file is lossy (the
    difference to lossless lives in a separate ``.wvc`` correction file). FFprobe reports
    both as codec ``wavpack``; bit 3 of the block flags tells them apart.
    """
    if len(block_header) < 32:
        return None
    version = struct.unpack("<H", block_header[8:10])[0]
    if not 0x402 <= version <= 0x410:
        return None  # not a block layout this check knows
    return bool(struct.unpack("<I", block_header[24:28])[0] & WAVPACK_HYBRID_FLAG)


# --------------------------------------------------------------------------- #
# Ogg
# --------------------------------------------------------------------------- #


def _ogg_last_page_has_eos(fh: BinaryIO, size: int) -> bool | None:
    """True when the last Ogg page carries the end-of-stream flag.

    Ogg has no total-length field; a missing end-of-stream flag on the final page is the
    only header-level hint that the tail of the file is gone. A final page that runs past
    the end of the file counts as "no end-of-stream".
    """
    window = min(size, 2 * OGG_MAX_PAGE_BYTES)
    fh.seek(size - window)
    tail = fh.read(window)
    last_parsed: bool | None = None
    start = len(tail)
    while True:
        # Walk the capture patterns from the end. "OggS" can also occur by chance inside a
        # page body, so a page that ends exactly at the end of the file wins over the rest.
        start = tail.rfind(b"OggS", 0, start)
        if start < 0:
            return last_parsed
        page = tail[start:]
        if len(page) < 27 or page[4] != 0:
            verdict, exact = (False, False) if len(page) < 27 else (None, False)
        else:
            segments = page[26]
            length = 27 + segments + sum(page[27 : 27 + segments])
            if len(page) < 27 + segments or length > len(page):
                verdict, exact = False, False  # the page is cut off
            else:
                verdict, exact = bool(page[5] & 0x04), length == len(page)
        if exact:
            return verdict
        if last_parsed is None and verdict is not None:
            last_parsed = verdict
