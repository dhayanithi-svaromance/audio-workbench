# Third-party notices

Audio Workbench's own code is MIT-licensed (see [LICENSE](LICENSE)). This file lists what it depends on. Versions are those in the lock files on 2026-12-09; licences are taken from each package's published metadata.

## Required external program (not bundled)

| Program | Used for | Licence |
|---|---|---|
| [FFmpeg / FFprobe](https://ffmpeg.org/) | Probing, decoding, encoding the playback proxy | **Depends on how the copy was built**: LGPL-2.1-or-later by default, GPL-2.0-or-later with `--enable-gpl`, version 3 of either with `--enable-version3`, and not redistributable with `--enable-nonfree` |

Audio Workbench does not include, link to or redistribute FFmpeg. It runs the copy you install as a separate program. To see the licence of your copy, run `ffmpeg -L`; to see its build options, run `ffmpeg -buildconf`. For reference, the Ubuntu build used in development (6.1.1-3ubuntu5) reports `--enable-gpl`.

Some codecs supported by FFmpeg are covered by patents in some countries. That is a matter between you and your FFmpeg distribution.

Any future installer that ships FFmpeg must be reviewed first: the exact build, its enabled libraries, and the resulting obligations.

## Core engine and local service (Python, runtime)

| Package | Version | Licence | Used for |
|---|---|---|---|
| [NumPy](https://numpy.org/) | 2.5.5 | BSD-3-Clause (bundled components: 0BSD, MIT, Zlib, CC0-1.0) | Waveform peaks, spectrogram (FFT) |
| [Pydantic](https://docs.pydantic.dev/) | 2.14.4 | MIT | Result schema and validation |
| [pydantic-core](https://github.com/pydantic/pydantic-core) | 2.50.5 | MIT | Dependency of Pydantic |
| [FastAPI](https://fastapi.tiangolo.com/) | 0.165.2 | MIT | Local HTTP service |
| [Starlette](https://www.starlette.io/) | 1.10.0 | BSD-3-Clause | Dependency of FastAPI |
| [Uvicorn](https://www.uvicorn.org/) | 0.56.0 | BSD-3-Clause | Runs the local service |
| [AnyIO](https://github.com/agronholm/anyio) | 4.16.0 | MIT | Dependency of Starlette |
| [Click](https://palletsprojects.com/p/click/) | 8.5.1 | BSD-3-Clause | Dependency of Uvicorn |
| [h11](https://github.com/python-hyper/h11) | 0.16.0 | MIT | Dependency of Uvicorn |
| [idna](https://github.com/kjd/idna) | 3.21 | BSD-3-Clause | Dependency of AnyIO |
| [annotated-types](https://github.com/annotated-types/annotated-types) | 0.8.0 | MIT | Dependency of Pydantic |
| [annotated-doc](https://github.com/fastapi/annotated-doc) | 0.0.7 | MIT | Dependency of FastAPI |
| [typing-extensions](https://github.com/python/typing_extensions) | 4.16.0 | PSF-2.0 | Dependency of several packages |
| [typing-inspection](https://github.com/pydantic/typing-inspection) | 0.4.5 | MIT | Dependency of Pydantic |
| [opentelemetry-api](https://opentelemetry.io/) | 1.46.1 | Apache-2.0 | Dependency of FastAPI (see note) |
| [exceptiongroup](https://github.com/agronholm/exceptiongroup) | 1.3.2 | MIT | Dependency of AnyIO, on Python 3.10 only |

The versions above are those selected for Python 3.12 and newer. On Python 3.10 and 3.11 the lock file selects older releases of some of these packages (for example NumPy 2.2.6 and 2.4.6), with the same licences.

**Note on `opentelemetry-api`.** FastAPI depends on this package. It is only the interface: no OpenTelemetry SDK and no exporter is installed or configured, so nothing is collected or sent. Audio Workbench has no telemetry. This was checked on the development machine: the SDK module is absent and the active tracer provider is the no-op proxy.

## Web UI (runtime)

| Package | Version | Licence | Used for |
|---|---|---|---|
| [React](https://react.dev/) | 19.3.1 | MIT | UI |
| [React DOM](https://react.dev/) | 19.3.1 | MIT | UI |
| [scheduler](https://github.com/facebook/react) | 0.28.0 | MIT | Dependency of React DOM |

The waveform and the spectrogram are drawn by this project's own code. No charting or audio library is included.

## Data included in the source

| Item | Where | Origin and licence |
|---|---|---|
| "Magma" colour map, sampled at 10 points | `frontend/src/spectrogram.ts` | From matplotlib, CC0, as stated in the source comment. Used to colour the spectrogram. |

## Development only (not part of a running install)

| Package | Version | Licence | Used for |
|---|---|---|---|
| [pytest](https://pytest.org/) | 9.2.0 | MIT | Python tests |
| [httpx2](https://pypi.org/project/httpx2/) | 2.18.1 | BSD-3-Clause | Test client for the local API |
| [Hatchling](https://hatch.pypa.io/) | 1.27 or newer, at build time | MIT | Builds the Python package. `backend/pyproject.toml` requires `hatchling>=1.27` so that the licence fields and the licence file are written into the package |
| [Vite](https://vite.dev/) | 8.4.2 | MIT | UI build and dev server |
| [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react) | 6.3.1 | MIT | UI build |
| [TypeScript](https://www.typescriptlang.org/) | 7.0.2 | Apache-2.0 | Type checking |
| [Vitest](https://vitest.dev/) | 4.1.12 | MIT | UI unit tests |
| @types/react, @types/react-dom, @types/node | 19.3.3, 19.3.0, 20.19.x | MIT | Type definitions |

Development tools bring their own transitive dependencies; see `backend/uv.lock` and `frontend/package-lock.json` for the complete list.

## Models, datasets and audio

None. This release contains no pretrained models, no datasets and no audio files. Test audio is created when the tests run, by FFmpeg or written byte by byte.

## Evaluated and not adopted

| Component | Licence | Decision |
|---|---|---|
| [WaveSurfer.js](https://wavesurfer.xyz/) 8.1.1 | BSD-3-Clause | Not used. It draws precomputed peaks as a mirrored envelope, which misrepresents asymmetric signals ([ADR 0006](docs/adr/0006-waveform-rendering.md)). |
| [Essentia](https://essentia.upf.edu/) | AGPL-3.0 (commercial licence available) | Not used. May be offered later only as an optional adapter ([ADR 0005](docs/adr/0005-licensing.md)). |

## Rules for adding anything

1. Add the package, version, licence and purpose to this file in the same change.
2. For a model, record three licences separately: the code, the weights and the training data. Publicly downloadable weights are not automatically free to reuse.
3. Copyleft, non-commercial or otherwise restricted components must be optional, off by default, and installed only by an explicit user action.
4. Do not bundle a model or dataset unless its licence and attribution terms allow it.
5. Re-check the licence at the exact version being added; licences change between releases.
