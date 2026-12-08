"""Hand-written audio container headers for tests (no audio files are committed).

Every helper returns bytes, so a test can cut, extend or corrupt them freely.
"""

from __future__ import annotations

import struct

PCM_GUID = bytes.fromhex("0100000000001000800000aa00389b71")
FLOAT_GUID = bytes.fromhex("0300000000001000800000aa00389b71")
W64_TAIL = bytes.fromhex("f3acd3118cd100c04f8edb8a")
W64_RIFF = b"riff" + bytes.fromhex("2e91cf11a5d628db04c10000")


def ramp(count: int, seed: int = 1) -> bytes:
    """Deterministic non-trivial payload bytes."""
    return bytes((seed + 7 * i) % 251 for i in range(count))


def fmt_pcm(channels: int = 1, rate: int = 8000, bits: int = 16, tag: int = 1) -> bytes:
    align = channels * bits // 8
    return struct.pack("<HHIIHH", tag, channels, rate, rate * align, align, bits)


def fmt_extensible(channels: int, rate: int, container_bits: int, valid_bits: int, guid: bytes = PCM_GUID,
                   mask: int = 0) -> bytes:
    align = channels * container_bits // 8
    return struct.pack("<HHIIHHHHI", 0xFFFE, channels, rate, rate * align, align, container_bits, 22, valid_bits,
                       mask) + guid


def chunk(chunk_id: bytes, body: bytes, *, size: int | None = None) -> bytes:
    declared = len(body) if size is None else size
    return chunk_id + struct.pack("<I", declared) + body + (b"\x00" if len(body) % 2 else b"")


def riff_wave(fmt: bytes, data: bytes, *, data_size: int | None = None, before: bytes = b"", after: bytes = b"",
              magic: bytes = b"RIFF") -> bytes:
    """A RIFF/WAVE file; ``data_size`` overrides the size written in the data chunk header."""
    body = b"WAVE" + before + chunk(b"fmt ", fmt) + chunk(b"data", data, size=data_size) + after
    return magic + struct.pack("<I", min(len(body), 0xFFFFFFFF)) + body


def rf64_wave(fmt: bytes, data: bytes, *, declared: int | None = None, magic: bytes = b"RF64") -> bytes:
    declared = len(data) if declared is None else declared
    align = struct.unpack("<H", fmt[12:14])[0]
    ds64 = struct.pack("<QQQI", 36 + 28 + len(fmt) + declared, declared, declared // align, 0)
    body = b"WAVE" + chunk(b"ds64", ds64) + chunk(b"fmt ", fmt) + b"data" + struct.pack("<I", 0xFFFFFFFF) + data
    return magic + struct.pack("<I", 0xFFFFFFFF) + body


def wave64(fmt: bytes, data: bytes, *, declared: int | None = None) -> bytes:
    def w64_chunk(name: bytes, body: bytes, size: int | None = None) -> bytes:
        total = 24 + (len(body) if size is None else size)
        pad = (-len(body)) % 8 if size is None else 0  # a cut-off file ends without padding
        return name + W64_TAIL + struct.pack("<Q", total) + body + b"\x00" * pad

    chunks = w64_chunk(b"fmt ", fmt) + w64_chunk(b"data", data, declared)
    return W64_RIFF + struct.pack("<Q", 40 + len(chunks)) + b"wave" + W64_TAIL + chunks


def _extended(rate: int) -> bytes:
    """80-bit IEEE 754 extended encoding of a positive integer (the AIFF sample-rate field)."""
    exponent = 16383 + rate.bit_length() - 1
    mantissa = rate << (64 - rate.bit_length())
    return struct.pack(">HQ", exponent, mantissa)


def aiff(data: bytes, *, channels: int = 1, rate: int = 8000, bits: int = 16, declared: int | None = None,
         compression: bytes | None = None, comm_last: bool = False) -> bytes:
    """AIFF, or AIFF-C when ``compression`` (a 4-byte type such as b"sowt") is given."""
    declared = len(data) if declared is None else declared
    frames = declared // (channels * ((bits + 7) // 8))
    comm_body = struct.pack(">HIH", channels, frames, bits) + _extended(rate)
    if compression:
        comm_body += compression + b"\x00\x00"  # empty Pascal string for the compression name
    comm = b"COMM" + struct.pack(">I", len(comm_body)) + comm_body
    ssnd = b"SSND" + struct.pack(">III", declared + 8, 0, 0) + data + (b"\x00" if len(data) % 2 else b"")
    body = (b"AIFC" if compression else b"AIFF") + (ssnd + comm if comm_last else comm + ssnd)
    return b"FORM" + struct.pack(">I", len(body)) + body


def ogg_page(payload: bytes, *, flags: int = 0, sequence: int = 0, serial: int = 1) -> bytes:
    """One Ogg page (checksum left as zero; the header check does not verify it)."""
    lacing = [255] * (len(payload) // 255) + [len(payload) % 255]
    return (b"OggS" + bytes([0, flags]) + struct.pack("<QIII", 0, serial, sequence, 0) + bytes([len(lacing)])
            + bytes(lacing) + payload)
