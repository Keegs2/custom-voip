/**
 * Signing secrets — how your server proves a request really came from the
 * platform. Two can be active at once, so a secret can be replaced without
 * dropping a single request. A secret is shown in full only when created.
 */
import { useRef, useState } from 'react';
import { createSigningSecret } from '../../../api/pv';
import { Disclosure } from '../../../components/layout/kit';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import type { PvSigningSecret } from '../../../types/pv';
import { ConfirmModal } from '../../admin/user-detail/components/ConfirmModal';
import { useDialogFocus } from '../../admin/user-detail/hooks';
import { describePvError } from '../errors';
import { dateTime } from '../format';
import { useSigningSecrets } from '../hooks';
import { VERIFY_NODE, VERIFY_PYTHON } from '../recipes';
import { usePvScope } from '../scope';
import { useShownOnce } from '../shownOnce';
import { CopyButton, Empty, Notice, Panel, Pill, Problem, ReadState, ShownOnce } from './bits';

const MAX_ACTIVE = 2;

interface AddSecretModalProps {
  /** True when a secret is already active: the new one overlaps it. */
  rotating: boolean;
  onCreated: () => void;
  onClose: () => void;
}

function AddSecretModal({ rotating, onCreated, onClose }: AddSecretModalProps) {
  // ALL hooks unconditionally at the top (React #310).
  const contentRef = useRef<HTMLDivElement>(null);
  const { apiCustomer } = usePvScope();
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const once = useShownOnce(onClose, saving);
  useDialogFocus(contentRef);

  // Created with a plain awaited call and kept in this dialog's state only:
  // a mutation would keep the secret in the mutation cache. No Idempotency-Key
  // is sent: the API does not keep an answer that holds a secret.
  async function create(): Promise<void> {
    if (saving) return;
    setSaving(true);
    setFailure(null);
    try {
      const created = await createSigningSecret(apiCustomer);
      once.show(created.secret);
      onCreated();
    } catch (error) {
      setFailure(error);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      onClose={once.requestClose}
      title={once.value === null ? 'Add a signing secret' : 'Your new signing secret'}
      maxWidth="max-w-xl"
      footer={
        once.value !== null ? (
          <Button variant="ghost" onClick={once.requestClose}>Done</Button>
        ) : (
          <>
            <Button variant="ghost" data-autofocus onClick={once.requestClose} disabled={saving}>
              Cancel
            </Button>
            <Button loading={saving} onClick={() => void create()}>
              Create secret
            </Button>
          </>
        )
      }
    >
      <div ref={contentRef}>
        {once.value !== null ? (
          <ShownOnce
            what="signing secret"
            value={once.value}
            summary="The secret was created. Requests are signed with it from now on."
            advice={
              rotating
                ? 'Add it to your server next to the old secret, check that requests still verify, then retire the old one here.'
                : 'Add it to your server and verify the signature of every request, using the recipe on this page.'
            }
            closeWarned={once.closeWarned}
            onCopied={once.markCopied}
          />
        ) : (
          <div className="pv-fields">
            <p className="pv-text">
              {rotating
                ? 'The new secret is added beside the one you have. Until you retire the old one, every request is signed with both, so your server keeps working while you switch it over.'
                : 'From now on, every request the platform sends to your server carries a signature made with this secret.'}
            </p>
            {failure !== null && <Problem error={failure} lead="The secret was not created." />}
          </div>
        )}
      </div>
    </Modal>
  );
}

function Recipe() {
  return (
    <Disclosure
      title="How to verify a signature"
      summary="X-Crag-Signature, with working code for Node and Python"
      variant="row"
      persistKey="pv:verify-recipe"
    >
      <div className="pv-fields">
        <p className="pv-text">
          Every request to your server (instruction requests and callbacks) carries the header{' '}
          <code className="pv-code">X-Crag-Signature: t=&lt;unix seconds&gt;,v1=&lt;hex&gt;[,v1=&lt;hex&gt;]</code>.
        </p>
        <ol className="pv-recipe-steps">
          <li>
            Take <code className="pv-code">t</code> and every <code className="pv-code">v1</code> from the header.
            Refuse the request if <code className="pv-code">t</code> is more than 300 seconds from now.
          </li>
          <li>
            Build the signed text: <code className="pv-code">t</code>, a full stop, then the payload. The payload is
            the exact request body for POST, and the exact request URL for GET. Use the raw bytes you received, before
            any parsing.
          </li>
          <li>
            Compute HMAC-SHA256 of that text with your signing secret (as plain text, not hex-decoded) and write it as
            lower-case hex.
          </li>
          <li>
            Accept the request if it equals any <code className="pv-code">v1</code>. There is one{' '}
            <code className="pv-code">v1</code> per active secret, so during a rotation either secret verifies.
          </li>
        </ol>
        {[
          { name: 'Node.js', code: VERIFY_NODE },
          { name: 'Python', code: VERIFY_PYTHON },
        ].map((sample) => (
          <section key={sample.name} aria-label={`${sample.name} sample`}>
            <div className="pv-sample-head">
              <h4 className="pv-detail-title">{sample.name}</h4>
              <CopyButton text={sample.code} what={`${sample.name} sample`} />
            </div>
            <pre className="pv-code-block" tabIndex={0}>{sample.code}</pre>
          </section>
        ))}
        <p className="pv-text pv-dim">
          Requests also carry <code className="pv-code">X-Revup-Signature</code>, the older scheme, for integrations
          built before this one. Callbacks add <code className="pv-code">X-Crag-Event-Id</code> (the same on every
          retry of one delivery, so you can ignore repeats) and <code className="pv-code">X-Crag-Call-Sid</code>.
        </p>
      </div>
    </Disclosure>
  );
}

export function SigningSecretsPanel() {
  // ALL hooks unconditionally at the top (React #310).
  const { mayWrite } = usePvScope();
  const { list, retire, reload } = useSigningSecrets();
  const [adding, setAdding] = useState(false);
  const [retiring, setRetiring] = useState<PvSigningSecret | null>(null);

  const secrets = list.data ?? [];
  const active = secrets.filter((secret) => secret.retiredAt === null);
  const full = active.length >= MAX_ACTIVE;
  const closeRetire = (): void => {
    retire.reset();
    setRetiring(null);
  };

  return (
    <>
      <Panel
        title="Signing secrets"
        sub="The platform signs every request it sends to your server, so your server can check that the request is genuine and unchanged."
        actions={
          mayWrite ? (
            <Button size="sm" disabled={full || list.data === undefined} title={full ? 'Retire one of the two active secrets first' : undefined} onClick={() => setAdding(true)}>
              Add a secret
            </Button>
          ) : undefined
        }
      >
        <div className="pv-fields">
          <ReadState read={list} hasData={list.data !== undefined} loadingLabel="Loading secrets…" subject="The signing secrets" />
          {list.data !== undefined && active.length === 0 && (
            <Notice tone="warn">
              <strong>Requests to your server are not signed.</strong> There is no active signing secret, so your
              server cannot tell a genuine request from a forged one. Add a secret.
            </Notice>
          )}
          {active.length === MAX_ACTIVE && (
            <Notice>
              Two secrets are active, so every request is signed with both. When your server uses the newer one,
              retire the older one.
            </Notice>
          )}
          {list.data !== undefined && secrets.length === 0 ? (
            <Empty>No signing secret has been created yet.</Empty>
          ) : (
            <ul className="pv-secrets">
              {secrets.map((secret) => (
                <li key={secret.id}>
                  <div>
                    <span className="pv-strong pv-mono">••••{secret.last4}</span>
                    <span className="pv-cell-sub">
                      Created {dateTime(secret.createdAt)}
                      {secret.retiredAt !== null && ` · retired ${dateTime(secret.retiredAt)}`}
                    </span>
                  </div>
                  <Pill tone={secret.retiredAt === null ? 'ok' : 'neutral'}>{secret.retiredAt === null ? 'Active' : 'Retired'}</Pill>
                  {mayWrite && secret.retiredAt === null && (
                    <button
                      type="button"
                      className="pv-quiet-btn pv-quiet-btn--danger"
                      disabled={active.length === 1}
                      title={active.length === 1 ? 'This is the only active secret. Add a new one before retiring it.' : undefined}
                      onClick={() => setRetiring(secret)}
                    >
                      Retire<span className="pv-sr"> the secret ending {secret.last4}</span>
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          <Recipe />
        </div>
      </Panel>

      {adding && <AddSecretModal rotating={active.length > 0} onCreated={reload} onClose={() => setAdding(false)} />}
      {retiring !== null && (
        <ConfirmModal
          title={`Retire the secret ending ${retiring.last4}?`}
          confirmLabel="Retire secret"
          busy={retire.isPending}
          error={retire.error === null ? null : describePvError(retire.error).message}
          onConfirm={() => retire.mutate(retiring.id, { onSuccess: closeRetire })}
          onClose={closeRetire}
        >
          <p className="pv-text">
            Requests stop being signed with it at once. If your server still checks only this secret, it will start
            refusing genuine requests, so make sure it uses the other secret first.
          </p>
        </ConfirmModal>
      )}
    </>
  );
}
