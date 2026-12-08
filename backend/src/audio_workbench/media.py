"""Locating and invoking FFmpeg / FFprobe safely.

All media tools are invoked with argument lists (never a shell string), and
input paths are passed as absolute ``file:`` URLs so that a file name can never
be interpreted as an option or as another FFmpeg protocol.

Every input must be opened through :func:`safe_input_args`. It adds two more
restrictions that keep FFmpeg from opening any file other than the one named:

* ``-protocol_whitelist file``: only the local-file protocol is available, so
  nothing reaches ``concat:``, ``subfile:``, ``data:``, ``pipe:``, ``http:`` ...
* ``-format_whitelist <ALLOWED_DEMUXERS>``: playlist, script, image-sequence and
  other "virtual" demuxers (HLS, DASH, ffconcat, IMF, image2 patterns, VobSub
  index files, ...) are refused before they can read anything they refer to.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path


class MediaToolError(RuntimeError):
    """FFmpeg/FFprobe is missing or failed to run."""


_ENV_OVERRIDES = {"ffmpeg": "AWB_FFMPEG", "ffprobe": "AWB_FFPROBE"}

# Demuxers that can make FFmpeg open something other than the named input, or that
# synthesise "media" from text. They are never allowed. This list documents *why* the
# allow-list below leaves them out; the allow-list is what is enforced.
REFUSED_DEMUXERS = frozenset(
    {
        # Playlists and scripts that name other files or URLs.
        "hls", "applehttp", "dash", "webm_dash_manifest", "concat", "imf", "sdp", "rtsp", "rtp", "sap",
        # File-name patterns and companion files: image sequences, VobSub (.idx opens .sub),
        # Magic Lantern (.MLV opens .M00, .M01, ...).
        "image2", "image2pipe", "alias_pix", "brender_pix", "vobsub", "mlv",
        # Text rendered or synthesised into pictures or sound; not stored media.
        "tty", "bin", "xbin", "adf", "idf", "sbg", "svg_pipe", "ffmetadata", "data",
        # Script hosts and capture devices (never auto-detected; listed for completeness).
        "avisynth", "vapoursynth", "lavfi", "alsa", "fbdev", "iec61883", "jack", "kmsgrab", "libcdio",
        "libdc1394", "openal", "oss", "pulse", "video4linux2", "v4l2", "x11grab", "dvdvideo",
    }
)

# Self-contained, single-file demuxers (FFmpeg 6.1 list, reviewed one by one, plus later
# single-file audio additions). Anything not named here is refused: a demuxer added by a
# future FFmpeg release stays blocked until it has been reviewed and added.
ALLOWED_DEMUXERS = frozenset(
    (
        "3dostr 3g2 3gp 4xm aa aac aax ac3 ac4 ace acm act adp ads adx aea afc aiff aix alaw alp amr "
        "amrnb amrwb anm apac apc ape apm apng aptx aptx_hd apv aqtitle argo_asf argo_brp argo_cvg asf "
        "asf_o ass ast au av1 avi avr avs avs2 avs3 bethsoftvid bfi bfstm bink binka bit bitpacked "
        "bmp_pipe bmv boa bonk brstm c93 caf cavsvideo cdg cdxl cine codec2 codec2raw cri_pipe daud "
        "dcstr dds_pipe derf dfa dfpwm dhav dirac dnxhd dpx_pipe dsf dsicin dss dts dtshd dv dvbsub "
        "dvbtxt dxa ea eac3 ea_cdata epaf evc exr_pipe f32be f32le f64be f64le film_cpk filmstrip fits "
        "flac flic flv frm fsb fwse g722 g723_1 g726 g726le g728 g729 gdv gem_pipe genh gif gif_pipe gsm "
        "gxf h261 h263 h264 hca hcom hdr_pipe hevc hnm iamf ico idcin iff ifv ilbc ingenient ipmovie ipu "
        "ircam iss iv8 ivf ivr j2k_pipe jacosub jpegls_pipe jpeg_pipe jpegxl_anim jpegxl_pipe jv kux "
        "kvag laf lc3 libgme libopenmpt live_flv lmlm4 loas lrc luodat lvf lxf m4a m4v matroska mca mcc "
        "mgsts microdvd mj2 mjpeg mjpeg_2000 mlp mm mmf mods moflex mov mp3 mp4 mpc mpc8 mpeg mpegts "
        "mpegtsraw mpegvideo mpjpeg mpl2 mpsub msf msnwctcp msp mtaf mtv mulaw musx mv mvi mxf mxg nc "
        "nistsphere nsp nsv nut nuv obu ogg oma osq paf pam_pipe pbm_pipe pcx_pipe pdv pfm_pipe pgm_pipe "
        "pgmyuv_pipe pgx_pipe phm_pipe photocd_pipe pictor_pipe pjs pmp png_pipe pp_bnk ppm_pipe "
        "psd_pipe psxstr pva pvf qcp qdraw_pipe qoa qoi_pipe r3d rawvideo rcwt realtext redspark rka rl2 "
        "rm roq rpl rsd rso s16be s16le s24be s24le s32be s32le s337m s8 sami sbc scc scd sdns sdr2 sds "
        "sdx ser sga sgi_pipe shn siff simbiosis_imx sln smjpeg smk smush sol sox spdif srt stl "
        "subviewer subviewer1 sunrast_pipe sup svag svs swf tak tedcaptions thp tiertexseq "
        "tiff_pipe tmv truehd tta txd ty u16be u16le u24be u24le u32be u32le u8 usm v210 v210x vag "
        "vbn_pipe vc1 vc1test vidc vividas vivo vmd voc vpk vplayer vqf vvc w64 wady wav wavarc wc3movie "
        "webm webp_pipe webvtt wsaud wsd wsvqa wtv wv wve xa xbm_pipe xmd xmv xpm_pipe xvag xwd_pipe "
        "xwma yop yuv4mpegpipe"
    ).split()
)

ALLOWED_PROTOCOLS = "file"

# What FFmpeg/FFprobe print when the detected demuxer is not on the allow-list.
_REFUSED_FORMAT_MARKER = "Format not on whitelist"
REFUSED_FORMAT_MESSAGE = (
    "Refused: this is a playlist, script, image sequence or another container type that Audio Workbench "
    "does not open, because it is not a single self-contained media file. Nothing it refers to was read."
)

_POINTER = re.compile(r" @ 0x[0-9a-fA-F]+")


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
    """Absolute ``file:`` URL for FFmpeg; protects against option/protocol injection.

    Use :func:`safe_input_args` to build the input part of a command line; this URL
    alone does not stop playlist or script files from pulling in other files.
    """
    return "file:" + str(Path(path).resolve())


def safe_input_args(path: Path) -> list[str]:
    """Argument fragment that opens ``path`` as the input of ``ffprobe`` or ``ffmpeg``.

    Returns ``["-protocol_whitelist", "file", "-format_whitelist", "<names>", "-i", "file:<abs path>"]``.
    Both tools accept it unchanged. Per-input options (for example ``-c:a pcm_s32le``) go
    *before* this fragment; output options and the output go after it.

    With these options FFmpeg opens exactly one file. When the content is detected as a
    refused demuxer the tool exits with an error containing "Format not on whitelist"
    (see :func:`is_refused_format`) before reading anything the file refers to.
    """
    return [
        "-protocol_whitelist", ALLOWED_PROTOCOLS,
        "-format_whitelist", ",".join(sorted(ALLOWED_DEMUXERS)),
        "-i", media_url(path),
    ]


def is_refused_format(tool_output: str) -> bool:
    """True when FFmpeg/FFprobe rejected the input because its demuxer is not allowed."""
    return _REFUSED_FORMAT_MARKER in tool_output


def clean_tool_message(message: str) -> str:
    """Make an FFmpeg/FFprobe log line stable and short: no pointer values, no allow-list dump."""
    if is_refused_format(message):
        return REFUSED_FORMAT_MESSAGE
    return _POINTER.sub("", message)


def scrub_paths(message: str, path: Path, label: str | None = None) -> str:
    """Replace the absolute path in tool messages with ``label`` (default: the base name).

    Keeps local paths out of reports and logs; ``label`` lets callers show the name the
    user knows the file by when it is stored under a different internal name.
    """
    resolved = str(Path(path).resolve())
    name = label or Path(path).name
    return message.replace("file:" + resolved, name).replace(resolved, name)


_SURROGATE = re.compile("[\ud800-\udfff]")


def _show_surrogate(match: re.Match[str]) -> str:
    code = ord(match.group())
    # U+DC80..U+DCFF is how Python carries an undecodable byte 0x80..0xFF of a file name.
    return f"\\x{code - 0xDC00:02x}" if 0xDC80 <= code <= 0xDCFF else f"\\u{code:04x}"


def display_text(text: str) -> str:
    """Return ``text`` in a form that can always be encoded as UTF-8.

    On POSIX a file name that is not valid UTF-8 reaches Python with "surrogate escapes".
    Those cannot be written to JSON, CSV or a terminal. Each undecodable byte is shown as
    ``\\xNN`` (for example ``caf\\xe9.wav``), which keeps the name recognisable and lets
    the original bytes be reconstructed; any other lone surrogate is shown as ``\\uNNNN``.
    Valid text is returned unchanged.
    """
    return _SURROGATE.sub(_show_surrogate, text)


def has_undecodable_bytes(text: str) -> bool:
    """True when ``text`` (typically a file name) cannot be encoded as UTF-8 as it stands."""
    return _SURROGATE.search(text) is not None
