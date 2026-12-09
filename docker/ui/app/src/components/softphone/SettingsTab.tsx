import { Check, Moon, PhoneOff, Sun } from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';
import { useTheme } from '../../contexts/ThemeContext';
import type { PresenceStatus } from '../../types/softphone';
import { DeviceSelector } from './DeviceSelector';
import { HubShortcuts } from './HubParts';
import { PresenceIndicator } from './PresenceIndicator';

const PRESENCE_OPTIONS: { value: PresenceStatus; label: string }[] = [
  { value: 'available', label: 'Available' },
  { value: 'away', label: 'Away' },
  { value: 'busy', label: 'Busy' },
  { value: 'dnd', label: 'Do not disturb' },
  { value: 'offline', label: 'Appear offline' },
];

const CONNECTION_WORDS = {
  disconnected: 'Not connected',
  connecting: 'Connecting…',
  connected: 'Signing in…',
  registered: 'Registered',
  error: 'Connection problem, retrying',
} as const;

interface SettingsTabProps {
  noPhoneLine: boolean;
  /** Leave the phone and open a page of the portal. */
  onOpen: (path: string) => void;
}

export function SettingsTab({ noPhoneLine, onOpen }: SettingsTabProps) {
  const { credentials, connectionState, presence, setPresence } = useSoftphone();
  const { theme, setTheme } = useTheme();

  return (
    <>
      <section className="sp-card" aria-labelledby="sp-set-line">
        <h3 id="sp-set-line" className="sp-card__title">Your line</h3>
        {noPhoneLine || !credentials ? (
          <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
            <span className="sp-tile__icon" aria-hidden="true"><PhoneOff size={16} /></span>
            <div>
              <div className="sp-tile__title">No phone line</div>
              <div className="sp-row__sub" style={{ whiteSpace: 'normal' }}>
                Chat and contacts work. Calls need an extension: ask your administrator to assign one.
              </div>
            </div>
          </div>
        ) : (
          <dl style={{ display: 'flex', flexDirection: 'column', gap: 6, margin: 0 }}>
            <div className="sp-kv"><dt>Name</dt><dd>{credentials.display_name}</dd></div>
            <div className="sp-kv"><dt>Extension</dt><dd>{credentials.extension}</dd></div>
            <div className="sp-kv"><dt>Line</dt><dd>{CONNECTION_WORDS[connectionState]}</dd></div>
          </dl>
        )}
      </section>

      {!noPhoneLine && credentials && (
        <section className="sp-card" aria-labelledby="sp-set-status">
          <h3 id="sp-set-status" className="sp-card__title">Your status</h3>
          <div role="radiogroup" aria-labelledby="sp-set-status" style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            {PRESENCE_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                role="radio"
                aria-checked={presence === opt.value}
                className="sp-menu__item sp-hl"
                onClick={() => void setPresence(opt.value)}
              >
                <PresenceIndicator status={opt.value} size={9} />
                {opt.label}
                {presence === opt.value && <Check size={14} aria-hidden="true" />}
              </button>
            ))}
          </div>
        </section>
      )}

      {!noPhoneLine && credentials && (
        <section className="sp-card" aria-labelledby="sp-set-audio">
          <h3 id="sp-set-audio" className="sp-card__title">Audio</h3>
          <DeviceSelector />
        </section>
      )}

      <section className="sp-card" aria-labelledby="sp-set-look">
        <h3 id="sp-set-look" className="sp-card__title">Appearance</h3>
        <div className="sp-seg" role="radiogroup" aria-labelledby="sp-set-look">
          <button type="button" role="radio" aria-checked={theme === 'light'} className="sp-seg__btn sp-hl" onClick={() => setTheme('light')}>
            <Sun size={14} aria-hidden="true" /> Light
          </button>
          <button type="button" role="radio" aria-checked={theme === 'dark'} className="sp-seg__btn sp-hl" onClick={() => setTheme('dark')}>
            <Moon size={14} aria-hidden="true" /> Dark
          </button>
        </div>
      </section>

      <section className="sp-card" aria-labelledby="sp-set-more">
        <h3 id="sp-set-more" className="sp-card__title">More</h3>
        <HubShortcuts variant="list" onOpen={onOpen} />
      </section>
    </>
  );
}
