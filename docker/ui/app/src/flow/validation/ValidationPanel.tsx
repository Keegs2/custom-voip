/**
 * Live validation panel. Recomputes the current product's `validate()` on every
 * graph change and lists the findings; clicking a finding selects the offending
 * node so the canvas + config panel focus it. Publish is blocked while any error
 * remains (enforced in the toolbar via the same product-aware `validateFlow`).
 *
 * React #310: store hooks unconditionally at the top.
 */
import { useFlowStore } from '../store/flowStore';
import { validateFlow } from '../compile/registry';

export function ValidationPanel() {
  // Subscribe to graph slices so this recomputes on any structural change.
  const nodes = useFlowStore((s) => s.nodes);
  const edges = useFlowStore((s) => s.edges);
  const product = useFlowStore((s) => s.doc.product);
  const getDoc = useFlowStore((s) => s.getDoc);
  const setSelected = useFlowStore((s) => s.setSelected);

  // `nodes`/`edges`/`product` are referenced so the recompute tracks them.
  void nodes;
  void edges;
  void product;
  const { issues } = validateFlow(getDoc());

  const errors = issues.filter((i) => i.severity === 'error');
  const warnings = issues.filter((i) => i.severity === 'warning');

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '10px 14px',
          borderBottom: '1px solid var(--t-line)',
        }}
      >
        <span style={{ fontSize: '0.72rem', fontWeight: 800, letterSpacing: '0.05em', textTransform: 'uppercase', color: 'var(--t-text-faint)' }}>
          Validation
        </span>
        <span style={{ display: 'flex', gap: 8, fontSize: '0.7rem', fontWeight: 700 }}>
          <span style={{ color: errors.length ? 'var(--t-danger-fg)' : 'var(--t-ok-solid)' }}>{errors.length} err</span>
          <span style={{ color: warnings.length ? 'var(--t-warn-fg)' : 'var(--t-text-faint)' }}>{warnings.length} warn</span>
        </span>
      </div>

      <div style={{ flex: 1, overflowY: 'auto', padding: 10 }}>
        {issues.length === 0 ? (
          <div style={{ fontSize: '0.76rem', color: 'var(--t-ok-fg)', padding: 6 }}>
            ✓ No issues — ready to publish.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {issues.map((issue, i) => {
              const color = issue.severity === 'error' ? 'var(--t-danger-solid)' : 'var(--t-warn-solid)';
              return (
                <button
                  key={i}
                  type="button"
                  onClick={() => issue.nodeId && setSelected(issue.nodeId)}
                  style={{
                    display: 'flex',
                    gap: 8,
                    textAlign: 'left',
                    padding: '7px 9px',
                    borderRadius: 8,
                    fontSize: '0.72rem',
                    color: 'var(--t-text)',
                    background: 'var(--t-surface)',
                    border: `1px solid color-mix(in srgb, ${color} 27%, transparent)`,
                    cursor: issue.nodeId ? 'pointer' : 'default',
                  }}
                >
                  <span style={{ color, fontWeight: 800, flexShrink: 0 }}>
                    {issue.severity === 'error' ? '✕' : '!'}
                  </span>
                  <span>{issue.message}</span>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
