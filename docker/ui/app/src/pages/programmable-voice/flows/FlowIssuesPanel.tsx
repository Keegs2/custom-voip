/**
 * What needs fixing before the flow can be published, and what is worth a
 * look. Choosing a line selects its block and opens the setting it names.
 */
import { AlertTriangle, CheckCircle2, XCircle } from 'lucide-react';
import type { PvFlowIssue } from '../../../types/pvFlow';

interface FlowIssuesPanelProps {
  issues: PvFlowIssue[];
  /** The name of the block an issue is on; null for an issue about the whole flow. */
  blockNameOf: (nodeId: string) => string | null;
  onOpen: (issue: PvFlowIssue) => void;
}

export function FlowIssuesPanel({ issues, blockNameOf, onOpen }: FlowIssuesPanelProps) {
  const errors = issues.filter((issue) => issue.level === 'error').length;
  const warnings = issues.length - errors;

  return (
    <section className="pvf-issues" aria-label="Checks">
      <header className="pvf-issues-head">
        <h2 className="pvf-side-title">Checks</h2>
        <span className="pvf-issues-count" role="status">
          {issues.length === 0
            ? 'Nothing to fix'
            : [errors > 0 ? `${errors} to fix` : null, warnings > 0 ? `${warnings} to look at` : null].filter(Boolean).join(', ')}
        </span>
      </header>
      {issues.length === 0 ? (
        <p className="pvf-issues-ok">
          <CheckCircle2 size={15} aria-hidden="true" />
          No problems found so far. Publishing checks the flow once more.
        </p>
      ) : (
        <ul className="pvf-issues-list">
          {issues.map((issue, index) => {
            const block = issue.nodeId === null ? null : blockNameOf(issue.nodeId);
            return (
              <li key={`${issue.nodeId ?? 'flow'}-${issue.code}-${index}`}>
                <button
                  type="button"
                  className={`pvf-issue pvf-issue--${issue.level}`}
                  disabled={block === null}
                  onClick={() => onOpen(issue)}
                >
                  {issue.level === 'error' ? <XCircle size={14} aria-hidden="true" /> : <AlertTriangle size={14} aria-hidden="true" />}
                  <span>
                    <span className="pv-sr">{issue.level === 'error' ? 'To fix: ' : 'To look at: '}</span>
                    {block !== null && <strong>{block}: </strong>}
                    {issue.message}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
