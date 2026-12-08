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

# What FFmpeg/FFprobe log when the detected demuxer is not on the allow-list:
#   "[hls @ 0x55d0c0de] [error] Format not on whitelist 'aac,ac3,...'"
# The name in the first brackets is the demuxer FFmpeg detected. Only a log line counts:
# the same words inside a file name (which FFmpeg also prints) are not a refusal.
_REFUSED_FORMAT_LINE = re.compile(
    r"^\[(?P<name>[A-Za-z0-9_,.+-]+)(?: @ 0x[0-9a-fA-F]+)?\] (?:\[[a-z]+\] )?Format not on whitelist '",
    re.MULTILINE,
)
_REFUSAL_REASON = (
    "a type Audio Workbench does not open. Only single, self-contained media files are opened; playlists, "
    "scripts, image sequences and similar types are refused. No other file was opened."
)
REFUSED_FORMAT_MESSAGE = "Refused: FFprobe identified this file as " + _REFUSAL_REASON


def refused_format_message(detected: str | None = None) -> str:
    """Plain-language, path-free refusal text, naming the demuxer FFmpeg detected when it is known.

    The text only states what was determined: which type FFmpeg detected (often a guess from
    the file name or the first bytes) and that it is not opened. It does not claim to know
    what the file "really" is.
    """
    if not detected:
        return REFUSED_FORMAT_MESSAGE
    return f"Refused: FFprobe identified this file as '{detected}', " + _REFUSAL_REASON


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


def refused_format_name(tool_output: str) -> str | None:
    """Name of the refused demuxer in FFmpeg/FFprobe log output, or ``None`` when nothing was refused.

    Pass output from which the input path has already been removed (:func:`scrub_paths`)
    whenever the path is not trusted: a file name may contain line breaks.
    """
    match = _REFUSED_FORMAT_LINE.search(tool_output)
    return match["name"] if match else None


def is_refused_format(tool_output: str) -> bool:
    """True when FFmpeg/FFprobe rejected the input because its demuxer is not allowed."""
    return refused_format_name(tool_output) is not None


def clean_tool_message(message: str) -> str:
    """Make an FFmpeg/FFprobe log line stable and short: no pointer values, no allow-list dump."""
    refused = refused_format_name(message)
    if refused is not None:
        return refused_format_message(refused)
    return _POINTER.sub("", message)


# av_log() replaces these bytes with "?" before printing (libavutil/log.c, sanitize()).
_FFMPEG_LOG_MASKED = {code: "?" for code in (*range(0x01, 0x08), *range(0x0E, 0x20))}
_SURROGATE = re.compile("[\ud800-\udfff]")
_PLACEHOLDER = "\x00awb-input\x00"  # NUL cannot occur in a path or in the label


def _spellings(text: str) -> list[str]:
    """``text`` as it can appear in tool output: as it is, as av_log prints it, and after a
    lossy decode (undecodable bytes turned into U+FFFD). Longest first, without duplicates."""
    seen: dict[str, None] = {text: None}
    for variant in (text.translate(_FFMPEG_LOG_MASKED), _SURROGATE.sub("\ufffd", text)):
        seen.setdefault(variant, None)
        seen.setdefault(_SURROGATE.sub("\ufffd", variant.translate(_FFMPEG_LOG_MASKED)), None)
    return sorted(seen, key=len, reverse=True)


def scrub_paths(message: str, path: Path, label: str | None = None) -> str:
    """Replace the absolute path in tool messages with ``label`` (default: the base name).

    Keeps local paths out of reports and logs; ``label`` lets callers show the name the
    user knows the file by when it is stored under a different internal name.

    FFmpeg does not always print a path the way it was given: control characters come out
    as ``?``, and a caller may have decoded the output lossily. Every such spelling is
    replaced, then the folder the file is in, and as a last resort anything that still
    looks like a ``file:`` URL or an absolute path ending in the file's name.
    """
    resolved = Path(path).resolve()
    # A placeholder stands in for the label until every pass is done, so that a label which
    # itself looks like a path is never rewritten.
    message = message.replace(_PLACEHOLDER, "")
    for spelling in _spellings(str(resolved)):
        message = message.replace("file:" + spelling, _PLACEHOLDER).replace(spelling, _PLACEHOLDER)
    for spelling in _spellings(resolved.name):
        if spelling:
            tail = re.escape(spelling)
            message = re.sub(r"file:/[^\n]*?/" + tail, _PLACEHOLDER, message)
            # A bare absolute path starts a line or follows a space, quote or bracket. Text such
            # as "Album (2019)/CD 1/a.wav", a path relative to the scanned folder, is left alone.
            message = re.sub(r"(?:^|(?<=[\s'\"=(\[]))/(?:[^/\n]+/)+" + tail, _PLACEHOLDER, message, flags=re.MULTILINE)
    folder = str(resolved.parent)
    if len(folder) > 1:  # never the bare root "/"
        for spelling in _spellings(folder):
            message = message.replace("file:" + spelling + os.sep, "").replace(spelling + os.sep, "")
    return message.replace(_PLACEHOLDER, label or Path(path).name)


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
