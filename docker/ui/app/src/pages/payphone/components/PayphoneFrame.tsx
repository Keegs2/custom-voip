/**
 * The Payphone page frame: the daylight console canvas, the page header and
 * the notice that never leaves the screen — this is a test network and no
 * real money moves.
 */
import type { ReactNode } from 'react';
import { FlaskConical } from 'lucide-react';
import '../../../styles/payphone.css';

export function PayphoneFrame({ children }: { children: ReactNode }) {
  return (
    <div className="dl-scope pp-scope">
      <p className="pp-testnet">
        <FlaskConical size={14} aria-hidden="true" />
        <strong>Base Sepolia test network</strong>
        <span aria-hidden="true">·</span>
        <span>no real money moves</span>
      </p>
      <div className="dl-shell pp-shell">
        <header className="dl-header">
          <div className="dl-header-id">
            <nav className="dl-crumb" aria-label="Breadcrumb">
              <span>Products</span>
              <span className="dl-crumb-sep" aria-hidden="true">/</span>
              <span>Payphone</span>
            </nav>
            <h1 className="dl-title">Payphone</h1>
            <p className="dl-sub">
              A software agent with its own wallet pays for phone calls by itself, with no account and no invoice.
              Try the three ways it can be charged, and watch each payment happen.
            </p>
          </div>
        </header>
        {children}
      </div>
    </div>
  );
}
