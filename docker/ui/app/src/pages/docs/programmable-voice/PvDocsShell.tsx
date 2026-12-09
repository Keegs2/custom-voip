/**
 * The frame every Programmable Voice documentation page renders in: the link
 * back to the guides hub, the header, the page tabs and the page itself.
 *
 * It also scrolls to the anchor in the address (`#rate_limited`): the router
 * does not, and the API's error `doc_url` values rely on it.
 */

import { useEffect, type ReactNode } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ArrowLeft, Webhook } from 'lucide-react';
import { DocsPageHeader } from '../components/DocsPageHeader';
import { GUIDE_ACCENTS } from '../guides/registry';
import { readingColumn, guideSectionList, backLink } from '../styles';
import { PV_DOCS_PAGES, anchorOf, pvDocsPath, type PvDocsPage } from './nav';
import { subNav, subNavLink } from './styles';

const ACCENT = GUIDE_ACCENTS.programmableVoice;

export function PvDocsShell({ page, children }: { page: PvDocsPage; children: ReactNode }) {
  const { hash } = useLocation();

  useEffect(() => {
    const anchor = anchorOf(hash);
    if (anchor) document.getElementById(anchor)?.scrollIntoView({ block: 'start' });
  }, [hash, page.id]);

  return (
    <div style={readingColumn}>
      <Link to="/docs" style={backLink(false, ACCENT)}>
        <ArrowLeft size={14} strokeWidth={2.2} aria-hidden />
        All product guides
      </Link>

      <DocsPageHeader
        eyebrow="Programmable Voice · For developers"
        title={page.id === 'guide' ? 'Programmable Voice' : `Programmable Voice: ${page.label}`}
        subtitle={page.subtitle}
        accent={ACCENT}
        icon={<Webhook size={30} strokeWidth={1.7} />}
      />

      <nav aria-label="Programmable Voice documentation" style={subNav}>
        {PV_DOCS_PAGES.map((p) => (
          <Link
            key={p.id}
            to={pvDocsPath(p.id)}
            aria-current={p.id === page.id ? 'page' : undefined}
            style={subNavLink(p.id === page.id, ACCENT)}
          >
            {p.label}
          </Link>
        ))}
      </nav>

      <div style={guideSectionList}>{children}</div>
    </div>
  );
}
