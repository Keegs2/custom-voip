/**
 * Building blocks of the Programmable Voice documentation pages: a titled
 * section with an anchor, a plain data table, tabbed code samples, lists,
 * links between the pages and the two kinds of notice.
 */

import { useId, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { GlassPanel } from '../../../components/glass/GlassCard';
import { CodeBlock } from '../components/code';
import { DOCS, table, theadRow, th, td, zebra } from '../styles';
import { GUIDE_ACCENTS } from '../guides/registry';
import { pvDocsPath, type PvDocsPageId } from './nav';
import {
  sectionTitle,
  subTitle,
  list,
  tableScroll,
  cellCode,
  tabList,
  tabButton,
  notice,
  link,
} from './styles';

const ACCENT = GUIDE_ACCENTS.programmableVoice;

/** A titled panel. `id` is the anchor other pages link to. */
export function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id}>
      <GlassPanel accent={ACCENT} radius={18} padding="24px 28px">
        <h2 id={id} style={sectionTitle}>
          {title}
        </h2>
        {children}
      </GlassPanel>
    </section>
  );
}

export function Sub({ id, children }: { id?: string; children: ReactNode }) {
  return (
    <h3 id={id} style={subTitle}>
      {children}
    </h3>
  );
}

export function List({ items }: { items: ReactNode[] }) {
  return (
    <ul style={list}>
      {items.map((item, i) => (
        <li key={i}>{item}</li>
      ))}
    </ul>
  );
}

export function Steps({ items }: { items: ReactNode[] }) {
  return (
    <ol style={list}>
      {items.map((item, i) => (
        <li key={i}>{item}</li>
      ))}
    </ol>
  );
}

/** A link to another page of this documentation. */
export function DocLink({ to, anchor, children }: { to: PvDocsPageId; anchor?: string; children: ReactNode }) {
  return (
    <Link to={pvDocsPath(to, anchor)} style={link}>
      {children}
    </Link>
  );
}

/**
 * A table of plain cells. The first column is shown as code when `codeFirst`
 * is set (field names, headers, codes).
 */
export function DataTable({
  caption,
  columns,
  rows,
  codeFirst = true,
}: {
  caption: string;
  columns: string[];
  rows: ReactNode[][];
  codeFirst?: boolean;
}) {
  return (
    <div style={tableScroll}>
      <table style={{ ...table, minWidth: 520 }}>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr style={theadRow}>
            {columns.map((column) => (
              <th key={column} scope="col" style={th}>
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} style={zebra(i)}>
              {row.map((cell, j) => (
                <td key={j} style={td}>
                  {j === 0 && codeFirst ? <span style={cellCode}>{cell}</span> : cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export interface CodeTab {
  label: string;
  code: string;
}

/** The same sample in several languages, one shown at a time. */
export function CodeTabs({ name, tabs }: { name: string; tabs: CodeTab[] }) {
  const [selected, setSelected] = useState(0);
  const baseId = useId();
  const current = tabs[selected] ?? tabs[0];
  return (
    <div>
      <div role="tablist" aria-label={name} style={tabList}>
        {tabs.map((tab, i) => (
          <button
            key={tab.label}
            type="button"
            role="tab"
            id={`${baseId}-tab-${i}`}
            aria-selected={i === selected}
            aria-controls={`${baseId}-panel`}
            onClick={() => setSelected(i)}
            style={tabButton(i === selected, ACCENT)}
          >
            {tab.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`${baseId}-panel`} aria-labelledby={`${baseId}-tab-${selected}`}>
        <CodeBlock code={current.code} label={`${name} · ${current.label}`} />
      </div>
    </div>
  );
}

/** Something the reader must not miss. */
export function Warning({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div role="note" style={notice('var(--t-danger-solid)')}>
      <strong style={{ color: 'var(--t-danger-fg)' }}>{title}</strong> {children}
    </div>
  );
}

/** A sharp edge: behaviour a developer will run into. */
export function Edge({ children }: { children: ReactNode }) {
  return (
    <div role="note" style={notice('var(--t-warn-solid)')}>
      <strong style={{ color: 'var(--t-warn-fg)' }}>Watch out.</strong>{' '}
      <span style={{ color: DOCS.textMuted }}>{children}</span>
    </div>
  );
}
