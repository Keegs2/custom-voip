/**
 * BotDetailPage (`/bots/:botId`, and `/bots/:botId/conversations/:conversationId`
 * — the path the collection emails link to) — one bot: Overview,
 * Conversations, Collected details, and — for a bot that places calls —
 * Calls to make. Header actions follow the server's state rules
 * (services/bots/store.py): Go live / Publish changes (edit's last step),
 * Pause (live only), Resume (paused, published, and — inbound — with a
 * number), Edit, Delete.
 *
 * React #310: every hook is above the first return.
 */
import { useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { CirclePause, CirclePlay, Pencil, Phone, Rocket, Trash2 } from 'lucide-react';
import type { Bot } from '../../types/bots';
import { CUSTOM_MOLD_ID } from '../../types/bots';
import { deleteBot, pauseBot, resumeBot } from '../../api/bots';
import { Button } from '../../components/ui/Button';
import { Modal } from '../../components/ui/Modal';
import { TabBar } from '../../components/ui/TabBar';
import { useToast } from '../../components/ui/useToast';
import {
  BOTS_ROOT,
  findMold,
  friendlyError,
  stateError,
  useBot,
  useBotKeys,
  useBotsScope,
  useBotsStatus,
  useMolds,
  useVoices,
} from './hooks';
import { botLabels } from './labels';
import { fmtNumber } from './format';
import { BabPage } from './components/BabPage';
import { StatusGate } from './components/StatusGate';
import { MoldIcon, StatusPill } from './components/bits';
import { LoadError, Loading } from './components/states';
import { OverviewTab } from './components/detail/OverviewTab';
import { ConversationsTab } from './components/detail/ConversationsTab';
import { CollectionsTab } from './components/detail/CollectionsTab';
import { CallsTab } from './components/detail/CallsTab';

type DetailTab = 'overview' | 'conversations' | 'collected' | 'calls';
const TABS: readonly DetailTab[] = ['overview', 'conversations', 'collected', 'calls'];

export function BotDetailPage() {
  const { botId: raw, conversationId: rawConv } = useParams();
  const openConversation = rawConv && /^\d+$/.test(rawConv) ? Number(rawConv) : null;
  const botId = raw && /^\d+$/.test(raw) ? Number(raw) : null;
  const scope = useBotsScope();
  const status = useBotsStatus();
  const open = Boolean(status.data?.product_enabled && (status.data.entitled || scope.isAdmin));
  const bot = useBot(open ? botId : null);
  const molds = useMolds(open);
  const voices = useVoices(open);
  const keys = useBotKeys();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { toastOk, toastErr } = useToast();
  const [params, setParams] = useSearchParams();
  const [confirmDelete, setConfirmDelete] = useState(false);

  const b = bot.data;
  const mold = findMold(molds.data, b?.mold);
  const labels = botLabels(b, mold);
  const mayWrite = scope.roleMayWrite && (status.data?.can_write ?? false);
  const makesCalls = b ? mold?.direction === 'outbound' || b.mold === 'operations_worker' : false;
  const rawTab = params.get('tab');
  const tab: DetailTab =
    openConversation !== null
      ? 'conversations'
      : TABS.includes(rawTab as DetailTab) && (rawTab !== 'calls' || makesCalls)
        ? (rawTab as DetailTab)
        : 'overview';

  const onSaved = (saved: Bot, message: string) => {
    qc.setQueryData(keys.bot(saved.id), saved);
    void qc.invalidateQueries({ queryKey: [BOTS_ROOT] });
    toastOk(message);
  };
  const pause = useMutation({
    mutationFn: () => pauseBot(botId as number),
    onSuccess: (s) => onSaved(s, `${s.name} is paused. Callers to its number are turned away until you resume it.`),
    onError: (e) => toastErr(stateError(e, 'pausing the bot')),
  });
  const resume = useMutation({
    mutationFn: () => resumeBot(botId as number),
    onSuccess: (s) => onSaved(s, `${s.name} is live again.`),
    onError: (e) => toastErr(stateError(e, 'resuming the bot')),
  });
  const remove = useMutation({
    mutationFn: () => deleteBot(botId as number),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [BOTS_ROOT] });
      toastOk('Bot deleted. Its number is free for something else.');
      navigate('/bots', { replace: true });
    },
    onError: (e) => toastErr(friendlyError(e, 'deleting the bot')),
  });

  const setTab = (t: DetailTab) => {
    if (openConversation !== null) {
      navigate(`/bots/${botId}${t === 'overview' ? '' : `?tab=${t}`}`, { replace: true });
      return;
    }
    setParams(
      (prev) => {
        const q = new URLSearchParams(prev);
        if (t === 'overview') q.delete('tab');
        else q.set('tab', t);
        return q;
      },
      { replace: true },
    );
  };
  // The open conversation lives in the path, so an emailed link (and Back) works.
  const openConv = (cid: number | null) =>
    navigate(cid === null ? `/bots/${botId}?tab=conversations` : `/bots/${botId}/conversations/${cid}`);

  const voiceName = voices.data?.find((v) => v.id === b?.voice)?.name ?? b?.voice ?? '';
  const moldName = b ? (b.mold === CUSTOM_MOLD_ID ? 'Custom bot' : (mold?.name ?? b.mold)) : '';

  // Mirrors store.set_paused / publish: what the bot needs before it can take calls.
  const reachable = makesCalls || Boolean(b?.number);
  const needsNumber = b !== undefined && !makesCalls && !b.number;
  const canResume = b?.status === 'paused' && b.published_version !== null && reachable;
  const linkBtn = { textDecoration: 'none' } as const;
  const actions =
    b && mayWrite ? (
      <>
        {b.status === 'live' && (
          <Button variant="ghost" icon={<CirclePause size={15} aria-hidden="true" />} loading={pause.isPending} onClick={() => pause.mutate()}>
            Pause
          </Button>
        )}
        {canResume && (
          <Button variant="success" icon={<CirclePlay size={15} aria-hidden="true" />} loading={resume.isPending} onClick={() => resume.mutate()}>
            Resume
          </Button>
        )}
        {needsNumber && b.status !== 'live' && (
          <Link to={`/bots/${b.id}/edit?step=number`} className="dl-btn dl-btn-ghost" style={linkBtn}>
            <Phone size={14} aria-hidden="true" /> Pick a number
          </Link>
        )}
        {b.status === 'live' && b.has_unpublished_changes && (
          <Link to={`/bots/${b.id}/edit?step=live`} className="dl-btn dl-btn-ghost" style={linkBtn}>
            <Rocket size={14} aria-hidden="true" /> Publish changes
          </Link>
        )}
        {b.status === 'draft' && reachable && (
          <Link to={`/bots/${b.id}/edit?step=live`} className="dl-btn dl-btn-ghost" style={linkBtn}>
            <Rocket size={14} aria-hidden="true" /> Go live
          </Link>
        )}
        {b.status === 'paused' && b.published_version === null && (
          <Link to={`/bots/${b.id}/edit?step=live`} className="dl-btn dl-btn-ghost" style={linkBtn}>
            <Rocket size={14} aria-hidden="true" /> Publish
          </Link>
        )}
        <Link to={`/bots/${b.id}/edit`} className="dl-btn dl-btn-primary" style={{ textDecoration: 'none' }}>
          <Pencil size={14} aria-hidden="true" /> Edit
        </Link>
        <Button variant="danger" icon={<Trash2 size={14} aria-hidden="true" />} onClick={() => setConfirmDelete(true)} aria-label={`Delete ${b.name}`}>
          Delete
        </Button>
      </>
    ) : undefined;

  return (
    <BabPage
      trail={b?.name ?? 'Bot'}
      title={
        b ? (
          <span className="bab-row" style={{ gap: 10 }}>
            <span className="bab-icon-badge"><MoldIcon moldId={b.mold} /></span>
            {b.name}
          </span>
        ) : (
          'Bot'
        )
      }
      titleAside={b ? <StatusPill status={b.status} /> : undefined}
      subtitle={
        b
          ? `${moldName}${makesCalls ? ' · places calls' : b.number ? ` · ${b.status === 'live' ? 'answers' : 'number'} ${fmtNumber(b.number)}` : ' · no number yet'}`
          : undefined
      }
      side={actions}
    >
      <StatusGate status={status} isAdmin={scope.isAdmin} showNotices={false}>
        {() => {
          if (botId === null) return <LoadError message="That bot address isn't right." />;
          if (bot.isLoading) return <Loading label="Opening your bot…" />;
          if (bot.isError || !b) return <LoadError message={friendlyError(bot.error, 'this bot')} onRetry={() => void bot.refetch()} />;
          return (
            <>
              <TabBar
                tabs={[
                  { id: 'overview', label: 'Overview' },
                  { id: 'conversations', label: 'Conversations' },
                  { id: 'collected', label: 'Collected details' },
                  ...(makesCalls ? [{ id: 'calls', label: 'Calls to make' }] : []),
                ]}
                activeTab={tab}
                onTabChange={(t) => setTab(t as DetailTab)}
              />
              {tab === 'overview' && (
                <OverviewTab bot={b} mold={mold} voiceName={voiceName} mayWrite={mayWrite} makesCalls={makesCalls} />
              )}
              {tab === 'conversations' && (
                <ConversationsTab botId={b.id} labels={labels} openId={openConversation} onOpen={openConv} />
              )}
              {tab === 'collected' && <CollectionsTab botId={b.id} customerId={b.customer_id} labels={labels} />}
              {tab === 'calls' && makesCalls && (
                <CallsTab botId={b.id} customerId={b.customer_id} labels={labels} mayWrite={mayWrite} isLive={b.status === 'live'} />
              )}
            </>
          );
        }}
      </StatusGate>

      <Modal
        open={confirmDelete && Boolean(b)}
        onClose={() => setConfirmDelete(false)}
        title={`Delete ${b?.name ?? 'this bot'}?`}
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmDelete(false)}>Keep it</Button>
            <Button variant="danger" loading={remove.isPending} onClick={() => remove.mutate()}>
              Delete the bot
            </Button>
          </>
        }
      >
        <p className="bab-help" style={{ fontSize: '0.86rem' }}>
          {b?.number
            ? `It stops answering ${fmtNumber(b.number)} straight away and the number becomes free for something else. `
            : ''}
          {makesCalls ? 'Calls still waiting in its batches are cancelled. ' : ''}
          The bot is removed and can&apos;t be brought back. Its past conversations and collected details are kept.
        </p>
      </Modal>
    </BabPage>
  );
}
