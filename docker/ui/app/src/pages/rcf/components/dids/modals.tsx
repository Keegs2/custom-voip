/**
 * Confirmation modals for DID self-serve: RequestModal (claim a number — pending
 * admin approval) and ReleaseModal (hold-to-release back to the pool). Both are
 * presentational; the parent owns the request/release mutations.
 *
 * React #310: ReleaseModal calls all its hooks at the very top, before the
 * `if (!did) return null` guard.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import type { DidInventoryItem } from '../../../../types/didInventory';
import { fmt } from '../../../../utils/format';
import { modalOverlay } from '../../styles';

// ── RequestModal ─────────────────────────────────────────────────────────────

interface RequestModalProps {
  did: DidInventoryItem | null;
  onConfirm: (did: DidInventoryItem) => void;
  onCancel: () => void;
  isPending: boolean;
}

export function RequestModal({ did, onConfirm, onCancel, isPending }: RequestModalProps) {
  if (!did) return null;
  return (
    <div style={modalOverlay(false)} onClick={(e) => { if (e.target === e.currentTarget && !isPending) onCancel(); }}>
      <div style={{ background: 'linear-gradient(145deg, var(--t-surface) 0%, var(--t-surface) 100%)', border: '1px solid color-mix(in srgb, var(--t-accent) 22%, transparent)', borderRadius: 18, padding: '32px 32px 28px', maxWidth: 420, width: '100%', position: 'relative', boxShadow: '0 24px 64px -8px color-mix(in srgb, var(--u-shadow) 75%, transparent), 0 0 0 1px color-mix(in srgb, var(--t-accent) 8%, transparent)', animation: 'glass-rise 0.2s ease' }}>
        <div style={{ position: 'absolute', top: 0, left: 48, right: 48, height: 2, background: 'linear-gradient(90deg, transparent, color-mix(in srgb, var(--t-accent) 65%, transparent), transparent)', borderRadius: '0 0 2px 2px' }} />

        <div style={{ width: 52, height: 52, borderRadius: 13, background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-accent) 18%, transparent) 0%, color-mix(in srgb, var(--t-accent) 8%, transparent) 100%)', border: '1px solid color-mix(in srgb, var(--t-accent) 28%, transparent)', display: 'flex', alignItems: 'center', justifyContent: 'center', marginBottom: 20, boxShadow: '0 0 20px color-mix(in srgb, var(--t-accent) 18%, transparent)' }}>
          <svg viewBox="0 0 24 24" fill="none" stroke="var(--t-accent-line)" strokeWidth={1.6} style={{ width: 26, height: 26 }}>
            <path d="M3 5a2 2 0 0 1 2-2h3.28a1 1 0 0 1 .948.684l1.498 4.493a1 1 0 0 1-.502 1.21l-2.257 1.13a11.042 11.042 0 0 0 5.516 5.516l1.13-2.257a1 1 0 0 1 1.21-.502l4.493 1.498a1 1 0 0 1 .684.949V19a2 2 0 0 1-2 2h-1C9.716 21 3 14.284 3 6V5z" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </div>

        <div style={{ fontSize: '1.05rem', fontWeight: 700, color: 'var(--t-text)', marginBottom: 8, letterSpacing: '-0.02em' }}>Request this number?</div>
        <div style={{ fontSize: '0.84rem', color: 'var(--t-text-dim)', marginBottom: 20, lineHeight: 1.6 }}>
          You are requesting <span style={{ fontFamily: 'monospace', color: 'var(--t-accent-text)', fontWeight: 600 }}>{fmt(did.did)}</span>
          {did.city || did.state ? <> {' '}({[did.city, did.state].filter(Boolean).join(', ')})</> : null}
          {' '}for your account. An admin will review and approve the assignment.
        </div>

        <div style={{ padding: '12px 16px', borderRadius: 10, background: 'color-mix(in srgb, var(--t-warn-solid) 7%, transparent)', border: '1px solid color-mix(in srgb, var(--t-warn-solid) 18%, transparent)', marginBottom: 24, fontSize: '0.78rem', lineHeight: 1.5 }}>
          <span style={{ color: 'var(--t-warn-fg)', fontWeight: 600 }}>Note: </span>
          <span style={{ color: 'var(--t-text-dim)' }}>The number shows as “Pending approval” and cannot be used until an administrator approves the request.</span>
        </div>

        <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
          <button type="button" onClick={onCancel} disabled={isPending} style={{ padding: '9px 20px', borderRadius: 9, border: '1px solid var(--t-line)', background: 'var(--t-hover)', color: 'var(--t-text-dim)', fontSize: '0.83rem', fontWeight: 500, cursor: isPending ? 'not-allowed' : 'pointer', fontFamily: 'inherit', transition: 'background 0.15s, color 0.15s', opacity: isPending ? 0.5 : 1 }}>Cancel</button>
          <button type="button" onClick={() => onConfirm(did)} disabled={isPending} style={{ padding: '9px 22px', borderRadius: 9, border: 'none', background: isPending ? 'color-mix(in srgb, var(--t-accent) 35%, transparent)' : 'linear-gradient(135deg, var(--t-accent) 0%, var(--t-accent-hover) 100%)', color: 'var(--t-text-strong)', fontSize: '0.83rem', fontWeight: 700, cursor: isPending ? 'not-allowed' : 'pointer', fontFamily: 'inherit', display: 'inline-flex', alignItems: 'center', gap: 7, boxShadow: isPending ? 'none' : '0 4px 16px color-mix(in srgb, var(--t-accent) 35%, transparent)', transition: 'background 0.15s, box-shadow 0.15s', letterSpacing: '-0.01em' }}>
            {isPending && (
              <svg viewBox="0 0 16 16" style={{ width: 13, height: 13, animation: 'glass-spin 0.7s linear infinite' }}>
                <circle cx="8" cy="8" r="6" fill="none" stroke="var(--t-line-strong)" strokeWidth={2} />
                <path d="M8 2a6 6 0 0 1 6 6" stroke="var(--t-line-strong)" strokeWidth={2} fill="none" strokeLinecap="round" />
              </svg>
            )}
            {isPending ? 'Requesting…' : 'Confirm Request'}
          </button>
        </div>
      </div>
    </div>
  );
}

// ── ReleaseModal (hold-to-release) ───────────────────────────────────────────

interface ReleaseModalProps {
  /**
   * True for an admin: the number is unassigned at once. False for a
   * customer: this files a release REQUEST and the number keeps working.
   */
  immediate: boolean;
  did: DidInventoryItem | null;
  onConfirm: (did: DidInventoryItem) => void;
  onCancel: () => void;
  isPending: boolean;
}

export function ReleaseModal({ immediate, did, onConfirm, onCancel, isPending }: ReleaseModalProps) {
  // ALL hooks unconditionally at top — early return is below (React #310)
  const [holdProgress, setHoldProgress] = useState(0);
  const [holdPhase, setHoldPhase] = useState<'idle' | 'holding' | 'done'>('idle');
  const rafRef = useRef<number | null>(null);
  const holdStartRef = useRef<number>(0);
  const didFireRef = useRef(false);

  const cancelHold = useCallback(() => {
    if (rafRef.current !== null) { cancelAnimationFrame(rafRef.current); rafRef.current = null; }
    setHoldPhase('idle');
    setHoldProgress(0);
    didFireRef.current = false;
  }, []);

  useEffect(() => () => { if (rafRef.current !== null) cancelAnimationFrame(rafRef.current); }, []);

  const startHold = useCallback(() => {
    if (isPending || didFireRef.current) return;
    holdStartRef.current = performance.now();
    setHoldPhase('holding');
    const HOLD_MS = 5000;
    const tick = (now: number) => {
      const elapsed = now - holdStartRef.current;
      const pct = Math.min((elapsed / HOLD_MS) * 100, 100);
      setHoldProgress(pct);
      if (pct >= 100 && !didFireRef.current) {
        didFireRef.current = true;
        setHoldPhase('done');
        rafRef.current = null;
        setTimeout(() => { if (did) onConfirm(did); }, 120);
        return;
      }
      rafRef.current = requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
  }, [isPending, did, onConfirm]);

  const holdLabel = (() => {
    if (holdPhase === 'done' || isPending) return 'Releasing…';
    if (holdPhase === 'idle') return 'Hold to Release';
    if (holdProgress < 20) return 'Hold to Release…';
    if (holdProgress < 60) return 'Read the warning above…';
    return 'Releasing…';
  })();

  if (!did) return null;
  return (
    <div style={modalOverlay(true)} onClick={(e) => { if (e.target === e.currentTarget && !isPending) onCancel(); }}>
      <div style={{ background: 'linear-gradient(145deg, var(--t-surface) 0%, var(--t-surface) 100%)', border: '1px solid color-mix(in srgb, var(--t-danger-solid) 22%, transparent)', borderRadius: 18, padding: '32px 32px 28px', maxWidth: 440, width: '100%', position: 'relative', boxShadow: '0 24px 64px -8px color-mix(in srgb, var(--u-shadow) 80%, transparent), 0 0 0 1px color-mix(in srgb, var(--t-danger-solid) 6%, transparent)', animation: 'glass-rise 0.2s ease' }}>
        <div style={{ position: 'absolute', top: 0, left: 48, right: 48, height: 2, background: 'linear-gradient(90deg, transparent, color-mix(in srgb, var(--t-warn-solid) 65%, transparent), transparent)', borderRadius: '0 0 2px 2px' }} />

        <div style={{ width: 52, height: 52, borderRadius: 13, background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-warn-solid) 16%, transparent) 0%, color-mix(in srgb, var(--t-warn-solid) 7%, transparent) 100%)', border: '1px solid color-mix(in srgb, var(--t-warn-solid) 28%, transparent)', display: 'flex', alignItems: 'center', justifyContent: 'center', marginBottom: 20, boxShadow: '0 0 20px color-mix(in srgb, var(--t-warn-solid) 14%, transparent)' }}>
          <svg viewBox="0 0 24 24" fill="none" stroke="var(--t-warn-solid)" strokeWidth={1.7} style={{ width: 26, height: 26 }}>
            <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" strokeLinecap="round" strokeLinejoin="round" />
            <line x1="12" y1="9" x2="12" y2="13" strokeLinecap="round" />
            <line x1="12" y1="17" x2="12.01" y2="17" strokeLinecap="round" />
          </svg>
        </div>

        <div style={{ fontSize: '1.08rem', fontWeight: 700, color: 'var(--t-text)', marginBottom: 6, letterSpacing: '-0.02em' }}>Release Number</div>
        <div style={{ fontFamily: 'monospace', fontSize: '1.25rem', fontWeight: 800, color: 'var(--t-accent-text)', letterSpacing: '0.04em', marginBottom: 16 }}>{fmt(did.did)}</div>

        <div style={{ padding: '13px 16px', borderRadius: 10, background: 'color-mix(in srgb, var(--t-warn-solid) 6%, transparent)', border: '1px solid color-mix(in srgb, var(--t-warn-solid) 18%, transparent)', marginBottom: 18, fontSize: '0.81rem', lineHeight: 1.6 }}>
          <span style={{ color: 'var(--t-warn-fg)', fontWeight: 600 }}>Warning: </span>
          <span style={{ color: 'var(--t-text-dim)' }}>
            {immediate
              ? 'Releasing this number will immediately stop call forwarding. The number will return to the available pool and may be claimed by another customer.'
              : 'This sends a release request to an administrator. The number keeps forwarding calls until they release it; after that it returns to the available pool and may be claimed by another customer.'}
          </span>
        </div>

        <div style={{ fontSize: '0.83rem', color: 'var(--t-text-dim)', marginBottom: 24, lineHeight: 1.55 }}>
          Are you sure you want to release <span style={{ fontFamily: 'monospace', color: 'var(--t-text-dim)', fontWeight: 600 }}>{fmt(did.did)}</span>?
        </div>

        <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
          <button type="button" onClick={onCancel} disabled={isPending || holdPhase === 'done'} style={{ padding: '9px 20px', borderRadius: 9, border: '1px solid var(--t-line)', background: 'var(--t-hover)', color: 'var(--t-text-dim)', fontSize: '0.83rem', fontWeight: 500, cursor: (isPending || holdPhase === 'done') ? 'not-allowed' : 'pointer', fontFamily: 'inherit', transition: 'background 0.15s, color 0.15s', opacity: (isPending || holdPhase === 'done') ? 0.5 : 1 }}>Cancel</button>

          <button
            type="button"
            disabled={isPending || holdPhase === 'done'}
            onMouseDown={startHold}
            onMouseUp={cancelHold}
            onMouseLeave={cancelHold}
            onTouchStart={(e) => { e.preventDefault(); startHold(); }}
            onTouchEnd={(e) => { e.preventDefault(); cancelHold(); }}
            onKeyDown={(e) => { if ((e.key === 'Enter' || e.key === ' ') && !e.repeat) { e.preventDefault(); startHold(); } }}
            onKeyUp={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); cancelHold(); } }}
            style={{
              position: 'relative',
              overflow: 'hidden',
              padding: '9px 22px',
              borderRadius: 9,
              border: holdPhase === 'holding' ? '1px solid color-mix(in srgb, var(--t-danger-solid) 55%, transparent)' : '1px solid color-mix(in srgb, var(--t-danger-solid) 28%, transparent)',
              background: holdPhase === 'done' ? 'color-mix(in srgb, var(--t-danger-solid) 30%, transparent)' : 'color-mix(in srgb, var(--t-danger-solid) 10%, transparent)',
              color: holdPhase === 'holding' ? 'var(--t-danger-solid)' : 'var(--t-danger-solid)',
              fontSize: '0.83rem',
              fontWeight: 700,
              cursor: (isPending || holdPhase === 'done') ? 'not-allowed' : 'pointer',
              fontFamily: 'inherit',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 7,
              minWidth: 162,
              letterSpacing: '-0.01em',
              userSelect: 'none',
              WebkitUserSelect: 'none',
              animation: holdPhase === 'holding' ? 'releaseButtonPulse 0.9s ease-in-out infinite' : 'none',
              transition: 'border-color 0.2s, color 0.2s, background 0.2s',
              boxShadow: holdPhase === 'holding' ? '0 0 12px color-mix(in srgb, var(--t-danger-solid) 18%, transparent), inset 0 0 0 1px color-mix(in srgb, var(--t-danger-solid) 6%, transparent)' : '0 0 0 color-mix(in srgb, var(--t-danger-solid) 0%, transparent)',
            }}
          >
            <div aria-hidden style={{ position: 'absolute', top: 0, left: 0, bottom: 0, borderRadius: 9, background: 'linear-gradient(90deg, color-mix(in srgb, var(--t-warn-solid) 55%, transparent) 0%, color-mix(in srgb, var(--t-danger-solid) 70%, transparent) 100%)', width: `${holdProgress}%`, transition: holdPhase === 'idle' ? 'width 0.35s cubic-bezier(0.4,0,0.2,1)' : 'none', boxShadow: holdProgress > 2 && holdProgress < 100 ? '2px 0 16px 3px color-mix(in srgb, var(--t-danger-solid) 60%, transparent), 0 0 24px color-mix(in srgb, var(--t-warn-solid) 30%, transparent)' : 'none' }} />
            <span style={{ position: 'relative', zIndex: 1, display: 'inline-flex', alignItems: 'center', gap: 7 }}>
              {(isPending || holdPhase === 'done') && (
                <svg viewBox="0 0 16 16" style={{ width: 12, height: 12, animation: 'glass-spin 0.7s linear infinite', flexShrink: 0 }}>
                  <circle cx="8" cy="8" r="6" fill="none" stroke="color-mix(in srgb, var(--t-danger-solid) 35%, transparent)" strokeWidth={2} />
                  <path d="M8 2a6 6 0 0 1 6 6" stroke="var(--t-danger-solid)" strokeWidth={2} fill="none" strokeLinecap="round" />
                </svg>
              )}
              {holdLabel}
            </span>
          </button>
        </div>

        <style>{`@keyframes releaseButtonPulse { 0% { box-shadow: 0 0 0 0 color-mix(in srgb, var(--t-danger-solid) 30%, transparent), inset 0 0 0 1px color-mix(in srgb, var(--t-danger-solid) 6%, transparent); } 50% { box-shadow: 0 0 0 4px color-mix(in srgb, var(--t-danger-solid) 8%, transparent), inset 0 0 0 1px color-mix(in srgb, var(--t-danger-solid) 10%, transparent); } 100% { box-shadow: 0 0 0 0 color-mix(in srgb, var(--t-danger-solid) 0%, transparent), inset 0 0 0 1px color-mix(in srgb, var(--t-danger-solid) 6%, transparent); } }`}</style>
      </div>
    </div>
  );
}
