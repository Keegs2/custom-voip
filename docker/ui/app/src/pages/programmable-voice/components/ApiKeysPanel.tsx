/**
 * API keys — what your software signs in to the API with. A key is shown in
 * full only once, when it is created; afterwards only its first characters
 * (the prefix) identify it.
 */
import { useId, useRef, useState, type FormEvent } from 'react';
import { createKey } from '../../../api/pv';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import { PV_SCOPES, type PvApiKey, type PvScope } from '../../../types/pv';
import { ConfirmModal } from '../../admin/user-detail/components/ConfirmModal';
import { useDialogFocus } from '../../admin/user-detail/hooks';
import { describePvError } from '../errors';
import { ago, dateTime } from '../format';
import { useKeys, useNow } from '../hooks';
import { SCOPE_WORDS } from '../labels';
import { usePvScope } from '../scope';
import { useShownOnce } from '../shownOnce';
import { Empty, Panel, Pill, Problem, ReadState, ShownOnce } from './bits';

const NAME_MAX = 80;

interface CreateKeyModalProps {
  onCreated: () => void;
  onClose: () => void;
}

function CreateKeyModal({ onCreated, onClose }: CreateKeyModalProps) {
  // ALL hooks unconditionally at the top (React #310).
  const id = useId();
  const contentRef = useRef<HTMLDivElement>(null);
  const { apiCustomer } = usePvScope();
  const [name, setName] = useState('');
  const [everything, setEverything] = useState(true);
  const [scopes, setScopes] = useState<PvScope[]>(['calls:read', 'calls:write']);
  const [tried, setTried] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const once = useShownOnce(onClose, saving);
  useDialogFocus(contentRef);

  const formId = `${id}-form`;
  const nameError = tried && name.trim() === '' ? 'Give the key a name, so you can tell it apart later.' : null;
  const scopeError = tried && !everything && scopes.length === 0 ? 'Tick at least one thing the key can do.' : null;

  // The key is created with a plain awaited call and kept in this dialog's
  // state only: a mutation would keep the answer in the mutation cache. No
  // Idempotency-Key is sent: the API does not keep an answer that holds a secret.
  async function submit(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (saving) return;
    setTried(true);
    if (name.trim() === '') {
      document.getElementById(`${id}-name`)?.focus();
      return;
    }
    if (!everything && scopes.length === 0) return;
    // No scopes listed means every scope (contract K6).
    const body = { name: name.trim(), scopes: everything ? [] : scopes };
    setSaving(true);
    setFailure(null);
    try {
      const created = await createKey(apiCustomer, body);
      once.show(created.key);
      onCreated();
    } catch (error) {
      setFailure(error);
    } finally {
      setSaving(false);
    }
  }

  function toggle(scope: PvScope, on: boolean): void {
    setScopes((current) => PV_SCOPES.filter((name_) => (name_ === scope ? on : current.includes(name_))));
  }

  return (
    <Modal
      open
      onClose={once.requestClose}
      title={once.value === null ? 'Create an API key' : 'Your new API key'}
      maxWidth="max-w-xl"
      footer={
        once.value !== null ? (
          <Button variant="ghost" onClick={once.requestClose}>Done</Button>
        ) : (
          <>
            <Button variant="ghost" onClick={once.requestClose} disabled={saving}>
              Cancel
            </Button>
            <Button type="submit" form={formId} loading={saving}>
              Create key
            </Button>
          </>
        )
      }
    >
      <div ref={contentRef}>
        {once.value !== null ? (
          <ShownOnce
            what="API key"
            value={once.value}
            summary={
              <>
                The key <strong>{name.trim()}</strong> was created and works now.
              </>
            }
            advice="Store it where your software keeps its secrets (an environment variable or a secret manager), never in code you share. If it is lost, revoke it here and create another."
            closeWarned={once.closeWarned}
            onCopied={once.markCopied}
          />
        ) : (
          <form id={formId} className="pv-fields" noValidate onSubmit={(event) => void submit(event)}>
            <div className="pv-field">
              <label className="dl-flabel" htmlFor={`${id}-name`}>Name</label>
              <input
                id={`${id}-name`}
                data-autofocus
                className="dl-input"
                maxLength={NAME_MAX}
                autoComplete="off"
                placeholder="Production server"
                value={name}
                aria-invalid={nameError !== null}
                aria-describedby={`${id}-name-help`}
                onChange={(event) => setName(event.target.value)}
              />
              <p id={`${id}-name-help`} className={nameError !== null ? 'pv-field-error' : 'dl-help'} role={nameError !== null ? 'alert' : undefined}>
                {nameError ?? 'Only for you: where the key is used.'}
              </p>
            </div>

            <fieldset className="pv-checks">
              <legend className="dl-flabel">What the key can do</legend>
              <label className="pv-check pv-check--block">
                <input type="radio" name={`${id}-access`} checked={everything} onChange={() => setEverything(true)} />
                <span>
                  <strong>Everything.</strong> All of the API for this account, including anything added later.
                </span>
              </label>
              <label className="pv-check pv-check--block">
                <input type="radio" name={`${id}-access`} checked={!everything} onChange={() => setEverything(false)} />
                <span>
                  <strong>Only what is ticked.</strong> Safer for a key that does one job.
                </span>
              </label>
              {!everything && (
                <div className="pv-scope-grid">
                  {PV_SCOPES.map((scope) => (
                    <label key={scope} className="pv-check">
                      <input type="checkbox" checked={scopes.includes(scope)} onChange={(event) => toggle(scope, event.target.checked)} />
                      <span>
                        {SCOPE_WORDS[scope]} <code className="pv-code">{scope}</code>
                      </span>
                    </label>
                  ))}
                </div>
              )}
              {scopeError !== null && (
                <p className="pv-field-error" role="alert">{scopeError}</p>
              )}
            </fieldset>

            {failure !== null && <Problem error={failure} lead="The key was not created." />}
          </form>
        )}
      </div>
    </Modal>
  );
}

function keyState(key: PvApiKey, nowMs: number): { label: string; tone: 'ok' | 'neutral' | 'warn' } {
  if (key.revokedAt !== null) return { label: 'Revoked', tone: 'neutral' };
  if (key.expiresAt !== null && Date.parse(key.expiresAt) <= nowMs) return { label: 'Expired', tone: 'warn' };
  return { label: 'Active', tone: 'ok' };
}

export function ApiKeysPanel() {
  // ALL hooks unconditionally at the top (React #310).
  const { mayWrite } = usePvScope();
  const { list, revoke, reload } = useKeys();
  const now = useNow(false);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<PvApiKey | null>(null);

  const keys = list.data ?? [];
  const closeRevoke = (): void => {
    revoke.reset();
    setRevoking(null);
  };

  return (
    <>
      <Panel
        title="API keys"
        sub="Your software sends a key with every request to the API. Treat a key like a password."
        actions={
          mayWrite ? (
            <Button size="sm" onClick={() => setCreating(true)}>
              Create a key
            </Button>
          ) : undefined
        }
        flush
      >
        <div className="pv-panel-pad">
          <ReadState read={list} hasData={list.data !== undefined} loadingLabel="Loading keys…" subject="The keys" />
          {list.data?.length === 0 && (
            <Empty>
              <strong>No API key yet.</strong>
              <span>Create one to place calls and read call data from your own software.</span>
            </Empty>
          )}
        </div>

        {keys.length > 0 && (
          <div className="pv-table-wrap">
            <table className="pv-table">
              <caption className="pv-sr">API keys</caption>
              <thead>
                <tr>
                  <th scope="col" className="dl-th">Name</th>
                  <th scope="col" className="dl-th">Key starts with</th>
                  <th scope="col" className="dl-th">Can do</th>
                  <th scope="col" className="dl-th">Created</th>
                  <th scope="col" className="dl-th">Last used</th>
                  <th scope="col" className="dl-th">State</th>
                  {mayWrite && <th scope="col" className="dl-th"><span className="pv-sr">Actions</span></th>}
                </tr>
              </thead>
              <tbody>
                {keys.map((key) => {
                  const state = keyState(key, now);
                  return (
                    <tr key={key.id} className="dl-row">
                      <td className="pv-strong">{key.name}</td>
                      <td className="pv-mono pv-nowrap">crag_live_{key.prefix}…</td>
                      <td>
                        {key.scopes.length === 0 ? (
                          'Everything'
                        ) : (
                          <span title={key.scopes.join(', ')}>
                            {key.scopes.length} of {PV_SCOPES.length} permissions
                          </span>
                        )}
                      </td>
                      <td className="pv-nowrap">{dateTime(key.createdAt)}</td>
                      <td className="pv-nowrap">{ago(key.lastUsedAt, now)}</td>
                      <td>
                        <Pill tone={state.tone}>{state.label}</Pill>
                      </td>
                      {mayWrite && (
                        <td className="pv-actions-cell">
                          {key.revokedAt === null && (
                            <button type="button" className="pv-quiet-btn pv-quiet-btn--danger" onClick={() => setRevoking(key)}>
                              Revoke<span className="pv-sr"> the key {key.name}</span>
                            </button>
                          )}
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {creating && <CreateKeyModal onCreated={reload} onClose={() => setCreating(false)} />}
      {revoking !== null && (
        <ConfirmModal
          title={`Revoke the key “${revoking.name}”?`}
          confirmLabel="Revoke key"
          busy={revoke.isPending}
          error={revoke.error === null ? null : describePvError(revoke.error).message}
          onConfirm={() => revoke.mutate(revoking.id, { onSuccess: closeRevoke })}
          onClose={closeRevoke}
        >
          <p className="pv-text">
            Anything that still uses this key is refused at once, and a revoked key cannot be switched back on. Give
            your software a new key first.
          </p>
        </ConfirmModal>
      )}
    </>
  );
}
