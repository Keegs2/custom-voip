/**
 * The Build-a-Bot page frame: the daylight console canvas + a quiet
 * typographic header (crumb, title, one line, then the right-hand side).
 */
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import '../../../styles/bab.css';

interface BabPageProps {
  /** Crumb trail after "Build-a-Bot" (e.g. the bot's name). */
  trail?: ReactNode;
  title: ReactNode;
  titleAside?: ReactNode;
  subtitle?: ReactNode;
  side?: ReactNode;
  children: ReactNode;
}

export function BabPage({ trail, title, titleAside, subtitle, side, children }: BabPageProps) {
  return (
    <div className="dl-scope bab-scope">
      <div className="dl-shell">
        <header className="dl-header">
          <div className="dl-header-id">
            <nav className="dl-crumb" aria-label="Breadcrumb">
              {trail ? (
                <>
                  <Link to="/bots" className="bab-crumb-link" style={{ color: 'inherit', textDecoration: 'none' }}>
                    Build-a-Bot
                  </Link>
                  <span className="dl-crumb-sep" aria-hidden="true">/</span>
                  <span>{trail}</span>
                </>
              ) : (
                <>
                  <span>Products</span>
                  <span className="dl-crumb-sep" aria-hidden="true">/</span>
                  <span>Build-a-Bot</span>
                </>
              )}
            </nav>
            <div className="bab-row" style={{ gap: 12 }}>
              <h1 className="dl-title">{title}</h1>
              {titleAside}
            </div>
            {subtitle && <p className="dl-sub">{subtitle}</p>}
          </div>
          {side && <div className="bab-header-side">{side}</div>}
        </header>
        {children}
      </div>
    </div>
  );
}
