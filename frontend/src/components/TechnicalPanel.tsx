import type { ReactNode } from "react";
import type { Envelope, OpenedFile, TechnicalReport, WaveformPeaks } from "../api";
import { decimalsForDuration, formatBitrate, formatBytes, formatChannels, formatCount, formatSampleRate, formatTime, MISSING } from "../format";
import { technicalReportExport, toReportJson } from "../reportExport";
import type { DecodeState } from "../summary";
import { Issues } from "./Issues";

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <tr>
      <th scope="row">{label}</th>
      <td>{children ?? MISSING}</td>
    </tr>
  );
}

function Table({ caption, children }: { caption: string; children: ReactNode }) {
  return (
    <section className="card">
      <h3>{caption}</h3>
      <table className="facts">
        <tbody>{children}</tbody>
      </table>
    </section>
  );
}

function seconds(value: number | null): string {
  if (value == null) return MISSING;
  // Enough decimals that a file of a few samples does not read as "0:00.000 (0.000000 s)".
  const decimals = decimalsForDuration(value);
  return `${formatTime(value, decimals)} (${value.toFixed(Math.max(6, decimals))} s)`;
}

export function bitDepthText(stream: TechnicalReport["audio_streams"][number]): string {
  if (stream.stored_bit_depth != null) {
    const depth = `${stream.stored_bit_depth}-bit ${stream.stored_sample_type ?? ""}`.trim();
    const valid = stream.valid_bits_per_sample;
    return valid != null && valid !== stream.stored_bit_depth ? `${depth} (${valid} valid bits)` : depth;
  }
  return stream.compression === "lossy" ? "Not applicable (lossy codec)" : "Not declared";
}

const BITRATE_SOURCE: Record<TechnicalReport["audio_streams"][number]["bitrate_source"], string> = {
  stream: "Declared by the stream's header, not measured from the audio.",
  container: "Whole-file figure from the container (it includes container and tag overhead); the stream does not declare one.",
  measured: "Measured: the total size of this stream's packets divided by its duration.",
  unavailable: "The file does not declare a bitrate and none could be measured.",
};

const DURATION_SOURCE: Record<string, string> = {
  stream: "from the stream",
  stream_tag: "from a stream tag",
  header: "from the container header",
};

function downloadJson(name: string, data: unknown) {
  const blob = new Blob([toReportJson(data)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

interface Props {
  file: OpenedFile;
  waveform: Envelope<WaveformPeaks> | null;
  /** Progress of the full decode. Defaults to what `waveform` implies. */
  decodeState?: DecodeState;
}

const EXPORT_NOTE: Record<DecodeState, string> = {
  none: "The export holds the header inspection only: there is no audio stream to decode.",
  pending: "The export is available when the decode check has finished, so that it is complete.",
  done: "The export holds two results: the header inspection and the full decode check.",
  failed: "The decode check did not produce a result (see the error above), so the export holds the header inspection only.",
};

export function TechnicalPanel({ file, waveform, decodeState = waveform ? "done" : "pending" }: Props) {
  const env = file.technical;
  const rep = env.analysis.results;
  const c = rep.container;
  const ext = rep.extension_check;
  // Ogg (Vorbis, Opus, FLAC in Ogg) keeps its tags on the stream, so both places are shown.
  const tags: [string, string, string][] = [
    ...Object.entries(rep.tags).map(([key, value]): [string, string, string] => [key, value, "container"]),
    ...rep.audio_streams.flatMap((s) =>
      Object.entries(s.tags)
        .filter(([key, value]) => rep.tags[key] !== value)
        .map(([key, value]): [string, string, string] => [key, value, `stream ${s.index}`]),
    ),
  ];

  const exportReport = () => {
    // A list of complete result envelopes, each exactly as the service produced it.
    downloadJson(`${file.display_name}.technical.json`, technicalReportExport(env, waveform));
  };

  return (
    <div className="panel">
      <div className="panel-actions">
        <span className="muted small">{EXPORT_NOTE[decodeState]}</span>
        <button type="button" className="button" onClick={exportReport} disabled={decodeState === "pending"}>
          Export technical report (JSON)
        </button>
      </div>

      <Table caption="File">
        <Row label="Name">{rep.file_name}</Row>
        <Row label="Size">{formatBytes(rep.size_bytes)}</Row>
        <Row label="SHA-256">
          <code className="hash">{env.source.sha256 ?? MISSING}</code>
        </Row>
        <Row label="Extension">
          {ext.extension || "(none)"} —{" "}
          {ext.status === "match" && "matches the detected container"}
          {ext.status === "mismatch" && `does not match the detected container (expected ${ext.expected_extensions.join(", ")})`}
          {ext.status === "unknown" && "not checked (no rule for this container)"}
        </Row>
      </Table>

      <Table caption="Container">
        <Row label="Format">
          {c.format_long_name ?? MISSING} <code>{c.format_name}</code>
        </Row>
        <Row label="Detection score">{c.probe_score != null ? `${c.probe_score} / 100 (FFprobe)` : MISSING}</Row>
        <Row label="Duration (container)">
          {seconds(c.duration_seconds)}
          {c.duration_is_estimate && (
            <span className="note">Estimated by FFprobe from the bitrate, not read from the file. The decoded duration below is measured.</span>
          )}
        </Row>
        <Row label="Duration (decoded)">
          {waveform
            ? `${seconds(waveform.analysis.results.decoded_duration_seconds)} — ${formatCount(waveform.analysis.results.decoded_frames, "frame")}`
            : decodeState === "pending"
              ? "Decoding…"
              : MISSING}
        </Row>
        <Row label="Start time">{c.start_time_seconds != null ? `${c.start_time_seconds.toFixed(6)} s` : MISSING}</Row>
        <Row label="Overall bitrate">{formatBitrate(c.overall_bitrate_bps)}</Row>
        <Row label="Streams">{c.stream_count}</Row>
        {rep.data_size_check && (
          <Row label="Audio data size">
            {rep.data_size_check.declared_bytes != null
              ? `${formatBytes(rep.data_size_check.present_bytes)} present of ${formatBytes(rep.data_size_check.declared_bytes)} declared`
              : `${formatBytes(rep.data_size_check.present_bytes)} present; the header does not declare a size`}
            {rep.data_size_check.missing_bytes > 0 && (
              <span className="note">
                {formatBytes(rep.data_size_check.missing_bytes)} missing
                {rep.data_size_check.missing_seconds != null ? ` (${rep.data_size_check.missing_seconds.toFixed(3)} s of audio)` : ""}: the file
                is shorter than its own header says.
              </span>
            )}
          </Row>
        )}
      </Table>

      {rep.audio_streams.map((s) => (
        <Table key={s.index} caption={`Audio stream ${s.index}`}>
          <Row label="Codec">
            {s.codec_long_name ?? MISSING} <code>{s.codec_name}</code>
            {s.codec_profile ? ` — profile ${s.codec_profile}` : ""}
          </Row>
          <Row label="Compression">{s.compression === "unknown" ? "Unknown for this codec" : s.compression}</Row>
          <Row label="Sample rate">{formatSampleRate(s.sample_rate_hz)}</Row>
          <Row label="Channels">{formatChannels(s.channels, s.channel_layout)}</Row>
          <Row label="Stored bit depth">
            {bitDepthText(s)}
            {s.bit_depth_note && <span className="note">{s.bit_depth_note}</span>}
          </Row>
          <Row label="Decoder output format">
            <code>{s.decoder_sample_format ?? MISSING}</code>
            <span className="note">What FFmpeg's decoder produces; not the precision of the original recording.</span>
          </Row>
          <Row label={s.bitrate_source === "measured" ? "Bitrate (measured)" : "Bitrate (declared)"}>
            {formatBitrate(s.bitrate_bps)}
            <span className="note">{BITRATE_SOURCE[s.bitrate_source]}</span>
            {s.nominal_bitrate_bps != null && s.nominal_bitrate_bps !== s.bitrate_bps && (
              <span className="note">The header declares {formatBitrate(s.nominal_bitrate_bps)} as a nominal figure.</span>
            )}
            {s.bitrate_note && <span className="note">{s.bitrate_note}</span>}
            <span className="note">Constant/variable mode is not reported by FFprobe and is not inferred.</span>
          </Row>
          {s.decoder_override && (
            <Row label="Decoder correction">
              <code>{s.decoder_override}</code>
              <span className="note">FFmpeg misreads this header, so the service decodes with this decoder instead (see the findings).</span>
            </Row>
          )}
          <Row label="Stream duration">
            {seconds(s.duration_seconds)}
            {s.duration_seconds != null && s.duration_source && (
              <span className="note">
                Read {DURATION_SOURCE[s.duration_source] ?? s.duration_source}
                {s.duration_is_estimate ? "; estimated by FFprobe from the bitrate" : ""}.
              </span>
            )}
          </Row>
        </Table>
      ))}

      <section className="card">
        <h3>Integrity and warnings</h3>
        <Issues
          issues={[
            ...env.analysis.errors,
            ...env.analysis.warnings,
            ...(waveform ? [...waveform.analysis.errors, ...waveform.analysis.warnings] : []),
          ]}
          emptyText={
            waveform
              ? "No problems found by header inspection or by decoding the full stream."
              : decodeState === "pending"
                ? "No problems found by header inspection. Full decode check in progress…"
                : "No problems found by header inspection. The full decode check did not produce a result."
          }
        />
      </section>

      <section className="card">
        <h3>Metadata tags</h3>
        {tags.length === 0 ? (
          <p className="muted">No tags on the container or on the audio streams.</p>
        ) : (
          <table className="facts">
            <tbody>
              {tags.map(([key, value, where]) => (
                <Row key={`${where}:${key}`} label={key}>
                  {value}
                  {where !== "container" && <span className="note">Stored on {where}.</span>}
                </Row>
              ))}
            </tbody>
          </table>
        )}
        <p className="muted small">
          Embedded artwork:{" "}
          {rep.artwork.length === 0
            ? "none found"
            : rep.artwork.map((a) => `${a.codec_name ?? "image"} ${a.width ?? "?"}×${a.height ?? "?"}`).join(", ")}
        </p>
      </section>

      <section className="card">
        <h3>How this was measured</h3>
        <table className="facts">
          <tbody>
            <Row label="Engine">
              {env.analysis.engine} {env.analysis.engine_version}
            </Row>
            <Row label="Method">{env.analysis.method}</Row>
            {waveform && (
              <Row label="Decode check">
                {waveform.analysis.engine_version}. {waveform.analysis.preprocessing.join(" ")}
              </Row>
            )}
            <Row label="Schema">
              {env.generator.name} {env.generator.version}, result schema {env.schema_version}
            </Row>
          </tbody>
        </table>
        <h4>Known limitations</h4>
        <ul className="limitations">
          {[...env.analysis.limitations, ...(waveform?.analysis.limitations ?? [])].map((text) => (
            <li key={text}>{text}</li>
          ))}
        </ul>
      </section>
    </div>
  );
}
