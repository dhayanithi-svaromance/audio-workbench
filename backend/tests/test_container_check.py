"""Header checks on hand-written files: declared audio data size, fmt chunk, Ogg end-of-stream."""

from __future__ import annotations

import os
import struct

import pytest

from audio_workbench.container_check import MAX_CHUNKS, inspect_headers

from wavefiles import (
    FLOAT_GUID,
    aiff,
    chunk,
    fmt_extensible,
    fmt_pcm,
    ogg_page,
    ramp,
    rf64_wave,
    riff_wave,
    wave64,
)

DATA = ramp(1000 * 4)  # 1000 frames of 16-bit stereo
STEREO = fmt_pcm(channels=2, rate=8000, bits=16)


def write(tmp_path, name: str, content: bytes):
    path = tmp_path / name
    path.write_bytes(content)
    return path


BUILDERS = {
    "wav": lambda data, declared=None: riff_wave(STEREO, data, data_size=declared),
    "rf64": lambda data, declared=None: rf64_wave(STEREO, data, declared=declared),
    "bw64": lambda data, declared=None: rf64_wave(STEREO, data, declared=declared, magic=b"BW64"),
    "w64": lambda data, declared=None: wave64(STEREO, data, declared=declared),
    "aiff": lambda data, declared=None: aiff(data, channels=2, declared=declared),
    "aifc": lambda data, declared=None: aiff(data, channels=2, declared=declared, compression=b"sowt"),
}
KIND = {"wav": "wav", "rf64": "rf64", "bw64": "rf64", "w64": "w64", "aiff": "aiff", "aifc": "aiff"}


@pytest.mark.parametrize("kind", BUILDERS)
def test_complete_file_has_nothing_missing(tmp_path, kind):
    extent = inspect_headers(write(tmp_path, f"ok.{kind}", BUILDERS[kind](DATA))).data_extent
    assert extent is not None and extent.container == KIND[kind]
    assert extent.declared_bytes == len(DATA)
    assert extent.missing_bytes == 0 and extent.missing_frames is None and extent.missing_seconds is None
    assert extent.present_frames == 1000


@pytest.mark.parametrize("kind", BUILDERS)
@pytest.mark.parametrize("kept_frames", [0, 1, 250, 999])
def test_truncation_on_a_frame_boundary_is_measured_exactly(tmp_path, kind, kept_frames):
    # The header still declares 1000 frames; the file holds only kept_frames. A cut on a frame
    # boundary is the case no decoder complains about.
    content = BUILDERS[kind](DATA[: kept_frames * 4], len(DATA))
    extent = inspect_headers(write(tmp_path, f"cut.{kind}", content)).data_extent
    assert extent.declared_bytes == 4000
    assert extent.missing_bytes == (1000 - kept_frames) * 4
    assert extent.missing_frames == 1000 - kept_frames
    assert extent.missing_seconds == pytest.approx((1000 - kept_frames) / 8000)


@pytest.mark.parametrize("kind", BUILDERS)
def test_cut_inside_a_frame_counts_the_partial_frame_as_missing(tmp_path, kind):
    content = BUILDERS[kind](DATA[:-6], len(DATA))  # one whole frame plus half of another is gone
    extent = inspect_headers(write(tmp_path, f"odd.{kind}", content)).data_extent
    assert extent.missing_bytes == 6
    assert extent.missing_frames == 2


@pytest.mark.parametrize("size_field", [0, 0xFFFFFFFF])
def test_streamed_wav_without_a_declared_size_is_not_flagged(tmp_path, size_field):
    extent = inspect_headers(write(tmp_path, "piped.wav", riff_wave(STEREO, DATA, data_size=size_field))).data_extent
    assert extent.declared_bytes is None
    assert extent.missing_bytes == 0 and extent.missing_frames is None
    assert extent.present_bytes == len(DATA)


def test_empty_data_chunk_is_declared_empty_not_streamed(tmp_path):
    extent = inspect_headers(write(tmp_path, "empty.wav", riff_wave(STEREO, b""))).data_extent
    assert extent.declared_bytes == 0 and extent.missing_bytes == 0


def test_rf64_uses_the_64_bit_size_from_ds64(tmp_path):
    five_gib = 5 * 1024**3  # declared size beyond 32 bits; only a little is present
    extent = inspect_headers(write(tmp_path, "big.rf64", rf64_wave(STEREO, DATA, declared=five_gib))).data_extent
    assert extent.declared_bytes == five_gib
    assert extent.missing_bytes == five_gib - len(DATA)
    assert extent.missing_frames == five_gib // 4 - 1000


def test_chunks_before_and_after_data_and_pad_bytes_are_handled(tmp_path):
    odd = ramp(1001)  # odd-sized 8-bit mono data needs a pad byte
    content = riff_wave(
        fmt_pcm(channels=1, rate=8000, bits=8), odd,
        before=chunk(b"LIST", b"INFOodd"), after=chunk(b"LIST", b"INFOtrailing text"),
    )
    facts = inspect_headers(write(tmp_path, "tagged.wav", content))
    assert facts.data_extent.declared_bytes == 1001 and facts.data_extent.missing_bytes == 0
    assert facts.wave_format.bits_per_sample == 8 and facts.wave_format.sub_format == "pcm"
    # The same file without its final pad byte and trailing chunk is still complete.
    bare = riff_wave(fmt_pcm(channels=1, rate=8000, bits=8), odd)[:-1]
    assert inspect_headers(write(tmp_path, "nopad.wav", bare)).data_extent.missing_bytes == 0


def test_compressed_wave_reports_bytes_but_no_frame_count(tmp_path):
    adpcm = struct.pack("<HHIIHH", 2, 2, 44100, 44359, 2048, 4)  # MS ADPCM
    content = riff_wave(adpcm, ramp(4096)[:1000], data_size=4096)
    extent = inspect_headers(write(tmp_path, "adpcm.wav", content)).data_extent
    assert extent.missing_bytes == 3096
    assert extent.missing_frames is None and extent.missing_seconds is None


@pytest.mark.parametrize(
    ("container_bits", "valid_bits", "guid_kind"),
    [(32, 24, "pcm"), (24, 20, "pcm"), (16, 12, "pcm"), (32, 32, "float")],
)
def test_extensible_fmt_chunk_is_parsed(tmp_path, container_bits, valid_bits, guid_kind):
    fmt = fmt_extensible(2, 48000, container_bits, valid_bits, mask=3,
                         **({"guid": FLOAT_GUID} if guid_kind == "float" else {}))
    wave = inspect_headers(write(tmp_path, "ext.wav", riff_wave(fmt, ramp(960)))).wave_format
    assert wave.extensible and wave.sub_format == guid_kind
    assert (wave.bits_per_sample, wave.valid_bits_per_sample) == (container_bits, valid_bits)
    assert (wave.channels, wave.sample_rate_hz, wave.channel_mask) == (2, 48000, 3)
    assert wave.block_align == 2 * container_bits // 8 and wave.is_linear


def test_plain_fmt_chunk_has_no_valid_bits(tmp_path):
    wave = inspect_headers(write(tmp_path, "plain.wav", riff_wave(STEREO, DATA))).wave_format
    assert not wave.extensible and wave.valid_bits_per_sample is None and wave.sub_format == "pcm"


def test_aiff_comm_after_ssnd_and_float_aifc(tmp_path):
    late = inspect_headers(write(tmp_path, "late.aiff", aiff(DATA[:2000], channels=2, declared=4000, comm_last=False)))
    assert late.data_extent.missing_frames == 500
    floaty = aiff(ramp(8 * 100), channels=2, bits=32, rate=96000, compression=b"fl32", declared=8 * 400)
    extent = inspect_headers(write(tmp_path, "f.aifc", floaty)).data_extent
    assert extent.missing_frames == 300 and extent.missing_seconds == pytest.approx(300 / 96000)
    # A compressed AIFF-C payload has no fixed frame size: bytes only.
    ulaw = aiff(ramp(100), channels=1, bits=16, compression=b"ulaw", declared=400)
    extent = inspect_headers(write(tmp_path, "u.aifc", ulaw)).data_extent
    assert extent.missing_bytes == 300 and extent.missing_frames is None


def test_ogg_end_of_stream_flag(tmp_path):
    pages = ogg_page(b"head", flags=0x02) + ogg_page(ramp(600), sequence=1) + ogg_page(ramp(300), flags=0x04, sequence=2)
    assert inspect_headers(write(tmp_path, "ok.ogg", pages)).ogg_ends_with_eos is True
    no_flag = ogg_page(b"head", flags=0x02) + ogg_page(ramp(600), sequence=1)
    assert inspect_headers(write(tmp_path, "live.ogg", no_flag)).ogg_ends_with_eos is False
    assert inspect_headers(write(tmp_path, "cut.ogg", pages[:-50])).ogg_ends_with_eos is False
    assert inspect_headers(write(tmp_path, "cuthdr.ogg", pages[: -(300 + 20)])).ogg_ends_with_eos is False
    # "OggS" inside the body of the last page must not be mistaken for a later page.
    tricky = ogg_page(b"head", flags=0x02) + ogg_page(b"xxOggS\x00\x00yy" + ramp(40), flags=0x04, sequence=1)
    assert inspect_headers(write(tmp_path, "tricky.ogg", tricky)).ogg_ends_with_eos is True


def test_other_formats_yield_no_facts(tmp_path):
    for name, content in [("x.flac", b"fLaC" + ramp(100)), ("x.mp3", b"ID3" + ramp(100)), ("empty.wav", b""),
                          ("short.wav", b"RIFF"), ("noise.wav", os.urandom(4096))]:
        facts = inspect_headers(write(tmp_path, name, content))
        assert facts.data_extent is None and facts.ogg_ends_with_eos is None
    assert inspect_headers(tmp_path / "missing.wav").data_extent is None  # never raises


def test_hostile_chunk_chain_is_bounded(tmp_path):
    # Tens of thousands of empty chunks before the data chunk: the walk stops, it does not spin.
    flood = b"".join(chunk(b"junk", b"") for _ in range(MAX_CHUNKS * 5))
    facts = inspect_headers(write(tmp_path, "flood.wav", riff_wave(STEREO, DATA, before=flood)))
    assert facts.data_extent is None
    # A chunk size pointing far past the end of the file simply ends the walk.
    lying = b"RIFF" + struct.pack("<I", 100) + b"WAVE" + b"junk" + struct.pack("<I", 0xFFFFFFF0)
    assert inspect_headers(write(tmp_path, "lying.wav", lying)).data_extent is None
    bad_w64 = wave64(STEREO, DATA)[:40] + b"data" + bytes(12) + struct.pack("<Q", 3)
    assert inspect_headers(write(tmp_path, "bad.w64", bad_w64)).data_extent is None


def test_header_check_does_not_modify_the_file(tmp_path):
    path = write(tmp_path, "ro.wav", riff_wave(STEREO, DATA[:100], data_size=4000))
    before = (path.read_bytes(), os.stat(path).st_mtime_ns)
    inspect_headers(path)
    assert (path.read_bytes(), os.stat(path).st_mtime_ns) == before


@pytest.mark.parametrize("exponent", [0x7FFE, 0x7000, 0x4400, 0x0001])
def test_absurd_aiff_sample_rate_exponent_does_not_raise(tmp_path, exponent):
    # 80-bit extended values go far beyond what a double holds (2.0 ** n raised OverflowError).
    data = bytearray(aiff(DATA[:400], channels=2))
    at = data.index(b"COMM") + 8 + 8  # chunk header, then channels (2), frames (4), sample size (2)
    data[at : at + 2] = struct.pack(">H", exponent)
    facts = inspect_headers(write(tmp_path, "odd.aiff", bytes(data)))
    extent = facts.data_extent
    assert extent is not None and extent.container == "aiff"  # the data size is still checked
    assert extent.missing_seconds is None
    if exponent in (0x7FFE, 0x7000, 0x4400):
        assert extent.sample_rate_hz is None or extent.sample_rate_hz > 1e300


def test_wavpack_mode_flag(tmp_path):
    def block(flags: int, version: int = 0x410) -> bytes:
        return b"wvpk" + struct.pack("<IHBBIIIII", 24, version, 0, 0, 44100, 0, 44100, flags, 0)

    assert inspect_headers(write(tmp_path, "a.wv", block(0x1821))).wavpack_hybrid is False
    assert inspect_headers(write(tmp_path, "b.wv", block(0x1821 | 0x8))).wavpack_hybrid is True
    assert inspect_headers(write(tmp_path, "c.wv", block(0x8, version=0x300))).wavpack_hybrid is None  # unknown layout
    assert inspect_headers(write(tmp_path, "d.wv", block(0x8)[:20])).wavpack_hybrid is None  # cut inside the header
    assert inspect_headers(write(tmp_path, "e.wav", riff_wave(fmt_pcm(), DATA[:100]))).wavpack_hybrid is None
