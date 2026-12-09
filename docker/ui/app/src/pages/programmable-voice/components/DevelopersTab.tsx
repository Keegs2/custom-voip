/**
 * Developers — what your own software needs: API keys, signing secrets with
 * the verification recipe, the log of everything sent to your server with
 * replay, and the API reference.
 */
import { useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { BookOpen, FileJson } from 'lucide-react';
import { Button } from '../../../components/ui/Button';
import { Select, type SelectOption } from '../../../components/ui/Select';
import { PV_DELIVERY_KINDS, PV_DELIVERY_STATUSES, type PvDeliveryFilters } from '../../../types/pv';
import { useDeliveries } from '../hooks';
import { deliveryStatusWords } from '../labels';
import { ApiKeysPanel } from './ApiKeysPanel';
import { DeliveriesTable } from './DeliveriesTable';
import { DeliveryDetailModal } from './DeliveryDetailModal';
import { SigningSecretsPanel } from './SigningSecretsPanel';
import { CopyButton, Empty, Panel, ReadState } from './bits';

const STATUS_OPTIONS: SelectOption[] = [
  { value: '', label: 'Any status' },
  ...PV_DELIVERY_STATUSES.map((status) => ({ value: status, label: deliveryStatusWords(status).label })),
];

const KIND_LABEL: Record<string, string> = { status: 'Status callbacks', recording: 'Recording callbacks' };
const KIND_OPTIONS: SelectOption[] = [
  { value: '', label: 'Any kind' },
  ...PV_DELIVERY_KINDS.map((kind) => ({ value: kind, label: KIND_LABEL[kind] })),
];

/** A call SID as the API writes it (K1). */
const CALL_SID = /^CA[0-9a-f]{32}$/;

function DeliveriesPanel() {
  // ALL hooks unconditionally at the top (React #310).
  const id = useId();
  const [status, setStatus] = useState('');
  const [kind, setKind] = useState('');
  const [callSid, setCallSid] = useState('');
  const [open, setOpen] = useState<string | null>(null);

  const typedSid = callSid.trim();
  const filters = useMemo<PvDeliveryFilters>(
    () => ({
      status: status || undefined,
      kind: kind || undefined,
      // A half-typed SID would only ask for nothing: the filter applies once it is whole.
      callSid: CALL_SID.test(typedSid) ? typedSid : undefined,
    }),
    [status, kind, typedSid],
  );
  const deliveries = useDeliveries(filters);
  const rows = useMemo(() => deliveries.data?.pages.flatMap((page) => page.data) ?? [], [deliveries.data]);
  const filtered = Object.values(filters).some((value) => value !== undefined);

  return (
    <>
      <Panel
        title="Webhook deliveries"
        sub="Every status and recording callback sent to your server: whether it was accepted, how fast, and what was in it. A callback your server does not accept is retried for about a day."
        actions={
          <Button variant="ghost" size="sm" loading={deliveries.isRefetching && !deliveries.isFetchingNextPage} onClick={() => void deliveries.refetch()}>
            Refresh
          </Button>
        }
        flush
      >
        <form className="pv-filters" role="search" aria-label="Filter deliveries" onSubmit={(e) => e.preventDefault()}>
          <div className="pv-filter">
            <label className="dl-flabel" htmlFor={`${id}-status`}>Status</label>
            <Select id={`${id}-status`} className="dl-input" value={status} onChange={setStatus} options={STATUS_OPTIONS} />
          </div>
          <div className="pv-filter">
            <label className="dl-flabel" htmlFor={`${id}-kind`}>Kind</label>
            <Select id={`${id}-kind`} className="dl-input" value={kind} onChange={setKind} options={KIND_OPTIONS} />
          </div>
          <div className="pv-filter pv-filter--wide">
            <label className="dl-flabel" htmlFor={`${id}-call`}>Call SID</label>
            <input
              id={`${id}-call`}
              className="dl-input dl-input-mono"
              autoComplete="off"
              spellCheck={false}
              placeholder="CA…"
              value={callSid}
              aria-describedby={typedSid !== '' && !CALL_SID.test(typedSid) ? `${id}-call-help` : undefined}
              onChange={(e) => setCallSid(e.target.value)}
            />
            {typedSid !== '' && !CALL_SID.test(typedSid) && (
              <p id={`${id}-call-help`} className="dl-help">Paste the whole call SID: CA and 32 characters.</p>
            )}
          </div>
        </form>

        <div className="pv-panel-pad">
          <ReadState read={deliveries} hasData={rows.length > 0} loadingLabel="Loading deliveries…" subject="The deliveries" />
          {deliveries.isSuccess && rows.length === 0 && (
            <Empty>
              {filtered
                ? 'No delivery matches these filters.'
                : 'Nothing has been sent yet. Callbacks are sent when a number or a call has a status callback URL.'}
            </Empty>
          )}
        </div>

        {rows.length > 0 && <DeliveriesTable deliveries={rows} caption="Webhook deliveries, newest first" onOpen={setOpen} />}

        {deliveries.hasNextPage && (
          <div className="pv-more">
            <Button variant="ghost" size="sm" loading={deliveries.isFetchingNextPage} onClick={() => void deliveries.fetchNextPage()}>
              Show earlier deliveries
            </Button>
          </div>
        )}
      </Panel>

      {open !== null && <DeliveryDetailModal deliveryId={open} onClose={() => setOpen(null)} />}
    </>
  );
}

function ReferencePanel() {
  const base = `${window.location.origin}/api/v2`;
  const sample = `curl ${base}/account \\\n  -H "Authorization: Bearer $CRAG_API_KEY"`;
  return (
    <Panel title="Using the API" sub="Everything on these pages can be done from your own software with an API key.">
      <div className="pv-fields">
        <dl className="pv-kv">
          <div>
            <dt>Base URL</dt>
            <dd className="pv-kv-copy">
              <code className="pv-mono pv-break">{base}</code>
              <CopyButton text={base} what="base URL" />
            </dd>
          </div>
        </dl>
        <section aria-label="A first request">
          <div className="pv-sample-head">
            <h3 className="pv-detail-title">A first request: read your account</h3>
            <CopyButton text={sample} what="sample request" />
          </div>
          <pre className="pv-code-block" tabIndex={0}>{sample}</pre>
        </section>
        <div className="pv-ref-links">
          <Link to="/docs/programmable-voice" className="pv-ref-link">
            <BookOpen size={16} aria-hidden="true" />
            <span>
              <strong>Guide and API reference</strong>
              <span>Quickstart, every route, every instruction, webhooks and errors.</span>
            </span>
          </Link>
          <a href="/api/v2/openapi.json" target="_blank" rel="noreferrer" className="pv-ref-link">
            <FileJson size={16} aria-hidden="true" />
            <span>
              <strong>OpenAPI document</strong>
              <span>The machine-readable description of the API, for code generators and API clients (opens in a new tab).</span>
            </span>
          </a>
        </div>
      </div>
    </Panel>
  );
}

export function DevelopersTab() {
  return (
    <div className="dl-stack">
      <ApiKeysPanel />
      <SigningSecretsPanel />
      <DeliveriesPanel />
      <ReferencePanel />
    </div>
  );
}
