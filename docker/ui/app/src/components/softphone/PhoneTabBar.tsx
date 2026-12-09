import { useRef, type KeyboardEvent, type ReactNode } from 'react';

export interface PhoneTab<Id extends string> {
  id: Id;
  label: string;
  icon: ReactNode;
  /** A count on the icon (unread messages, missed calls). */
  badge?: number;
  badgeTone?: 'danger';
  /** What the count means, for the accessible name: "3 unread messages". */
  badgeLabel?: string;
}

interface PhoneTabBarProps<Id extends string> {
  tabs: PhoneTab<Id>[];
  /** The tab on screen, or null while the call screen covers the tabs. */
  selected: Id | null;
  /** The tab the keyboard lands on when none is selected. */
  fallbackFocus: Id;
  onSelect: (id: Id) => void;
  /** `tabId(id)` / `panelId(id)`: the ids the tabs and their panel share. */
  tabId: (id: Id) => string;
  panelId: (id: Id) => string;
}

/**
 * The phone's bottom tab bar: icon + label, as on a handset. A WAI-ARIA
 * tablist with a roving tabindex: Left / Right / Home / End move to a tab
 * and select it.
 */
export function PhoneTabBar<Id extends string>({
  tabs,
  selected,
  fallbackFocus,
  onSelect,
  tabId,
  panelId,
}: PhoneTabBarProps<Id>) {
  const listRef = useRef<HTMLDivElement>(null);
  const focusable = selected ?? fallbackFocus;

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const at = tabs.findIndex((t) => t.id === focusable);
    let next = -1;
    if (e.key === 'ArrowRight') next = (at + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') next = (at - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = tabs.length - 1;
    if (next < 0) return;
    e.preventDefault();
    const tab = tabs[next];
    onSelect(tab.id);
    listRef.current?.querySelector<HTMLElement>(`#${CSS.escape(tabId(tab.id))}`)?.focus();
  };

  return (
    <div ref={listRef} className="sp-tabs" role="tablist" aria-label="Softphone sections" onKeyDown={onKeyDown}>
      {tabs.map((tab) => {
        const isSelected = selected === tab.id;
        const count = tab.badge ?? 0;
        return (
          <button
            key={tab.id}
            id={tabId(tab.id)}
            type="button"
            role="tab"
            aria-selected={isSelected}
            aria-controls={isSelected ? panelId(tab.id) : undefined}
            aria-label={count > 0 && tab.badgeLabel ? `${tab.label}, ${tab.badgeLabel}` : tab.label}
            tabIndex={tab.id === focusable ? 0 : -1}
            className="sp-tab sp-hl"
            onClick={() => onSelect(tab.id)}
          >
            <span className="sp-tab__icon" aria-hidden="true">
              {tab.icon}
              {count > 0 && (
                <span className="sp-badge sp-badge--corner" data-tone={tab.badgeTone}>
                  {count > 99 ? '99+' : count}
                </span>
              )}
            </span>
            <span className="sp-tab__label" aria-hidden="true">{tab.label}</span>
          </button>
        );
      })}
    </div>
  );
}
