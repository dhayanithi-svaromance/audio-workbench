# ADR 0005: MIT licence and a permissive-only core

Status: accepted (2026-12-08)

## Context

The project is open source. Candidate components have very different terms: Essentia is AGPLv3 (commercial licence available), some pretrained models are non-commercial, and FFmpeg builds vary between LGPL and GPL.

## Decision

- Audio Workbench's own code is MIT-licensed.
- The core depends only on permissively licensed libraries (MIT, BSD, Apache-2.0, PSF).
- Copyleft or restricted components (Essentia, non-commercial models, restricted datasets) may only be added as **optional adapters** that the user installs explicitly, are disabled by default, and are documented with their exact terms.
- Code licence, model-weight licence and training-data licence are recorded separately for every model.
- Every new dependency is added to `THIRD_PARTY_NOTICES.md` in the same change that introduces it.

## Consequences

- The MIT core can be reused widely, including commercially.
- Some strong analysis algorithms (Essentia) are not available by default. Phase 3 must either use permissive alternatives or offer Essentia as an optional adapter.
- If a future distribution bundles FFmpeg or an AGPL component, the obligations of that distribution must be reviewed before release.
