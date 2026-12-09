/**
 * PasswordIssued — the show-once panel after a password was set: the email
 * and the password with a copy button. The password exists only in the
 * dialog's state and is gone when the dialog closes.
 */

import { useEffect, useRef, type ReactNode } from 'react';
import { Button } from '../../../../components/ui/Button';
import { useCopy } from '../hooks';
import type { IssuedPassword } from '../types';

interface PasswordIssuedProps {
  issued: IssuedPassword;
  /** What just happened, e.g. "Dana Lee can now sign in." */
  summary: ReactNode;
  closeWarned: boolean;
  onCopied: () => void;
}

export function PasswordIssued({ issued, summary, closeWarned, onCopied }: PasswordIssuedProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const { state, copy } = useCopy(onCopied);

  // The form this panel replaced had the focus; take it.
  useEffect(() => {
    rootRef.current?.querySelector<HTMLElement>('[data-autofocus]')?.focus();
  }, []);

  return (
    <div ref={rootRef} className="usr-fields">
      <div className="usr-note usr-note--ok" role="status">
        {summary}
      </div>

      <dl className="usr-secret">
        <div>
          <dt>Email</dt>
          <dd>{issued.email}</dd>
        </div>
        <div>
          <dt>Password</dt>
          <dd className="usr-secret-row">
            <code>{issued.password}</code>
            <Button data-autofocus variant="primary" size="sm" onClick={() => copy(issued.password)}>
              {state === 'copied' ? 'Copied' : 'Copy password'}
            </Button>
          </dd>
        </div>
      </dl>

      <span className="usr-sr" role="status">
        {state === 'copied' && 'Password copied.'}
      </span>
      {state === 'failed' && (
        <p className="usr-error" role="alert">
          Could not copy. Select the password above and copy it.
        </p>
      )}

      <p className="usr-text">
        <strong>This password is shown only this once.</strong> Send it to {issued.name} privately, and ask them to
        change it under Account after signing in. If it gets lost, set a new one from their user page.
      </p>

      {closeWarned && (
        <div className="usr-note usr-note--warn" role="alert">
          You have not copied the password, and it cannot be shown again. Copy it now, or close again to leave without
          it.
        </div>
      )}
    </div>
  );
}
