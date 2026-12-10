/**
 * NewFlowModal — name a new flow and choose what it starts from. The flow is
 * made as a draft and opens in the builder; nothing answers a call until it
 * is published and chosen on a number.
 */
import { useId, useRef, useState, type FormEvent } from 'react';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import { PV_FLOW_LIMITS, type PvFlow, type PvFlowTemplate } from '../../../types/pvFlow';
import { useDialogFocus } from '../../admin/user-detail/hooks';
import { Problem } from '../components/bits';
import { useIdempotencyKeys } from '../hooks';
import { textProblem } from './checks';
import { useFlowChanges } from './hooks';

interface NewFlowModalProps {
  templates: PvFlowTemplate[];
  /** The starting point already chosen (from the empty state); null for none yet. */
  template: string | null;
  onClose: () => void;
  onCreated: (flow: PvFlow) => void;
}

export function NewFlowModal({ templates, template, onClose, onCreated }: NewFlowModalProps) {
  // ALL hooks unconditionally at the top (React #310).
  const id = useId();
  const contentRef = useRef<HTMLDivElement>(null);
  const { create } = useFlowChanges();
  const idempotency = useIdempotencyKeys();
  const [name, setName] = useState('');
  const [picked, setPicked] = useState<string>(() => template ?? templates.find((item) => item.key === 'blank')?.key ?? templates[0]?.key ?? '');
  const [tried, setTried] = useState(false);
  useDialogFocus(contentRef);

  const trimmed = name.trim();
  let nameError: string | null = null;
  if (trimmed === '') nameError = 'Give the flow a name, for example “Main line”.';
  else if (trimmed.length > PV_FLOW_LIMITS.name) nameError = `The name can be at most ${PV_FLOW_LIMITS.name} characters.`;
  else nameError = textProblem(trimmed);
  // A character that can never be saved is flagged as it is typed.
  const shownError = tried || (trimmed !== '' && nameError !== null && textProblem(trimmed) !== null) ? nameError : null;
  const saving = create.isPending;
  const formId = `${id}-form`;

  function close(): void {
    if (!saving) onClose();
  }

  function submit(event: FormEvent): void {
    event.preventDefault();
    if (saving) return;
    setTried(true);
    if (nameError !== null) {
      document.getElementById(`${id}-name`)?.focus();
      return;
    }
    const body = { name: trimmed, template: picked === '' ? undefined : picked };
    create.mutate(
      { ...body, idempotencyKey: idempotency.keyFor(body) },
      { onSuccess: onCreated, onSettled: (_flow, error) => idempotency.settle(error ?? undefined) },
    );
  }

  return (
    <Modal
      open
      onClose={close}
      title="New flow"
      maxWidth="max-w-xl"
      footer={
        <>
          <Button variant="ghost" onClick={close} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" form={formId} loading={saving}>
            Create and open
          </Button>
        </>
      }
    >
      <div ref={contentRef}>
        <form id={formId} className="pv-fields" noValidate onSubmit={submit}>
          <div className="pv-field">
            <label className="dl-flabel" htmlFor={`${id}-name`}>Name</label>
            <input
              id={`${id}-name`}
              data-autofocus
              className="dl-input"
              type="text"
              autoComplete="off"
              maxLength={PV_FLOW_LIMITS.name}
              placeholder="Main line"
              value={name}
              aria-invalid={shownError !== null}
              aria-describedby={`${id}-name-help`}
              onChange={(event) => setName(event.target.value)}
            />
            <p id={`${id}-name-help`} className={shownError !== null ? 'pv-field-error' : 'dl-help'} role={shownError !== null ? 'alert' : undefined}>
              {shownError ?? 'Only you see the name. It is how you pick the flow on a number.'}
            </p>
          </div>

          {templates.length > 0 && (
            <fieldset className="pv-checks">
              <legend className="dl-flabel">Start from</legend>
              {templates.map((item) => (
                <label key={item.key} className="pv-check pv-check--block">
                  <input type="radio" name={`${id}-template`} checked={picked === item.key} onChange={() => setPicked(item.key)} />
                  <span>
                    <strong>{item.name}.</strong> {item.description}
                  </span>
                </label>
              ))}
            </fieldset>
          )}

          {create.error !== null && <Problem error={create.error} lead="The flow was not created." />}
        </form>
      </div>
    </Modal>
  );
}
