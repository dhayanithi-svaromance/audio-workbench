# Existing tools to learn from

Audio Workbench should not reinvent what established tools already do well. This matrix records what each tool is for, what Audio Workbench should learn from it, and which licence applies.

**Status of this document:** a starting point. The "Known for" and "Licence" columns come from the project specification and each project's public description. Entries marked *to verify* have **not** been confirmed against the project's current release, and no tool has been evaluated hands-on yet. Do not cite this table as a tested comparison.

No claim is made that Audio Workbench is the first or only tool of its kind.

| Tool | Known for | What to study | Interface | Licence | Hands-on evaluation |
|---|---|---|---|---|---|
| [Sonic Visualiser](https://www.sonicvisualiser.org/) | Waveform and spectrogram viewing, annotation layers, plugin-based analysis, synchronised playback | Timeline, layer and annotation interactions | Desktop app; Vamp plugins | GPL (*version to verify*) | Not done |
| [Tony](https://www.sonicvisualiser.org/) | Pitch and note transcription for solo vocal recordings | How pitch contours and note events are shown and corrected | Desktop app | GPL (*to verify*) | Not done |
| [Sonic Annotator](https://www.sonicvisualiser.org/) | Command-line batch feature extraction with Vamp plugins | Batch workflow and machine-readable output formats | CLI | GPL (*to verify*) | Not done |
| [Sonic Lineup](https://www.sonicvisualiser.org/) | Comparing several recordings or versions side by side | Multi-file comparison for research | Desktop app | GPL (*to verify*) | Not done |
| [Essentia](https://essentia.upf.edu/) | Spectral, temporal, tonal, rhythm, pitch and loudness algorithms | Candidate analysis backend | C++ library, Python bindings | AGPLv3; commercial licence available | Not done |
| [librosa](https://librosa.org/) | Research-oriented audio analysis in Python | Prototyping and independent cross-checks | Python library | ISC (*to verify at the version adopted*) | Not done |
| [FFmpeg / FFprobe](https://ffmpeg.org/) | Probing, decoding, encoding, resampling, large filter set | Already the media backend | CLI, libraries | LGPL or GPL depending on build | **In use** |
| [MediaInfo](https://mediaarea.net/en/MediaInfo) | Container, codec and stream metadata | Completeness and wording of technical reports | CLI, GUI, library | BSD-2-Clause (*to verify*) | Not done |
| [Audacity](https://www.audacityteam.org/) | Recording, editing, spectrograms, effects and cleanup | Approachable editing and effect preview | Desktop app | GPL (*version to verify*) | Not done |
| [Basic Pitch](https://github.com/spotify/basic-pitch) | Audio-to-MIDI with multipitch support and pitch bends; best on one instrument at a time | Candidate transcription adapter; keep pitch bends | Python library, CLI | Apache-2.0 for code (*model weights to verify separately*) | Not done |
| [MuScriptor](https://github.com/muscriptor/muscriptor) | Multi-instrument transcription to MIDI and sheet music | Score and transcription workflow | *To verify* | Model access requires accepting CC BY-NC 4.0, so not automatically usable commercially | Not done |
| [TwelveSwaras](https://github.com/twelveswaras/twelveswaras) | Carnatic and Hindustani raga identification, tonic estimation, ranked candidates | Essential reference for the Indian-music modules; compare, do not reimplement its model | *To verify* | Described as non-commercial, with restrictions on seed model and data; code, model and dataset terms to review separately | Not done |

## What a completed entry must contain

For each tool, before its row counts as evaluated:

1. What it does well, with the version tested.
2. What it does not support.
3. Whether it offers an API, CLI or plugin interface that Audio Workbench could call.
4. The licence of the exact component that would be used: code, model weights and data separately.
5. File formats it reads and writes that Audio Workbench should interoperate with.

## Findings so far

Only one comparison has actually been made:

- **FFprobe** reports stream facts reliably but not constant-versus-variable bitrate, and its container duration includes encoder padding for MP3. Audio Workbench therefore reports bitrate mode as unknown and shows decoded duration next to container duration.
