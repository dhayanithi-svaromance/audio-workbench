import type { ReactNode } from "react";
import type { Envelope, OpenedFile, TechnicalReport, WaveformPeaks } from "../api";
import { formatBitrate, formatBytes, formatChannels, formatSampleRate, formatTime, MISSING } from "../format";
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
  return value == null ? MISSING : `${formatTime(value)} (${value.toFixed(6)} s)`;
}

export function bitDepthText(stream: TechnicalReport["audio_streams"][number]): string {
  if (stream.stored_bit_depth != null) {
    return `${stream.stored_bit_depth}-bit ${stream.stored_sample_type ?? ""}`.trim();
  }
  return stream.compression === "lossy" ? "Not applicable (lossy codec)" : "Not declared";
}

function downloadJson(name: string, data: unknown) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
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
}

export function TechnicalPanel({ file, waveform }: Props) {
  const env = file.technical;
  const rep = env.analysis.results;
  const c = rep.container;
  const ext = rep.extension_check;
  const tags = Object.entries(rep.tags);

  const exportReport = () => {
    // Peak arrays are display data; the export keeps the decode check without them.
    const decodeCheck = waveform
      ? { ...waveform.analysis, results: { ...waveform.analysis.results, peaks: undefined } }
      : null;
    downloadJson(`${file.display_name}.technical.json`, { ...env, decode_check: decodeCheck });
  };

  return (
    <div className="panel">
      <div className="panel-actions">
        <button type="button" className="button" onClick={exportReport}>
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
        <Row label="Duration (container)">{seconds(c.duration_seconds)}</Row>
        <Row label="Duration (decoded)">
          {waveform
            ? `${seconds(waveform.analysis.results.decoded_duration_seconds)} — ${waveform.analysis.results.decoded_frames.toLocaleString("en-US")} frames`
            : "Decoding…"}
        </Row>
        <Row label="Start time">{c.start_time_seconds != null ? `${c.start_time_seconds.toFixed(6)} s` : MISSING}</Row>
        <Row label="Overall bitrate">{formatBitrate(c.overall_bitrate_bps)}</Row>
        <Row label="Streams">{c.stream_count}</Row>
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
          <Row label="Bitrate">
            {formatBitrate(s.bitrate_bps)}
            {s.bitrate_source === "container" && <span className="note">Taken from the container; the stream does not declare one.</span>}
            <span className="note">Constant/variable mode is not reported by FFprobe and is not inferred.</span>
          </Row>
          <Row label="Stream duration">{seconds(s.duration_seconds)}</Row>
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
              : "No problems found by header inspection. Full decode check in progress…"
          }
        />
      </section>

      <section className="card">
        <h3>Metadata tags</h3>
        {tags.length === 0 ? (
          <p className="muted">No container-level tags.</p>
        ) : (
          <table className="facts">
            <tbody>
              {tags.map(([key, value]) => (
                <Row key={key} label={key}>
                  {value}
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
