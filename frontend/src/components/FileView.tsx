import { useEffect, useState } from "react";
import { getWaveform, type Envelope, type OpenedFile, type WaveformPeaks } from "../api";
import { formatBitrate, formatBytesShort, formatChannels, formatSampleRate, formatTime, MISSING } from "../format";
import { fullView, normalizeSelection, zoomView, type Selection, type View } from "../timeline";
import { usePlayer } from "../usePlayer";
import { Issues } from "./Issues";
import { bitDepthText, TechnicalPanel } from "./TechnicalPanel";
import { Waveform } from "./Waveform";

const WAVEFORM_BUCKETS = 8000;

export type Tab = "overview" | "technical";

interface Props {
  file: OpenedFile;
  tab: Tab;
}

type WaveState =
  | { status: "loading" }
  | { status: "ready"; envelope: Envelope<WaveformPeaks> }
  | { status: "error"; message: string };

export function FileView({ file, tab }: Props) {
  const rep = file.technical.analysis.results;
  const stream = rep.audio_streams[0];
  const [wave, setWave] = useState<WaveState>({ status: "loading" });
  const [selection, setSelection] = useState<Selection | null>(null);
  const [loop, setLoop] = useState(false);
  const [view, setView] = useState<View | null>(null);
  const player = usePlayer(file.playback.url, selection, loop);

  useEffect(() => {
    if (!stream) {
      setWave({ status: "error", message: "This file has no audio stream to decode." });
      return;
    }
    const controller = new AbortController();
    setWave({ status: "loading" });
    getWaveform(file.file_id, WAVEFORM_BUCKETS, controller.signal)
      .then((envelope) => {
        setWave({ status: "ready", envelope });
        setView(fullView(envelope.analysis.results.decoded_duration_seconds));
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setWave({ status: "error", message: err instanceof Error ? err.message : "Could not decode the file." });
        }
      });
    return () => controller.abort();
  }, [file.file_id, stream]);

  const envelope = wave.status === "ready" ? wave.envelope : null;
  const peaks = envelope?.analysis.results ?? null;
  const duration = peaks?.decoded_duration_seconds ?? 0;
  const issues = [
    ...file.technical.analysis.errors,
    ...file.technical.analysis.warnings,
    ...(envelope ? [...envelope.analysis.errors, ...envelope.analysis.warnings] : []),
  ];

  const setSelectionEdge = (edge: "start" | "end", value: string) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return;
    const current = selection ?? { start: 0, end: duration };
    setSelection(normalizeSelection(edge === "start" ? n : current.start, edge === "end" ? n : current.end, duration));
  };

  return (
    <article className="file-view" aria-label={file.display_name}>
      <header className="file-header">
        <h2>{file.display_name}</h2>
        <dl className="summary">
          <div>
            <dt>Codec</dt>
            <dd>
              {stream?.codec_name ?? MISSING}
              {stream && stream.compression !== "unknown" ? ` · ${stream.compression}` : ""}
            </dd>
          </div>
          <div>
            <dt>Sample rate</dt>
            <dd>{formatSampleRate(stream?.sample_rate_hz)}</dd>
          </div>
          <div>
            <dt>Channels</dt>
            <dd>{formatChannels(stream?.channels, stream?.channel_layout)}</dd>
          </div>
          <div>
            <dt>Stored bit depth</dt>
            <dd>{stream ? bitDepthText(stream) : MISSING}</dd>
          </div>
          <div>
            <dt>Bitrate</dt>
            <dd>{formatBitrate(stream?.bitrate_bps)}</dd>
          </div>
          <div>
            <dt>Duration</dt>
            <dd>{formatTime(peaks ? duration : rep.container.duration_seconds)}</dd>
          </div>
          <div>
            <dt>Size</dt>
            <dd>{formatBytesShort(rep.size_bytes)}</dd>
          </div>
        </dl>
      </header>

      <section className="card wave-card" aria-label="Waveform and playback">
        {wave.status === "loading" && (
          <p className="muted" role="status">
            Decoding audio for the waveform…
          </p>
        )}
        {wave.status === "error" && (
          <p className="issue issue-error" role="alert">
            <span className="issue-label">Error</span>
            <span>{wave.message}</span>
          </p>
        )}
        {peaks && view && (
          <>
            <Waveform
              peaks={peaks}
              duration={duration}
              view={view}
              selection={selection}
              currentTime={player.currentTime}
              onSeek={player.seek}
              onSelect={setSelection}
              onViewChange={setView}
              onTogglePlay={player.toggle}
            />
            <div className="transport">
              <button
                type="button"
                className="button button-primary play"
                onClick={player.toggle}
                disabled={player.status !== "ready"}
                aria-pressed={player.playing}
              >
                {player.playing ? "Pause" : selection ? "Play selection" : "Play"}
              </button>
              <output className="clock" aria-label="Playhead position">
                {formatTime(player.currentTime)} <span className="muted">/ {formatTime(duration)}</span>
              </output>
              <label className="check">
                <input type="checkbox" checked={loop} onChange={(e) => setLoop(e.target.checked)} /> Loop selection
              </label>
              <span className="spacer" />
              <div className="button-group" role="group" aria-label="Zoom">
                <button type="button" className="button" onClick={() => setView(zoomView(view, 2, player.currentTime, duration))}>
                  Zoom in
                </button>
                <button type="button" className="button" onClick={() => setView(zoomView(view, 0.5, player.currentTime, duration))}>
                  Zoom out
                </button>
                <button type="button" className="button" onClick={() => setView(fullView(duration))}>
                  Fit
                </button>
              </div>
            </div>
            <div className="selection-row">
              <span className="field-label">Selection</span>
              <label>
                Start (s)
                <input
                  type="number"
                  min={0}
                  max={duration}
                  step={0.001}
                  value={selection ? Number(selection.start.toFixed(3)) : ""}
                  placeholder="—"
                  onChange={(e) => setSelectionEdge("start", e.target.value)}
                />
              </label>
              <label>
                End (s)
                <input
                  type="number"
                  min={0}
                  max={duration}
                  step={0.001}
                  value={selection ? Number(selection.end.toFixed(3)) : ""}
                  placeholder="—"
                  onChange={(e) => setSelectionEdge("end", e.target.value)}
                />
              </label>
              <span className="muted">
                {selection ? `Length ${formatTime(selection.end - selection.start)}` : "Drag on the waveform to select a region."}
              </span>
              <button type="button" className="button" disabled={!selection} onClick={() => setSelection(null)}>
                Clear
              </button>
            </div>
            {player.status === "loading" && (
              <p className="muted small" role="status">
                Preparing playback…
              </p>
            )}
            {player.status === "error" && (
              <p className="issue issue-warning" role="alert">
                <span className="issue-label">Warning</span>
                <span>Your browser could not play this audio. The analysis above is unaffected.</span>
              </p>
            )}
            <p className="muted small">
              {file.playback.note} Waveform resolution: one column of data per {peaks.samples_per_bucket.toLocaleString("en-US")}{" "}
              samples ({((peaks.samples_per_bucket / peaks.sample_rate_hz) * 1000).toFixed(2)} ms); each column shows the
              true minimum and maximum sample. Ctrl + scroll zooms, Shift + scroll pans.
            </p>
          </>
        )}
      </section>

      {tab === "overview" ? (
        <section className="card">
          <h3>Findings</h3>
          <Issues
            issues={issues}
            emptyText={
              envelope
                ? "No problems found by header inspection or by decoding the full stream."
                : "No problems found by header inspection so far."
            }
          />
          <p className="muted small">
            This release inspects technical properties and decode integrity only. Loudness, noise, clipping and music
            analysis are not implemented yet, so nothing is reported for them.
          </p>
        </section>
      ) : (
        <TechnicalPanel file={file} waveform={envelope} />
      )}
    </article>
  );
}
