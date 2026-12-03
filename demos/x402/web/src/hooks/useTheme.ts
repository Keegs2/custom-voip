import { useCallback, useEffect, useState } from 'react';

export type Theme = 'light' | 'dark';

const STORAGE_KEY = 'x402_demo_theme';
const SYSTEM_DARK = '(prefers-color-scheme: dark)';

function storedChoice(): Theme | null {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return value === 'light' || value === 'dark' ? value : null;
  } catch {
    return null;
  }
}

/** Follows the system preference until the person picks a theme with the toggle. */
export function useTheme(): { theme: Theme; toggle: () => void } {
  const [choice, setChoice] = useState<Theme | null>(storedChoice);
  const [system, setSystem] = useState<Theme>(() => (window.matchMedia(SYSTEM_DARK).matches ? 'dark' : 'light'));

  useEffect(() => {
    const query = window.matchMedia(SYSTEM_DARK);
    const onChange = (event: MediaQueryListEvent): void => setSystem(event.matches ? 'dark' : 'light');
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }, []);

  const theme = choice ?? system;
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  const toggle = useCallback((): void => {
    const next: Theme = theme === 'dark' ? 'light' : 'dark';
    setChoice(next);
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // Private browsing: the choice still holds for this visit.
    }
  }, [theme]);

  return { theme, toggle };
}
