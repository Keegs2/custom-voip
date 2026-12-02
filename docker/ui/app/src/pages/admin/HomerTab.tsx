import { useState } from 'react';
import { Button } from '../../components/ui/Button';

export function HomerTab() {
  const [iframeError, setIframeError] = useState(false);

  // Homer is reverse-proxied through our nginx at /homer/ so it's same-origin.
  // This avoids X-Frame-Options and CSP iframe blocking.
  const homerUrl = '/homer/';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* Header bar */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
          padding: '20px 24px',
          background: 'linear-gradient(135deg, var(--t-surface) 0%, var(--t-surface) 100%)',
          border: '1px solid var(--t-line)',
          borderRadius: 16,
          boxShadow: '0 4px 20px color-mix(in srgb, var(--u-shadow) 30%, transparent)',
        }}
      >
        <div>
          <h2
            style={{
              fontSize: '1rem',
              fontWeight: 700,
              color: 'var(--t-text)',
              margin: 0,
              letterSpacing: '-0.01em',
            }}
          >
            Homer SIP Capture
          </h2>
          <p
            style={{
              fontSize: '0.78rem',
              color: 'var(--t-text-dim)',
              marginTop: 4,
            }}
          >
            Embedded Homer viewer — SIP packet capture and analysis
          </p>
        </div>
        <a
          href={homerUrl}
          target="_blank"
          rel="noopener noreferrer"
        >
          <Button variant="ghost" size="sm">
            Open in New Tab
          </Button>
        </a>
      </div>

      {/* Iframe or fallback */}
      {iframeError ? (
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 16,
            padding: '80px 16px',
            background: 'linear-gradient(135deg, var(--t-tint) 0%, var(--t-tint) 100%)',
            border: '1px solid var(--t-line)',
            borderRadius: 16,
            textAlign: 'center',
          }}
        >
          <p style={{ fontWeight: 600, color: 'var(--t-text)', fontSize: '0.95rem' }}>
            Homer is not reachable
          </p>
          <p style={{ fontSize: '0.82rem', color: 'var(--t-text-dim)', maxWidth: 400, lineHeight: 1.6 }}>
            The Homer SIP capture interface at{' '}
            <span
              style={{
                fontFamily: 'monospace',
                color: 'var(--t-accent-text)',
                background: 'color-mix(in srgb, var(--t-accent) 10%, transparent)',
                padding: '2px 6px',
                borderRadius: 4,
              }}
            >
              {homerUrl}
            </span>{' '}
            could not be loaded. Verify Homer is running and accessible from your browser.
          </p>
          <a
            href={homerUrl}
            target="_blank"
            rel="noopener noreferrer"
            style={{
              color: 'var(--t-accent-text)',
              fontSize: '0.88rem',
              textDecoration: 'none',
            }}
            onMouseEnter={(e) => {
              (e.currentTarget as HTMLAnchorElement).style.textDecoration = 'underline';
            }}
            onMouseLeave={(e) => {
              (e.currentTarget as HTMLAnchorElement).style.textDecoration = 'none';
            }}
          >
            Try opening directly
          </a>
        </div>
      ) : (
        <div
          style={{
            border: '1px solid var(--t-line)',
            borderRadius: 16,
            overflow: 'hidden',
            boxShadow: '0 4px 20px color-mix(in srgb, var(--u-shadow) 30%, transparent)',
          }}
        >
          <iframe
            src={homerUrl}
            title="Homer SIP Capture"
            onError={() => setIframeError(true)}
            style={{
              width: '100%',
              height: 'calc(100vh - 220px)',
              border: 'none',
              background: 'var(--t-surface)',
              display: 'block',
            }}
          />
        </div>
      )}
    </div>
  );
}
