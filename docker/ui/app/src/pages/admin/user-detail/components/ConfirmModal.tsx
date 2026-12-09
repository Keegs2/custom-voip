/**
 * ConfirmModal — the confirmation for disabling or deleting a user. Focus
 * opens on Cancel, so Enter never confirms by accident.
 */

import { useRef, type ReactNode } from 'react';
import { Button } from '../../../../components/ui/Button';
import { Modal } from '../../../../components/ui/Modal';
import { useDialogFocus } from '../hooks';
import '../../../../styles/users.css';

interface ConfirmModalProps {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  busy: boolean;
  /** The server's refusal, shown as-is. */
  error: string | null;
  /** Another way forward, offered beside the refusal (e.g. disable instead of delete). */
  alternative?: { label: string; onClick: () => void };
  onConfirm: () => void;
  onClose: () => void;
}

export function ConfirmModal({ title, children, confirmLabel, busy, error, alternative, onConfirm, onClose }: ConfirmModalProps) {
  const contentRef = useRef<HTMLDivElement>(null);
  useDialogFocus(contentRef);

  const close = (): void => {
    if (!busy) onClose();
  };

  return (
    <Modal
      open
      onClose={close}
      title={title}
      maxWidth="max-w-md"
      footer={
        <>
          <Button variant="ghost" data-autofocus onClick={close} disabled={busy}>
            Cancel
          </Button>
          {alternative ? (
            <Button onClick={alternative.onClick}>{alternative.label}</Button>
          ) : (
            <Button variant="danger" onClick={onConfirm} loading={busy}>
              {confirmLabel}
            </Button>
          )}
        </>
      }
    >
      <div ref={contentRef} className="usr-fields">
        {children}
        {error && (
          <div className="usr-note usr-note--danger" role="alert">
            {error}
          </div>
        )}
      </div>
    </Modal>
  );
}
