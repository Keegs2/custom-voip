/**
 * CustomerUcaasSection — UCaaS extension/voicemail management inside the customer
 * 360. Glass header with a count chip + auto-provision action, a glass extensions
 * table (presence, voicemail, DND, status), and a glass empty/auto-provision
 * prompt.
 *
 * Credentials: the API never returns a voicemail PIN or a softphone (SIP)
 * password from any GET. A new extension's voicemail PIN comes back ONCE, in
 * the auto-provision response (`initial_voicemail_pin`), and is shown once
 * here. The softphone password is never shown to anyone: "Rotate softphone
 * password" replaces it server-side and the user's softphone picks the new
 * one up from its next credentials fetch.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { apiRequest } from '../../../../api/client';
import { Button } from '../../../../components/ui/Button';
import { Modal } from '../../../../components/ui/Modal';
import { T } from '../../../../styles/theme';
import { Spinner } from '../../../../components/ui/Spinner';
import { useToast } from '../../../../components/ui/Toast';
import { useAuth } from '../../../../contexts/useAuth';
import { GlassChip } from '../../../../components/glass/GlassCard';
import { GLASS, hexToRgba } from '../../../../components/glass/glass';
import {
  errorNote,
  inlineLoading,
  sectionEyebrow,
  tableHead,
  tableShell,
} from '../styles';

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

interface Extension {
  id: number;
  extension: string;
  user_id: number | null;
  customer_id: number;
  display_name: string | null;
  assigned_did: string | null;
  voicemail_enabled: boolean;
  dnd: boolean;
  status: 'active' | 'disabled';
  user_name: string | null;
  user_email: string | null;
  presence_status: 'available' | 'busy' | 'away' | 'dnd' | 'offline';
  presence_message: string | null;
}

/** A just-created extension: the only response that carries a PIN. */
interface ProvisionedExtension extends Extension {
  initial_voicemail_pin?: string;
}

interface AutoProvisionResponse {
  count: number;
  provisioned: ProvisionedExtension[];
  message?: string;
}

/** One PIN to hand to its user — held in memory only, shown once. */
interface IssuedPin {
  extension: string;
  name: string;
  pin: string;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/**
 * Format an E.164 phone number to +1 (XXX) XXX-XXXX for North American numbers,
 * or return the raw value for other regions.
 */
function formatDid(did: string): string {
  // North American: +1 followed by exactly 10 digits
  const naMatch = did.match(/^\+1(\d{3})(\d{3})(\d{4})$/);
  if (naMatch) {
    return `+1 (${naMatch[1]}) ${naMatch[2]}-${naMatch[3]}`;
  }
  return did;
}

// ---------------------------------------------------------------------------
// Presence dot
// ---------------------------------------------------------------------------

const PRESENCE_COLORS: Record<Extension['presence_status'], string> = {
  available: 'var(--t-ok-solid)',
  busy: 'var(--t-danger-solid)',
  away: 'var(--t-warn-solid)',
  dnd: 'var(--t-violet)',
  offline: 'var(--t-line-strong)',
};

function PresenceDot({ status }: { status: Extension['presence_status'] }) {
  const color = PRESENCE_COLORS[status] ?? PRESENCE_COLORS.offline;
  return (
    <span
      title={status.charAt(0).toUpperCase() + status.slice(1)}
      style={{
        display: 'inline-block',
        width: 8,
        height: 8,
        borderRadius: '50%',
        background: color,
        boxShadow: status !== 'offline' ? `0 0 5px color-mix(in srgb, ${color} 60%, transparent)` : 'none',
        flexShrink: 0,
      }}
    />
  );
}

// ---------------------------------------------------------------------------
// Inline icon components
// ---------------------------------------------------------------------------

function HeadphonesIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      style={{ width: 16, height: 16, flexShrink: 0 }}
    >
      <path d="M3 18v-6a9 9 0 0 1 18 0v6" />
      <path d="M21 19a2 2 0 0 1-2 2h-1a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2h3zM3 19a2 2 0 0 0 2 2h1a2 2 0 0 0 2-2v-3a2 2 0 0 0-2-2H3z" />
    </svg>
  );
}

function UserCheckIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      style={{ width: 13, height: 13, flexShrink: 0 }}
    >
      <path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" />
      <circle cx="8.5" cy="7" r="4" />
      <polyline points="17 11 19 13 23 9" />
    </svg>
  );
}

function UserXIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      style={{ width: 13, height: 13, flexShrink: 0 }}
    >
      <path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" />
      <circle cx="8.5" cy="7" r="4" />
      <line x1="18" y1="8" x2="23" y2="13" />
      <line x1="23" y1="8" x2="18" y2="13" />
    </svg>
  );
}

// ---------------------------------------------------------------------------
// Table column headers
// ---------------------------------------------------------------------------

const COLUMNS = ['Ext', 'User', 'DID', 'Voicemail', 'DND', 'Presence', 'Status', 'Softphone'];

// ---------------------------------------------------------------------------
// Extension row
// ---------------------------------------------------------------------------

interface ExtensionRowProps {
  ext: Extension;
  index: number;
  accent: string;
  onRotate: (ext: Extension) => void;
}

function ExtensionRow({ ext, index, accent, onRotate }: ExtensionRowProps) {
  const navigate = useNavigate();

  const isAssigned = ext.user_id !== null;
  const isClickable = isAssigned;
  const baseBg = index % 2 === 0 ? 'transparent' : 'var(--t-hover)';

  function handleClick() {
    if (isClickable) {
      navigate(`/admin/user/${ext.user_id}`);
    }
  }

  return (
    <tr
      onClick={isClickable ? handleClick : undefined}
      style={{
        borderBottom: '1px solid var(--t-line-soft)',
        background: baseBg,
        cursor: isClickable ? 'pointer' : 'default',
        transition: 'background 0.1s',
      }}
      onMouseEnter={(e) => {
        if (isClickable) {
          e.currentTarget.style.background = hexToRgba(accent, 0.06);
        }
      }}
      onMouseLeave={(e) => {
        e.currentTarget.style.background = baseBg;
      }}
    >
      {/* Extension number */}
      <td style={{ padding: '8px 14px', whiteSpace: 'nowrap' }}>
        <span style={{ fontFamily: 'monospace', fontWeight: 700, fontSize: '0.9rem', color: accent, letterSpacing: '0.5px' }}>
          {ext.extension}
        </span>
      </td>

      {/* User */}
      <td style={{ padding: '8px 14px', minWidth: 160 }}>
        {isAssigned ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ color: GLASS.successText, flexShrink: 0 }}>
              <UserCheckIcon />
            </span>
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: '0.82rem', fontWeight: 600, color: GLASS.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {ext.display_name ?? ext.user_name ?? `User #${ext.user_id}`}
              </div>
              {ext.user_email && (
                <div style={{ fontSize: '0.7rem', color: GLASS.textFaint, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {ext.user_email}
                </div>
              )}
            </div>
          </div>
        ) : (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ color: GLASS.textFaint, flexShrink: 0 }}>
              <UserXIcon />
            </span>
            <span style={{ fontSize: '0.82rem', color: GLASS.textFaint, fontStyle: 'italic' }}>
              Unassigned
            </span>
          </div>
        )}
      </td>

      {/* DID */}
      <td style={{ padding: '8px 14px', fontFamily: 'monospace', fontSize: '0.78rem', color: ext.assigned_did ? GLASS.textMuted : GLASS.textFaint, whiteSpace: 'nowrap' }}>
        {ext.assigned_did ? formatDid(ext.assigned_did) : '—'}
      </td>

      {/* Voicemail */}
      <td style={{ padding: '8px 14px', textAlign: 'center' }}>
        <GlassChip
          label={ext.voicemail_enabled ? 'On' : 'Off'}
          color={ext.voicemail_enabled ? GLASS.successText : GLASS.textFaint}
        />
      </td>

      {/* DND */}
      <td style={{ padding: '8px 14px', textAlign: 'center' }}>
        <GlassChip label={ext.dnd ? 'On' : 'Off'} color={ext.dnd ? 'var(--t-violet)' : GLASS.textFaint} />
      </td>

      {/* Presence */}
      <td style={{ padding: '8px 14px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <PresenceDot status={ext.presence_status} />
          <span style={{ fontSize: '0.78rem', color: ext.presence_status === 'offline' ? GLASS.textFaint : GLASS.textMuted, textTransform: 'capitalize' }}>
            {ext.presence_status}
          </span>
        </div>
      </td>

      {/* Status */}
      <td style={{ padding: '8px 14px' }}>
        <GlassChip
          label={ext.status === 'active' ? 'Active' : 'Disabled'}
          color={ext.status === 'active' ? GLASS.success : GLASS.textFaint}
          dot={ext.status === 'active'}
        />
      </td>

      {/* Softphone credential — the row itself navigates, so stop the click */}
      <td style={{ padding: '8px 14px' }} onClick={(e) => e.stopPropagation()}>
        <Button variant="ghost" size="xs" onClick={() => onRotate(ext)}>
          Rotate softphone password
        </Button>
      </td>
    </tr>
  );
}

// ---------------------------------------------------------------------------
// Main section component
// ---------------------------------------------------------------------------

interface CustomerUcaasSectionProps {
  customerId: number;
  accent?: string;
}

export function CustomerUcaasSection({ customerId, accent = 'var(--t-accent-line)' }: CustomerUcaasSectionProps) {
  const qc = useQueryClient();
  const { toastOk, toastErr } = useToast();
  const { user: me } = useAuth();
  // An administrator with a home customer has their softphone there and
  // nowhere else, so "Use my softphone here" is not offered on another
  // customer's page.
  const softphoneIsElsewhere = me?.customer_id != null && me.customer_id !== customerId;
  // PINs returned by the last auto-provision. Memory only: they are shown
  // once and cannot be fetched again (dismissing or leaving the page drops them).
  const [issuedPins, setIssuedPins] = useState<IssuedPin[]>([]);
  // Extension awaiting the rotate confirmation.
  const [rotateTarget, setRotateTarget] = useState<Extension | null>(null);

  const { data, isLoading, isError } = useQuery<Extension[]>({
    queryKey: ['customerExtensions', customerId],
    queryFn: () => apiRequest<Extension[]>('GET', `/extensions?customer_id=${customerId}`),
    staleTime: 30_000,
  });

  const autoProvisionMutation = useMutation({
    mutationFn: () =>
      apiRequest<AutoProvisionResponse>('POST', '/extensions/auto-provision', {
        customer_id: customerId,
      }),
    onSuccess: (result) => {
      qc.invalidateQueries({ queryKey: ['customerExtensions', customerId] });
      setIssuedPins(
        result.provisioned
          .filter((p): p is ProvisionedExtension & { initial_voicemail_pin: string } =>
            typeof p.initial_voicemail_pin === 'string' && p.initial_voicemail_pin !== '')
          .map((p) => ({
            extension: p.extension,
            name: p.display_name ?? p.user_name ?? `Extension ${p.extension}`,
            pin: p.initial_voicemail_pin,
          })),
      );
      if (result.count === 0) {
        toastOk(result.message ?? 'All users already have extensions');
      } else {
        toastOk(
          `Auto-provisioned ${result.count} extension${result.count === 1 ? '' : 's'} successfully`,
        );
      }
    },
    onError: (err: Error) => toastErr(err.message),
  });

  // Give the signed-in administrator their own softphone extension in this
  // customer. Auto-provision covers an administrator only in their home
  // customer; this is for one with no home customer, or testing in another
  // customer. At most one per administrator: choosing another customer moves
  // it. The softphone picks the new credential up on the next page load.
  const staffExtensionMutation = useMutation({
    mutationFn: () =>
      apiRequest<{ extension: string; created: boolean; initial_voicemail_pin?: string }>(
        'POST', '/extensions/staff-extension', { customer_id: customerId },
      ),
    onSuccess: (result) => {
      qc.invalidateQueries({ queryKey: ['customerExtensions', customerId] });
      if (result.initial_voicemail_pin) {
        setIssuedPins([{ extension: result.extension, name: 'My extension', pin: result.initial_voicemail_pin }]);
      }
      toastOk(
        result.created
          ? `Extension ${result.extension} is yours in this customer. Reload the page to connect the softphone.`
          : `You already have extension ${result.extension} in this customer.`,
      );
    },
    onError: (err: Error) => toastErr(err.message),
  });

  const rotateMutation = useMutation({
    mutationFn: (ext: Extension) =>
      apiRequest<{ rotated: boolean }>('POST', `/extensions/${ext.id}/rotate-sip-password`),
    onSuccess: (_result, ext) => {
      setRotateTarget(null);
      toastOk(`Softphone password rotated for extension ${ext.extension}`);
    },
    onError: (err: Error) => {
      setRotateTarget(null);
      toastErr(err.message);
    },
  });

  const copyPin = (issued: IssuedPin) => {
    if (!navigator.clipboard) {
      toastErr('Copying is not available in this browser — select the PIN and copy it.');
      return;
    }
    navigator.clipboard.writeText(issued.pin).then(
      () => toastOk(`PIN for extension ${issued.extension} copied`),
      () => toastErr('Could not copy — select the PIN and copy it.'),
    );
  };

  const extensions = data ?? [];
  const count = extensions.length;

  // Determine if any extensions are unassigned — show auto-provision prompt
  const hasUnassigned = extensions.some((e) => e.user_id === null);

  return (
    <div>
      {/* Section header */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          marginBottom: 16,
          flexWrap: 'wrap',
          gap: 10,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span style={{ color: accent, display: 'flex', alignItems: 'center' }}>
            <HeadphonesIcon />
          </span>
          <span style={sectionEyebrow(accent)}>UCaaS Extensions</span>
          {!isLoading && !isError && (
            <GlassChip label={count === 1 ? '1 extension' : `${count} extensions`} color={accent} />
          )}
        </div>

        {/* The administrator's own softphone extension in this customer */}
        {!isLoading && !isError && !softphoneIsElsewhere && (
          <Button
            variant="ghost"
            size="xs"
            loading={staffExtensionMutation.isPending}
            onClick={() => staffExtensionMutation.mutate()}
            title="Give my administrator account a softphone extension in this customer (moves it here if I have one elsewhere)"
          >
            Use my softphone here
          </Button>
        )}

        {/* Auto-provision: creates an extension for every user of this customer
            who has none, and for every platform administrator whose home
            customer this is. Always offered — the list above only knows about
            extensions, not about users who do not have one yet, and the API
            answers "all users already have extensions" when there is nothing
            to do. */}
        {!isLoading && !isError && (
          <Button
            variant="primary"
            size="xs"
            loading={autoProvisionMutation.isPending}
            onClick={() => autoProvisionMutation.mutate()}
            title="Give an extension to every user of this customer who has none, including platform administrators whose home customer this is"
          >
            Auto-provision Extensions
          </Button>
        )}
      </div>

      {/* One-time voicemail PINs from the provisioning that just ran */}
      {issuedPins.length > 0 && (
        <div
          role="status"
          style={{
            marginBottom: 16,
            padding: '14px 16px',
            borderRadius: 12,
            border: `1px solid ${T.warnBorder}`,
            background: T.warnBg,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 12 }}>
            <div>
              <div style={{ fontSize: '0.82rem', fontWeight: 700, color: T.warnFg }}>
                New voicemail PINs — shown once
              </div>
              <p style={{ fontSize: '0.76rem', color: T.textSoft, margin: '4px 0 10px', lineHeight: 1.5 }}>
                Give each user their PIN now. They will not be shown again: once you
                dismiss this notice or leave the page, a PIN can only be replaced, not read.
              </p>
            </div>
            <Button variant="ghost" size="xs" onClick={() => setIssuedPins([])}>
              Dismiss
            </Button>
          </div>
          <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: 6 }}>
            {issuedPins.map((issued) => (
              <li
                key={issued.extension}
                style={{ display: 'flex', alignItems: 'center', gap: 12, fontSize: '0.8rem', color: T.text }}
              >
                <span style={{ minWidth: 64, fontWeight: 700 }}>Ext {issued.extension}</span>
                <span style={{ flex: 1, minWidth: 0, color: T.textDim, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {issued.name}
                </span>
                <code style={{ fontFamily: 'ui-monospace, monospace', fontSize: '0.9rem', letterSpacing: '0.12em', userSelect: 'all' }}>
                  {issued.pin}
                </code>
                <Button variant="ghost" size="xs" onClick={() => copyPin(issued)}>
                  Copy
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {isLoading && (
        <div style={inlineLoading}>
          <Spinner size="xs" /> Loading extensions…
        </div>
      )}

      {isError && <div style={errorNote()}>Could not load extensions.</div>}

      {/* Empty state */}
      {!isLoading && !isError && extensions.length === 0 && (
        <div
          style={{
            padding: '20px 18px',
            borderRadius: 14,
            background: hexToRgba(accent, 0.05),
            border: `1px dashed ${hexToRgba(accent, 0.25)}`,
            display: 'flex',
            flexDirection: 'column',
            gap: 12,
          }}
        >
          <p style={{ color: GLASS.textMuted, fontSize: '0.82rem', margin: 0, fontStyle: 'italic' }}>
            No extensions provisioned. Auto-provision gives an extension to every user of this
            customer, and to every platform administrator whose home customer this is.
          </p>
          <div>
            <Button
              variant="primary"
              size="sm"
              loading={autoProvisionMutation.isPending}
              onClick={() => autoProvisionMutation.mutate()}
            >
              Auto-provision Extensions
            </Button>
          </div>
        </div>
      )}

      {/* Extensions table */}
      {!isLoading && extensions.length > 0 && (
        <div style={{ ...tableShell, overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.78rem', color: 'var(--t-text)' }}>
            <thead>
              <tr>
                {COLUMNS.map((col) => (
                  <th
                    key={col}
                    style={{
                      ...tableHead,
                      textAlign: col === 'Voicemail' || col === 'DND' ? 'center' : 'left',
                    }}
                  >
                    {col}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {extensions.map((ext, i) => (
                <ExtensionRow key={ext.id} ext={ext} index={i} accent={accent} onRotate={setRotateTarget} />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Auto-provision CTA when there are some unassigned rows (not empty overall) */}
      {!isLoading && !isError && extensions.length > 0 && hasUnassigned && (
        <p style={{ fontSize: '0.72rem', color: GLASS.textFaint, margin: '10px 0 0', fontStyle: 'italic' }}>
          Some extensions are unassigned. Click "Auto-provision Extensions" to give an extension to
          every user of this customer who has none, including platform administrators whose home
          customer this is.
        </p>
      )}

      {/* Rotate softphone password — confirmation */}
      <Modal
        open={rotateTarget !== null}
        onClose={() => { if (!rotateMutation.isPending) setRotateTarget(null); }}
        title="Rotate softphone password?"
        footer={
          <>
            <Button variant="ghost" size="sm" disabled={rotateMutation.isPending} onClick={() => setRotateTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={rotateMutation.isPending}
              onClick={() => { if (rotateTarget) rotateMutation.mutate(rotateTarget); }}
            >
              Rotate password
            </Button>
          </>
        }
      >
        <p style={{ fontSize: '0.86rem', color: T.textSoft, lineHeight: 1.6, margin: 0 }}>
          This replaces the softphone (SIP) password of extension{' '}
          <strong style={{ color: T.text }}>{rotateTarget?.extension}</strong>
          {rotateTarget?.user_name ? ` (${rotateTarget.user_name})` : ''}. The new password is not
          shown to anyone. The user&rsquo;s softphone picks it up automatically the next time it
          fetches its credentials — it reconnects by itself; a softphone that is connected right
          now stays connected until its next reconnect. The voicemail PIN is not changed.
        </p>
      </Modal>
    </div>
  );
}
