import type { Issue } from "../api";

const LABEL: Record<Issue["severity"], string> = { error: "Error", warning: "Warning", info: "Note" };
const ORDER: Record<Issue["severity"], number> = { error: 0, warning: 1, info: 2 };

/** Warnings and errors, always labelled in words (never by colour alone). */
export function Issues({ issues, emptyText }: { issues: Issue[]; emptyText?: string }) {
  if (issues.length === 0) {
    return emptyText ? <p className="muted">{emptyText}</p> : null;
  }
  const sorted = [...issues].sort((a, b) => ORDER[a.severity] - ORDER[b.severity]);
  return (
    <ul className="issues">
      {sorted.map((issue, i) => (
        <li key={`${issue.code}-${i}`} className={`issue issue-${issue.severity}`}>
          <span className="issue-label">{LABEL[issue.severity]}</span>
          <span>
            {issue.message} <code className="issue-code">{issue.code}</code>
          </span>
        </li>
      ))}
    </ul>
  );
}
