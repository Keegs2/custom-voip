import { useState } from 'react';
import type { FormEvent } from 'react';
import { ApiError, describeError } from '../api/client';
import type { Backend } from '../api/types';
import { Notice } from './ui';

interface SignInProps {
  backend: Backend;
  /** Shown when the page sent the person back here (an expired or changed token). */
  notice: string | null;
  onSignedIn: (token: string) => void;
}

export function SignIn({ backend, notice, onSignedIn }: SignInProps) {
  const [token, setToken] = useState('');
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    const candidate = token.trim();
    if (candidate === '') return;
    setChecking(true);
    setError(null);
    try {
      await backend.verify(candidate);
      onSignedIn(candidate);
    } catch (failure) {
      setError(
        failure instanceof ApiError && failure.status === 401
          ? 'That token was not accepted. Check it and try again.'
          : describeError(failure),
      );
      setChecking(false);
    }
  };

  const message = error ?? notice;

  return (
    <main className="signin">
      <form className="signin-card" onSubmit={submit} aria-labelledby="signin-title">
        <p className="eyebrow">Granite CRAG · payments demo</p>
        <h1 id="signin-title">When a machine pays for a phone call</h1>
        <p className="signin-lede">
          A software agent places calls and pays for them itself, three different ways. This page shows each step in
          plain words.
        </p>
        <p className="testnet-note">
          <span className="testnet-dot" aria-hidden="true" />
          Base Sepolia test network. No real money moves.
        </p>
        <label className="field" htmlFor="admin-token">
          <span className="field-label">Admin token</span>
          <input
            id="admin-token"
            className="input"
            type="password"
            autoComplete="off"
            spellCheck={false}
            required
            autoFocus
            value={token}
            onChange={(event) => setToken(event.target.value)}
            aria-describedby="admin-token-hint"
            aria-invalid={error !== null}
          />
          <span id="admin-token-hint" className="field-hint">
            Kept for this browser tab only and forgotten when the tab closes.
          </span>
        </label>
        {message !== null && <Notice tone="danger">{message}</Notice>}
        <button className="btn btn-primary btn-block" type="submit" disabled={checking}>
          {checking ? 'Checking…' : 'Open the demo'}
        </button>
      </form>
    </main>
  );
}
