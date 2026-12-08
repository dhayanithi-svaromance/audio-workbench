import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, getSpectrogramInfo, getWaveform, type Envelope, type OpenedFile, type SpectrogramInfo, type WaveformPeaks } from "../api";
import { formatBitrate, formatBytesShort, formatChannels, formatCount, formatDuration, formatSampleRate, MISSING } from "../format";
import { defaultNFft, formatFrequency, isDecodeGone, isGone, RecoveryBudget } from "../spectrogram";
import { durationSummary, playableUrl, type DecodeState } from "../summary";
import { fullView, type Selection, type View } from "../timeline";
import { useEnsured } from "../useEnsured";
import { usePlayer } from "../usePlayer";
import { Issues } from "./Issues";
import { JobProgress } from "./JobProgress";
import { SelectionFields } from "./SelectionFields";
import { DEFAULT_DB_MAX, DEFAULT_DB_MIN, Spectrogram, SpectrogramControls, type SpectrogramSettings } from "./Spectrogram";
import { bitDepthText, TechnicalPanel } from "./TechnicalPanel";
import { Transport } from "./Transport";
import { Waveform, type ViewUpdate } from "./Waveform";

/** Buckets in the whole-file overview. Zoomed views fetch finer data for the visible range. */
const OVERVIEW_BUCKETS = 8000;
const NO_PARAMS: Record<string, unknown> = {};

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
  | { status: "waiting" }
  | { status: "loading" }
  | { status: "ready"; envelope: Envelope<WaveformPeaks> }
  | { status: "error"; message: string };

type SpectrogramState =
  | { status: "waiting" }
  | { status: "ready"; key: string; envelope: Envelope<SpectrogramInfo> }
  | { status: "error"; key: string; message: string };

function describeResolution(samplesPerBucket: number, sampleRate: number): string {
  if (samplesPerBucket === 1) {
    return "Waveform resolution: individual samples. Zoomed in far enough, each sample is a point; the lines only join neighbouring samples and are not the reconstructed signal between them.";
  }
  const ms = (samplesPerBucket / sampleRate) * 1000;
  return `Waveform resolution: one column of data per ${formatCount(samplesPerBucket, "sample")} (${ms.toFixed(2)} ms); each column shows the true minimum and maximum sample.`;
}

/**
 * One open file. The work is done by the service in three background jobs, each shown
 * with its progress and a way to stop or restart it:
 *   decode (once) → waveform and findings; playback proxy (only when the browser cannot
 *   play the original); spectrogram (again for each window size or channel chosen).
 */
export function FileView({ file, tab, active = true }: Props) {
  const rep = file.technical.analysis.results;
  const stream = rep.audio_streams[0];
  const [wave, setWave] = useState<WaveState>({ status: "waiting" });
  const [waveAttempt, setWaveAttempt] = useState(0);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [loop, setLoop] = useState(false);
  const [view, setView] = useState<View | null>(null);
  const [resolution, setResolution] = useState<number | null>(null);
  // The selection while it is being dragged; undefined when no drag is in progress.
  const [preview, setPreview] = useState<Selection | null | undefined>(undefined);
  const shownSelection = preview !== undefined ? preview : selection;
  const changeView = useCallback(
    (update: ViewUpdate) => setView((v) => (v === null ? v : typeof update === "function" ? update(v) : update)),
    [],
  );

  // ------------------------------------------------------------------ decode
  const decode = useEnsured(file.file_id, "decode", NO_PARAMS, Boolean(stream));
  // Products the service lost after making them are requested again, AUTO_RECOVERIES times in
  // a row; a successful load resets the count.
  const recoveries = useRef(new RecoveryBudget());
  const recover = useCallback((what: string, retry: () => void): boolean => {
    if (!recoveries.current.take(what)) return false;
    retry();
    return true;
  }, []);
  const recoverDecode = useCallback(() => recover("decode", decode.retry), [recover, decode.retry]);
  // A Try again pressed by the user always gets a real attempt, whatever was used up automatically.
  const byUser = useCallback((action: () => void) => () => {
    recoveries.current.reset();
    action();
  }, []);

  useEffect(() => {
    if (!decode.ready) {
      setWave({ status: "waiting" });
      return;
    }
    const controller = new AbortController();
    setWave({ status: "loading" });
    getWaveform(file.file_id, { buckets: OVERVIEW_BUCKETS }, controller.signal)
      .then((envelope) => {
        recoveries.current.loaded("decode");
        setWave({ status: "ready", envelope });
        // Keep a view the user has already moved; a new file starts on the whole timeline.
        setView((v) => v ?? fullView(envelope.analysis.results.decoded_duration_seconds));
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        // The decoded audio was lost since it was made: decode again rather than show a dead end.
        if (err instanceof ApiError && isDecodeGone(err) && recoverDecode()) return;
        setWave({ status: "error", message: err instanceof Error ? err.message : "The waveform could not be loaded." });
      });
    return () => controller.abort();
  }, [file.file_id, decode.ready, waveAttempt]);

  const envelope = wave.status === "ready" ? wave.envelope : null;
  const peaks = envelope?.analysis.results ?? null;
  const duration = peaks?.decoded_duration_seconds ?? 0;
  // Nothing was decoded: there is no timeline to draw and nothing to play.
  const hasSamples = peaks !== null && peaks.decoded_frames > 0 && duration > 0;
  const decodeFailed = decode.step.status === "failed" || decode.step.status === "cancelled" || wave.status === "error";
  const decodeState: DecodeState = !stream ? "none" : envelope ? "done" : decodeFailed ? "failed" : "pending";
  const durationCell = durationSummary(decodeState, peaks ? duration : null, rep.container.duration_seconds);

  // ---------------------------------------------------------------- playback
  // The original bytes play at once. Anything else plays from a proxy the service encodes
  // from the decoded audio, so that what is heard is what was analysed.
  const playback = file.playback;
  const needsProxy = playback.kind === "decoded_proxy" && !playback.ready;
  const proxy = useEnsured(file.file_id, "proxy", NO_PARAMS, hasSamples && needsProxy);
  const playable = playback.kind === "original" || (playback.kind === "decoded_proxy" && (playback.ready || proxy.ready));
  // Audio is only requested for a file with decoded samples, and only while its view is shown.
  const player = usePlayer(playableUrl(active, hasSamples && playable, playback.url ?? ""), selection, loop);

  // ------------------------------------------------------------- spectrogram
  const [chosen, setChosen] = useState<SpectrogramSettings | null>(null);
  const defaults = useMemo<SpectrogramSettings | null>(
    () =>
      peaks
        ? { nFft: defaultNFft(peaks.sample_rate_hz), channel: "max", scale: "log", dbMin: DEFAULT_DB_MIN, dbMax: DEFAULT_DB_MAX }
        : null,
    [peaks],
  );
  const settings = chosen ?? defaults;
  const spectrogramParams = useMemo(
    () => (settings ? { n_fft: settings.nFft, channel: settings.channel } : NO_PARAMS),
    [settings?.nFft, settings?.channel],
  );
  const spectrogramKey = JSON.stringify(spectrogramParams);
  const spectrogram = useEnsured(file.file_id, "spectrogram", spectrogramParams, hasSamples && settings !== null);
  const [spectrogramState, setSpectrogramState] = useState<SpectrogramState>({ status: "waiting" });
  const [spectrogramAttempt, setSpectrogramAttempt] = useState(0);

  useEffect(() => {
    if (!spectrogram.ready || !settings) return;
    const controller = new AbortController();
    getSpectrogramInfo(file.file_id, { n_fft: settings.nFft, channel: settings.channel }, controller.signal)
      .then((info) => setSpectrogramState({ status: "ready", key: spectrogramKey, envelope: info }))
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        // Evicted or lost since it was made: compute it again rather than show a dead end.
        if (err instanceof ApiError && isGone(err) && recover(`spectrogram ${spectrogramKey}`, spectrogram.retry)) return;
        if (err instanceof ApiError && isDecodeGone(err) && recoverDecode()) return;
        const message = err instanceof Error ? err.message : "The spectrogram could not be loaded.";
        setSpectrogramState({ status: "error", key: spectrogramKey, message });
      });
    return () => controller.abort();
  }, [file.file_id, spectrogram.ready, spectrogramKey, spectrogramAttempt]);

  // A spectrogram or proxy job that failed because the decoded audio was lost: decode again.
  const spectrogramLostDecode = spectrogram.step.status === "failed" && isDecodeGone(spectrogram.step);
  const proxyLostDecode = proxy.step.status === "failed" && isDecodeGone(proxy.step);
  useEffect(() => {
    if (spectrogramLostDecode || proxyLostDecode) recoverDecode();
  }, [spectrogramLostDecode, proxyLostDecode, recoverDecode]);

  const spectrogramEnvelope =
    spectrogramState.status === "ready" && spectrogramState.key === spectrogramKey && spectrogram.ready
      ? spectrogramState.envelope
      : null;
  const spectrogramInfo = spectrogramEnvelope?.analysis.results ?? null;
  const changeSettings = (next: SpectrogramSettings) => {
    // A different window or channel needs a new computation: stop the one that is no longer wanted.
    if (settings && (next.nFft !== settings.nFft || next.channel !== settings.channel)) spectrogram.cancel();
    setChosen(next);
  };

  const issues = [
    ...file.technical.analysis.errors,
    ...file.technical.analysis.warnings,
    ...(envelope ? [...envelope.analysis.errors, ...envelope.analysis.warnings] : []),
    ...(spectrogramEnvelope ? [...spectrogramEnvelope.analysis.errors, ...spectrogramEnvelope.analysis.warnings] : []),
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
            <dt>{stream?.bitrate_source === "measured" ? "Bitrate (measured)" : "Bitrate (declared)"}</dt>
            <dd>{formatBitrate(stream?.bitrate_bps)}</dd>
          </div>
          <div>
            <dt>{durationCell.label}</dt>
            <dd>{formatDuration(durationCell.seconds)}</dd>
          </div>
          <div>
            <dt>Size</dt>
            <dd>{formatBytesShort(rep.size_bytes)}</dd>
          </div>
        </dl>
      </header>

      <section className="card wave-card" aria-label="Waveform, spectrogram and playback">
        {!stream && (
          <p className="issue issue-error" role="alert">
            <span className="issue-label">Error</span>
            <span>This file has no audio stream to decode.</span>
          </p>
        )}
        {stream && !envelope && (
          <JobProgress
            label="Decoding the audio"
            step={decode.step}
            onCancel={decode.cancel}
            onRetry={byUser(decode.retry)}
            cancelledText="Decoding was cancelled, so there is no waveform, spectrogram or playback for this file."
          />
        )}
        {wave.status === "loading" && (
          <p className="muted" role="status">
            Loading the waveform…
          </p>
        )}
        {wave.status === "error" && (
          <p className="issue issue-error" role="alert">
            <span className="issue-label">Error</span>
            <span>{wave.message}</span>
            <button type="button" className="button-quiet" onClick={byUser(() => setWaveAttempt((n) => n + 1))}>
              Try again
            </button>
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
              fileId={file.file_id}
              peaks={peaks}
              duration={duration}
              view={view}
              selection={shownSelection}
              player={player}
              onSelect={setSelection}
              onSelectionPreview={setPreview}
              onViewChange={changeView}
              onResolutionChange={setResolution}
              onDecodeGone={() => {
                if (!recoverDecode()) setWave({ status: "error", message: "The decoded audio is no longer available." });
              }}
            />

            <div className="lane-heading">
              <h3>Spectrogram</h3>
              {spectrogramInfo && (
                <span className="muted small">
                  Hann window of {formatCount(spectrogramInfo.n_fft, "sample")} ({(spectrogramInfo.window_seconds * 1000).toFixed(1)} ms),
                  a frame every {(spectrogramInfo.hop_seconds * 1000).toFixed(2)} ms, {formatFrequency(spectrogramInfo.bin_spacing_hz)} between
                  bins.{" "}
                  {spectrogramInfo.channels_used.length > 1
                    ? `Each cell shows the loudest of ${spectrogramInfo.channels_used.length} channels.`
                    : spectrogramInfo.channels > 1
                      ? `Channel ${(spectrogramInfo.channels_used[0] ?? 0) + 1} of ${spectrogramInfo.channels}.`
                      : ""}
                </span>
              )}
            </div>
            {spectrogramInfo && settings ? (
              <Spectrogram
                fileId={file.file_id}
                info={spectrogramInfo}
                duration={duration}
                view={view}
                selection={shownSelection}
                player={player}
                scale={settings.scale}
                dbMin={settings.dbMin}
                dbMax={settings.dbMax}
                onSelect={setSelection}
                onSelectionPreview={setPreview}
                onViewChange={changeView}
                onGone={() => recover(`spectrogram ${spectrogramKey}`, spectrogram.retry)}
                onLoaded={() => recoveries.current.loaded(`spectrogram ${spectrogramKey}`)}
                onDecodeGone={recoverDecode}
                onRetry={() => recoveries.current.reset()}
              />
            ) : (
              <div className="spectrogram-pending">
                <JobProgress
                  label="Computing the spectrogram"
                  step={spectrogram.step}
                  onCancel={spectrogram.cancel}
                  onRetry={byUser(spectrogramLostDecode ? decode.retry : spectrogram.retry)}
                  cancelledText="The spectrogram was cancelled."
                />
                {spectrogramState.status === "error" && spectrogramState.key === spectrogramKey && spectrogram.ready && (
                  <p className="issue issue-error" role="alert">
                    <span className="issue-label">Error</span>
                    <span>{spectrogramState.message}</span>
                    <button type="button" className="button-quiet" onClick={byUser(() => setSpectrogramAttempt((n) => n + 1))}>
                      Try again
                    </button>
                  </p>
                )}
              </div>
            )}
            {settings && <SpectrogramControls sampleRate={peaks.sample_rate_hz} channels={peaks.channels} settings={settings} onChange={changeSettings} />}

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
            {needsProxy && !proxy.ready && (
              <JobProgress
                label="Preparing playback"
                step={proxy.step}
                onCancel={proxy.cancel}
                onRetry={byUser(proxyLostDecode ? decode.retry : proxy.retry)}
                cancelledText="Playback preparation was cancelled. The analysis is unaffected."
              />
            )}
            {playable && player.status === "loading" && (
              <p className="muted small" role="status">
                Loading the audio for playback…
              </p>
            )}
            {player.status === "error" && (
              <p className="issue issue-warning" role="alert">
                <span className="issue-label">Warning</span>
                <span>Your browser could not play this audio. The analysis above is unaffected.</span>
              </p>
            )}
            <p className="muted small">
              {playback.note} {describeResolution(resolution ?? peaks.samples_per_bucket, peaks.sample_rate_hz)} Samples beyond
              full scale are drawn at the edge of the lane and marked in the warning colour. Ctrl + scroll zooms, Shift +
              scroll pans; on a touch screen, two fingers pan and zoom. The view follows the playhead during playback unless
              you have scrolled away from it or zoomed in closer than a quarter of a second.
            </p>
            {spectrogramEnvelope && (
              <details className="method">
                <summary>How the spectrogram is computed and what it cannot show</summary>
                <p className="small">{spectrogramEnvelope.analysis.method}</p>
                <ul className="limitations">
                  {spectrogramEnvelope.analysis.limitations.map((text) => (
                    <li key={text}>{text}</li>
                  ))}
                </ul>
              </details>
            )}
            <p className="muted small">
              Selection playback uses the browser's audio player: it stops within a few milliseconds after the selection
              end, and each loop pass restarts after a short gap. It is for listening, not for sample-accurate or seamless
              loops.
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
            This release inspects technical properties and decode integrity, and shows the waveform and spectrogram.
            Loudness, noise, clipping and music analysis are not implemented yet, so nothing is reported for them.
          </p>
        </section>
      ) : (
        <TechnicalPanel file={file} waveform={envelope} decodeState={decodeState} />
      )}
    </article>
  );
}
