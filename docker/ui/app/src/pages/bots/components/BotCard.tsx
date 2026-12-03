/**
 * BotCard — one of the customer's bots on the home page: name, mold, status
 * (icon + words), number, and the last 7 days (conversations, talk time)
 * from the list record's `last_7_days`.
 */
import { Link } from 'react-router-dom';
import { Phone, PhoneOff, PhoneOutgoing } from 'lucide-react';
import type { BotListItem, Mold } from '../../../types/bots';
import { CUSTOM_MOLD_ID } from '../../../types/bots';
import { fmtNumber, fmtTalk } from '../format';
import { MoldIcon, StatusPill } from './bits';

interface BotCardProps {
  bot: BotListItem;
  mold: Mold | undefined;
  customerName?: string;
}

export function BotCard({ bot, mold, customerName }: BotCardProps) {
  const moldName = bot.mold === CUSTOM_MOLD_ID ? 'Custom bot' : (mold?.name ?? bot.mold);
  const outbound = mold?.direction === 'outbound';
  const week = bot.last_7_days;

  return (
    <Link to={`/bots/${bot.id}`} className="bab-card">
      <div className="bab-card-head">
        <span className="bab-icon-badge">
          <MoldIcon moldId={bot.mold} />
        </span>
        <div style={{ minWidth: 0, flex: 1 }}>
          <div className="bab-card-title">{bot.name}</div>
          <div className="bab-card-sub">
            {moldName}
            {customerName ? ` · ${customerName}` : ''}
          </div>
        </div>
        <StatusPill status={bot.status} />
      </div>

      <div className="bab-row bab-small" style={{ gap: 6 }}>
        {outbound ? (
          <>
            <PhoneOutgoing size={13} aria-hidden="true" className="bab-muted" />
            <span className="bab-muted">Places calls</span>
          </>
        ) : bot.number ? (
          <>
            <Phone size={13} aria-hidden="true" className="bab-muted" />
            <span className="bab-mono">{fmtNumber(bot.number)}</span>
          </>
        ) : (
          <>
            <PhoneOff size={13} aria-hidden="true" className="bab-faint" />
            <span className="bab-muted">No number yet</span>
          </>
        )}
        {bot.has_unpublished_changes && <span className="bab-pill bab-pill--info">Unpublished changes</span>}
      </div>

      <div className="bab-card-stats" aria-label="Last 7 days">
        <div>
          <div className="bab-stat-label">Conversations, 7 days</div>
          <div className="bab-stat-value">{week.conversations.toLocaleString()}</div>
        </div>
        <div>
          <div className="bab-stat-label">Talk time, 7 days</div>
          <div className="bab-stat-value">{fmtTalk(week.talk_seconds)}</div>
        </div>
      </div>
    </Link>
  );
}
