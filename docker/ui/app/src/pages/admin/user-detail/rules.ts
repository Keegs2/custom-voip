/**
 * The rules of docs/PORTAL_USERS_CONTRACT.md U1, mirrored for early feedback
 * (the API enforces them), and the password generator.
 */

import type { UserRole } from '../../../types/auth';

export const EMAIL_MAX = 254;
export const NAME_MAX = 100;
export const PASSWORD_MIN = 6;
/** The API hashes with bcrypt, which takes at most 72 bytes (not characters). */
export const PASSWORD_MAX = 72;

/** The API's email pattern. */
const EMAIL_PATTERN = /^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$/;

/** C0 and C1 control characters (line breaks, tabs, escape codes). */
function hasControlCharacter(text: string): boolean {
  for (const ch of text) {
    const code = ch.codePointAt(0) ?? 0;
    if (code < 0x20 || (code >= 0x7f && code <= 0x9f)) return true;
  }
  return false;
}

/** Each check returns the sentence to show, or null when the value is fine. */

export function checkName(name: string): string | null {
  const trimmed = name.trim();
  if (!trimmed) return 'Enter the person’s name.';
  if (trimmed.length > NAME_MAX) return `Use ${NAME_MAX} characters or fewer.`;
  if (hasControlCharacter(trimmed)) return 'Remove the line breaks or other hidden characters from the name.';
  return null;
}

export function checkEmail(email: string): string | null {
  const trimmed = email.trim();
  if (!trimmed) return 'Enter their email address. They sign in with it.';
  if (trimmed.length > EMAIL_MAX) return `Use ${EMAIL_MAX} characters or fewer.`;
  if (!EMAIL_PATTERN.test(trimmed)) return 'Enter an email address like name@company.com.';
  return null;
}

export function checkPassword(password: string): string | null {
  if (!password) return 'Enter a password, or choose Generate.';
  if (password.length < PASSWORD_MIN) return `Use at least ${PASSWORD_MIN} characters.`;
  if (new TextEncoder().encode(password).length > PASSWORD_MAX) {
    return `Use ${PASSWORD_MAX} characters or fewer (accented letters and emoji count as more than one).`;
  }
  return null;
}

export function checkCustomer(role: UserRole, customerId: number | null): string | null {
  if (role !== 'admin' && customerId === null) return 'Choose the customer this person belongs to.';
  return null;
}

/** Letters and digits that are hard to confuse when read aloud or retyped (no 0 O 1 l I). */
const PASSWORD_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789';
const GENERATED_LENGTH = 20;

/**
 * A strong random password from `crypto.getRandomValues`: 20 characters from
 * a 56-character alphabet (about 116 bits). Bytes that would bias the pick
 * are thrown away, so every character is equally likely.
 */
export function generatePassword(): string {
  const limit = 256 - (256 % PASSWORD_ALPHABET.length);
  const bytes = new Uint8Array(GENERATED_LENGTH * 2);
  let password = '';
  while (password.length < GENERATED_LENGTH) {
    crypto.getRandomValues(bytes);
    for (const byte of bytes) {
      if (byte < limit && password.length < GENERATED_LENGTH) {
        password += PASSWORD_ALPHABET[byte % PASSWORD_ALPHABET.length];
      }
    }
  }
  return password;
}
