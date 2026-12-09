/**
 * The errors catalogue (`/docs/programmable-voice/errors`). Each code is an
 * element whose id is the code, because the API's `doc_url` links to
 * `#<code>`; the code named in the address is highlighted.
 */

import { useLocation } from 'react-router-dom';
import { P, IC } from '../components/text';
import { CodeBlock } from '../components/code';
import { DOCS } from '../styles';
import { Section, DataTable, DocLink } from './blocks';
import { ERROR_GROUPS, FAILURE_REASONS, ENGINE_REFUSALS } from './errorsCatalogue';
import { ERROR_BODY } from './samples';
import { anchorOf } from './nav';
import { cellCode, errorRow, statusPill } from './styles';

export function ErrorsPage() {
  const { hash } = useLocation();
  const targeted = anchorOf(hash);

  return (
    <>
      <Section id="shape" title="The shape of an error">
        <P>
          Every error of the <IC>/v2</IC> API has this body, and the response carries the same id in{' '}
          <IC>X-Request-Id</IC>. Branch on <IC>code</IC>: it is stable and is never reused for another meaning.
          The message is for people and may change.
        </P>
        <CodeBlock label="error" code={ERROR_BODY} />
        <P>
          A <IC>429</IC> carries <IC>Retry-After</IC>. A refused request (any 4xx, 429 or 503) did nothing and may
          be sent again once the cause is fixed. See{' '}
          <DocLink to="api" anchor="idempotency">
            idempotency
          </DocLink>{' '}
          for what a <IC>500</IC> means for a retried POST.
        </P>
      </Section>

      {ERROR_GROUPS.map((group) => (
        <Section key={group.id} id={group.id} title={group.title}>
          {group.entries.map((entry) => (
            <div key={entry.code} id={entry.code} style={errorRow(entry.code === targeted)}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 6 }}>
                <span style={statusPill}>{entry.status}</span>
                <h3 style={{ ...cellCode, fontSize: '0.86rem', margin: 0 }}>{entry.code}</h3>
              </div>
              <p style={{ margin: '0 0 4px', fontSize: '0.86rem', lineHeight: 1.65, color: DOCS.textMuted }}>
                {entry.meaning}
              </p>
              <p style={{ margin: 0, fontSize: '0.86rem', lineHeight: 1.65, color: DOCS.text }}>
                <strong>What to do:</strong> {entry.action}
              </p>
            </div>
          ))}
        </Section>
      ))}

      <Section id="failure-reasons" title="Why a call failed: failure_reason">
        <P>
          These are not HTTP errors. A call that was accepted (<IC>201</IC>) and then could not be completed ends
          with status <IC>failed</IC> and one of these in <IC>failure_reason</IC>. When the call engine refused the
          call, <IC>failure_reason</IC> is the refusal code from the next table instead.
        </P>
        <DataTable caption="Failure reasons" columns={['failure_reason', 'Meaning']} rows={FAILURE_REASONS} />
      </Section>

      <Section id="engine-refusals" title="Refusals inside a call">
        <P>
          When the call engine refuses something while a call runs, it records a <IC>refused</IC> event in the
          call&rsquo;s timeline with one of these codes. A refused instruction is skipped unless the table says
          the call ends.
        </P>
        <DataTable caption="Engine refusal codes" columns={['Code', 'Meaning']} rows={ENGINE_REFUSALS} />
      </Section>
    </>
  );
}
