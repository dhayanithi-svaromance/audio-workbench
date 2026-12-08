import { useCallback, useEffect, useState } from "react";
import { getWaveform, type Envelope, type OpenedFile, type WaveformPeaks } from "../api";
import { formatBitrate, formatBytesShort, formatChannels, formatCount, formatSampleRate, formatTime, MISSING } from "../format";
import { decimalsForDuration, formatInterval } from "../format";
import { durationSummary, type DecodeState } from "../summary";
import { fullView, type Selection, type View } from "../timeline";
import { usePlayer } from "../usePlayer";
import { Issues } from "./Issues";
import { SelectionFields } from "./SelectionFields";
import { bitDepthText, TechnicalPanel } from "./TechnicalPanel";
import { Transport } from "./Transport";
import { Waveform, type ViewUpdate } from "./Waveform";

const WAVEFORM_BUCKETS = 8000;

export type Tab = "overview" | "technical";

interface Props {
  file: OpenedFile;
  tab: Tab;
  /**
   * False while another file is being shown. The view stays mounted (hidden) so its
   * selection, zoom, loop and playhead are still there on return; its audio is released.
   */
  active?: boolean;
}

type WaveState =
  | { status: "loading" }
  | { status: "ready"; envelope: Envelope<WaveformPeaks> }
  | { status: "error"; message: string };

export function FileView({ file, tab, active = true }: Props) {
  const rep = file.technical.analysis.results;
  const stream = rep.audio_streams[0];
  const [wave, setWave] = useState<WaveState>({ status: "loading" });
  const [selection, setSelection] = useState<Selection | null>(null);
  const [loop, setLoop] = useState(false);
  const [view, setView] = useState<View | null>(null);
  // The selection while it is being dragged; undefined when no drag is in progress.
  const [preview, setPreview] = useState<Selection | null | undefined>(undefined);
  const shownSelection = preview !== undefined ? preview : selection;
  const changeView = useCallback(
    (update: ViewUpdate) => setView((v) => (v === null ? v : typeof update === "function" ? update(v) : update)),
    [],
  );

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
  // Nothing was decoded: there is no timeline to draw and nothing to play.
  const hasSamples = peaks !== null && peaks.decoded_frames > 0 && duration > 0;
  const decodeState: DecodeState = !stream ? "none" : wave.status === "loading" ? "pending" : wave.status === "ready" ? "done" : "failed";
  const durationCell = durationSummary(decodeState, peaks ? duration : null, rep.container.duration_seconds);
  // Audio is only requested for a file with decoded samples, and only while its view is shown.
  const player = usePlayer(active && hasSamples ? file.playback.url : null, selection, loop);
  const issues = [
    ...file.technical.analysis.errors,
    ...file.technical.analysis.warnings,
    ...(envelope ? [...envelope.analysis.errors, ...envelope.analysis.warnings] : []),
  ];

  return (
    <article className="file-view" aria-label={file.display_name} hidden={!active}>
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
            <dt>Bitrate (declared)</dt>
            <dd>{formatBitrate(stream?.bitrate_bps)}</dd>
          </div>
          <div>
            <dt>{durationCell.label}</dt>
            <dd>{formatTime(durationCell.seconds, decimalsForDuration(durationCell.seconds))}</dd>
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
        {peaks && !hasSamples && (
          <p className="muted" role="status">
            No audio samples were decoded from this file, so there is no waveform to show and nothing to play.
          </p>
        )}
        {peaks && hasSamples && view && (
          <>
            <Waveform
              peaks={peaks}
              duration={duration}
              view={view}
              selection={shownSelection}
              player={player}
              onSelect={setSelection}
              onSelectionPreview={setPreview}
              onViewChange={changeView}
            />
            <Transport
              player={player}
              duration={duration}
              view={view}
              selection={selection}
              loop={loop}
              onLoopChange={setLoop}
              onViewChange={changeView}
            />
            <SelectionFields selection={shownSelection} duration={duration} loop={loop} onChange={setSelection} />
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
              {file.playback.note} Waveform resolution: one column of data per{" "}
              {formatCount(peaks.samples_per_bucket, "sample")} ({formatInterval(peaks.samples_per_bucket / peaks.sample_rate_hz)}); each column shows the true minimum and maximum sample. Ctrl + scroll zooms, Shift + scroll pans; on a
              touch screen, two fingers pan and zoom. The view follows the playhead during playback unless you have
              scrolled away from it or zoomed in closer than a quarter of a second.
            </p>
            <p className="muted small">
              Selection playback uses the browser's audio player: it normally stops within a few milliseconds after the
              selection end (later if the browser is busy or the tab is in the background), and each loop pass restarts
              after a short gap. It is for listening, not for sample-accurate or seamless loops.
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
        <TechnicalPanel file={file} waveform={envelope} decodeState={decodeState} />
      )}
    </article>
  );
}
