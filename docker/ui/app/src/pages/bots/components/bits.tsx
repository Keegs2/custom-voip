/**
 * Small presentational pieces shared by the Build-a-Bot pages.
 */
import { useId } from 'react';
import {
  Bot,
  CircleDot,
  CirclePause,
  CirclePlay,
  Code2,
  HelpCircle,
  MoonStar,
  PhoneOutgoing,
  Siren,
  UserRound,
  type LucideIcon,
} from 'lucide-react';
import type { BotStatus, ConversationOutcome } from '../../../types/bots';
import { CUSTOM_MOLD_ID } from '../../../types/bots';
import { OUTCOME_LABEL, OUTCOME_TONE, STATUS_LABEL } from '../format';
import { Select } from '../../../components/ui/Select';
import { useCustomerOptions } from '../../../components/useCustomerOptions';

/* ─── mold icon ────────────────────────────────────────────────────────── */

const MOLD_ICON: Record<string, LucideIcon> = {
  receptionist: UserRound,
  after_hours: MoonStar,
  on_call: Siren,
  faq: HelpCircle,
  operations_worker: PhoneOutgoing,
  [CUSTOM_MOLD_ID]: Code2,
};

export function MoldIcon({ moldId, size = 18 }: { moldId: string; size?: number }) {
  const Icon = MOLD_ICON[moldId] ?? Bot;
  return <Icon size={size} strokeWidth={1.8} aria-hidden="true" />;
}

/* ─── status pill ──────────────────────────────────────────────────────── */

const STATUS_ICON: Record<BotStatus, LucideIcon> = { live: CirclePlay, paused: CirclePause, draft: CircleDot };
const STATUS_TONE: Record<BotStatus, string> = { live: 'ok', paused: 'warn', draft: '' };

export function StatusPill({ status }: { status: BotStatus }) {
  const Icon = STATUS_ICON[status] ?? CircleDot;
  const tone = STATUS_TONE[status];
  return (
    <span className={`bab-pill${tone ? ` bab-pill--${tone}` : ''}`}>
      <Icon size={12} aria-hidden="true" />
      {STATUS_LABEL[status] ?? status}
    </span>
  );
}

export function OutcomePill({ outcome }: { outcome: ConversationOutcome }) {
  const tone = OUTCOME_TONE[outcome] ?? 'neutral';
  return (
    <span className={`bab-pill${tone === 'neutral' ? '' : ` bab-pill--${tone}`}`}>
      {OUTCOME_LABEL[outcome] ?? outcome}
    </span>
  );
}

/* ─── admin customer picker ────────────────────────────────────────────── */

interface CustomerPickerProps {
  value: number | undefined;
  onChange: (id: number | undefined) => void;
  /** Offer "All customers" (lists) or require one (building a bot). */
  allowAll: boolean;
}

/**
 * Admins only: whose bots to show / who a new bot is for. Shares the one
 * customer-list query with the sidebar's customer-view picker.
 */
export function CustomerPicker({ value, onChange, allowAll }: CustomerPickerProps) {
  const id = useId();
  const { customers, isLoading, isError } = useCustomerOptions(true);
  const options = [
    ...(allowAll ? [{ value: '', label: 'All customers', pinned: true }] : []),
    ...customers.map((c) => ({
      value: String(c.id),
      label: c.name,
      hint: c.bots_enabled ? 'Build-a-Bot on' : 'Build-a-Bot off',
    })),
  ];
  return (
    <div className="bab-scope-picker">
      <label htmlFor={id} className="dl-flabel" style={{ margin: 0 }}>
        Customer
      </label>
      <Select
        id={id}
        className="dl-input"
        searchable
        value={value === undefined ? '' : String(value)}
        onChange={(v) => onChange(v ? Number(v) : undefined)}
        options={options}
        placeholder="Pick a customer…"
        loading={isLoading}
        emptyText={isError ? 'Customers couldn’t load' : 'No customers'}
      />
    </div>
  );
}
