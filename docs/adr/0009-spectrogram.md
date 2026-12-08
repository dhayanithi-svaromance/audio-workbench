# ADR 0009: Spectrogram as calibrated level codes in a zoom pyramid

Status: accepted (2026-12-09)

## Context

A spectrogram for inspection must be trustworthy at every zoom: a click that lasts a millisecond has to stay visible when ten minutes are on screen, the colours have to mean a stated level, and the picture has to line up with the waveform to the sample. Computing a new transform for every zoom step would be slow and would make the picture depend on the zoom. Rendering images on the server would fix the colour map and the level range there.

## Decision

**Transform.** Short-time Fourier transform with a periodic Hann window of `n_fft` samples and a hop of `n_fft / 4`. Frame `k` is centred on sample `k × hop + hop / 2` and stands for samples `[k × hop, (k + 1) × hop)`, so the frames tile the file without gaps and the frame count is `ceil(decoded_frames / hop)`, where `decoded_frames` is the number of decoded sample frames. The signal is extended with zeros at both ends; the number of affected frames is reported. The transform is computed in double precision.

**Level.** `P = c × |X|² × 16 / n_fft²`, with `c = 1/4` for the DC and Nyquist bins. A sine at digital full scale whose frequency falls on a bin reads 0 dBFS; between bins it reads up to 1.42 dB lower (Hann scalloping). Noise is not calibrated per hertz: its reading depends on the window's noise bandwidth, which is reported.

**Storage.** Each cell is one byte: `code = round(16 × log10(P)) + 241`, limited to 0…255. One step is 0.625 dB, code 241 is 0 dBFS, code 1 is −150 dBFS, code 0 means "below −150.3 dBFS" (digital silence included) and code 255 means "+8.4 dBFS or more". No dither, no smoothing.

**Zoom.** A pyramid is stored: each level keeps the **maximum** of four columns of the level below, until a level has at most 256 columns. A tile at any zoom is the maximum over the frames and the frequency bins each cell covers, taken from the stored codes, so it is exact: a brief event is never averaged away, only shown wider than it is. The cell under the pointer reports how many frames and bins it combines.

**Channels.** The default shows, for each cell, the loudest channel (maximum of power, taken before quantising). There is no downmix, so out-of-phase content cannot cancel. Single channels can be selected.

**Transport.** The service sends raw codes (`rows × columns` bytes, highest band first) with the tile's exact geometry in a response header. The browser applies the colour map and the level range, so changing either needs no new request. A tile is drawn over exactly the time span it covers; parts of the view without data are hatched, not drawn as silence.

**Frequency axis.** Logarithmic or linear. A row shows the maximum of the bins whose centre lies in its band, or the single nearest bin when the band is narrower than a bin. The same function exists in Python and TypeScript and is pinned by shared test cases.

## Consequences

- Measured on the development machine for this release, while it was also running other work: the default spectrogram (2048-sample window) of ten minutes of 48 kHz stereo took 1.1 s of wall time and 3.5 s of CPU time spread over 4 threads, and a 1,600 × 400 tile was served from the stored pyramid in about 4 ms.
- Disk use is about `1.33 × (decoded_frames / hop) × (n_fft / 2 + 1)` bytes, which is close to 2.7 bytes per sample frame whatever the window size. For ten minutes at 48 kHz it measured 76.8 MB.
- Max-pooling makes dense material look louder when zoomed out than an averaged display would. This is the intended trade: nothing is hidden. An averaging mode can be added later as a separate, labelled display.
- The colour map is matplotlib's "magma" (CC0), sampled into a small table in the UI.
- NumPy's FFT is used. A faster FFT library was measured and rejected for now: the gain did not justify another 80 MB dependency.
