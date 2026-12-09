/**
 * Holds a just-created API key or signing secret for its show-once box. The
 * value lives in this component state and nowhere else: not in a query or
 * mutation cache, the URL, storage or a log. It is gone when the dialog
 * closes.
 */
import { useCallback, useState } from 'react';

export interface ShownOnceState {
  /** The secret to show; null before it was created. */
  value: string | null;
  /** True after a close was refused because the secret had not been copied. */
  closeWarned: boolean;
  show: (value: string) => void;
  markCopied: () => void;
  /** The dialog's close handler (X, Escape, backdrop, Done). */
  requestClose: () => void;
}

/**
 * Nothing closes while a save is in flight, and the first attempt to close
 * before the secret was copied only warns.
 */
export function useShownOnce(onClose: () => void, saving: boolean): ShownOnceState {
  const [value, setValue] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [closeWarned, setCloseWarned] = useState(false);

  const markCopied = useCallback(() => setCopied(true), []);
  const requestClose = useCallback(() => {
    if (saving) return;
    if (value !== null && !copied && !closeWarned) {
      setCloseWarned(true);
      return;
    }
    onClose();
  }, [saving, value, copied, closeWarned, onClose]);

  return { value, closeWarned, show: setValue, markCopied, requestClose };
}
