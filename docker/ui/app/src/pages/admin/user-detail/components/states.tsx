/** Loading / error / empty states and small shared pieces of the Users area. */

import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { ChevronLeft } from 'lucide-react';
import { Button } from '../../../../components/ui/Button';
import { Spinner } from '../../../../components/ui/Spinner';
import type { UserRole } from '../../../../types/auth';
import { roleLabel } from '../labels';

export function LoadingState({ label }: { label: string }) {
  return (
    <div className="usr-state usr-state--row" role="status">
      <Spinner size="md" />
      <span>{label}</span>
    </div>
  );
}

interface ErrorStateProps {
  message: string;
  onRetry?: () => void;
}

export function ErrorState({ message, onRetry }: ErrorStateProps) {
  return (
    <div className="usr-state" role="alert">
      <span>{message}</span>
      {onRetry && (
        <Button variant="ghost" size="sm" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  );
}

export function EmptyState({ children }: { children: ReactNode }) {
  return <div className="usr-state">{children}</div>;
}

export function BackLink({ to, label }: { to: string; label: string }) {
  return (
    <Link to={to} className="usr-back">
      <ChevronLeft size={15} strokeWidth={2.2} aria-hidden="true" />
      {label}
    </Link>
  );
}

export function RoleTag({ role }: { role: UserRole }) {
  const tone = role === 'admin' ? ' usr-tag--admin' : role === 'user' ? ' usr-tag--user' : '';
  return <span className={`usr-tag${tone}`}>{roleLabel(role)}</span>;
}

export function StatusTag({ status }: { status: string }) {
  const active = status === 'active';
  return <span className={`usr-tag ${active ? 'usr-tag--ok' : 'usr-tag--off'}`}>{active ? 'Active' : 'Disabled'}</span>;
}
