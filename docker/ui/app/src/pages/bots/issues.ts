/**
 * Build-a-Bot — mapping server validation issues (`POST /bots/{id}/validate`,
 * a 422 from publish or save) onto the field that must change.
 *
 * An issue's `field` is a dotted path from the bot record:
 *   name                          → the bot's name
 *   voice                         → the voice step
 *   number                        → the number step
 *   answers.routes[0].target      → mold field `routes`, item 0, key `target`
 *   developer.collect[1].label    → developer key `collect`, item 1, key `label`
 * Editors receive the remainder (`[0].target`) and place the message on the
 * exact item; anything they cannot place is shown at the field level.
 */
import type { ValidationIssue } from '../../types/bots';
import { hintedMessage } from './format';

/** An issue relative to the editor that receives it. */
export interface SubIssue {
  /** Remaining path, '' when it is about the field as a whole. */
  path: string;
  message: string;
}

export interface ParsedIssue {
  /** 'answers' | 'developer' | 'name' | 'voice' | 'number' | other top-level key. */
  root: string;
  /** The mold field id / developer key, '' for a top-level field. */
  key: string;
  rest: string;
  message: string;
}

export function parseIssue(issue: ValidationIssue): ParsedIssue {
  const message = hintedMessage(issue.code, issue.message);
  const m = /^([A-Za-z_][A-Za-z0-9_]*)(.*)$/.exec(issue.field.trim());
  if (!m) return { root: '', key: '', rest: '', message };
  const root = m[1];
  const after = m[2];
  if ((root === 'answers' || root === 'developer') && after.startsWith('.')) {
    const k = /^\.([A-Za-z0-9_]+)(.*)$/.exec(after);
    if (k) return { root, key: k[1], rest: k[2], message };
  }
  return { root, key: '', rest: after, message };
}

/** Issues for one mold field / developer key. */
export function issuesFor(issues: readonly ValidationIssue[], root: string, key: string): SubIssue[] {
  return issues
    .map(parseIssue)
    .filter((p) => p.root === root && p.key === key)
    .map((p) => ({ path: p.rest, message: p.message }));
}

/** Issues for item `i` of a list, with the `[i]` prefix removed. */
export function issuesAt(issues: readonly SubIssue[], i: number): SubIssue[] {
  const prefix = `[${i}]`;
  return issues
    .filter((s) => s.path.startsWith(prefix))
    .map((s) => ({ path: s.path.slice(prefix.length), message: s.message }));
}

/** Issues for key `k` inside an item (`.target`), with the prefix removed. */
export function issuesKey(issues: readonly SubIssue[], k: string): SubIssue[] {
  const prefix = `.${k}`;
  return issues
    .filter((s) => s.path === prefix || s.path.startsWith(`${prefix}.`) || s.path.startsWith(`${prefix}[`))
    .map((s) => ({ path: s.path.slice(prefix.length), message: s.message }));
}

/** Issues that no item/key editor will show (about the whole list/field). */
export function wholeFieldIssues(issues: readonly SubIssue[]): SubIssue[] {
  return issues.filter((s) => s.path === '' || !s.path.startsWith('['));
}

export function messages(issues: readonly SubIssue[]): string[] {
  return [...new Set(issues.map((i) => i.message))];
}

/** Which builder location an issue belongs to (for "Fix this" and the stepper). */
export interface IssueLocation {
  step: 'blanks' | 'voice' | 'number' | 'live';
  /** Part of the blanks step (mold step index / developer part index). */
  part: number;
  /** `data-field` of the element to scroll to, when known. */
  field: string | null;
}

/**
 * Place an issue: `answers.<id>` → the mold step holding that field;
 * `developer.<key>` → the developer part listing that key; `name` → the first
 * part; `voice` / `number` → their steps; anything else → Go live.
 */
export function locateIssue(
  issue: ValidationIssue,
  moldStepFieldIds: readonly (readonly string[])[],
  developerPartKeys: readonly (readonly string[])[] | null,
): IssueLocation {
  const p = parseIssue(issue);
  if (p.root === 'name') return { step: 'blanks', part: 0, field: 'name' };
  if (p.root === 'voice') return { step: 'voice', part: 0, field: null };
  if (p.root === 'number' || p.root === 'did') return { step: 'number', part: 0, field: null };
  if (p.root === 'answers' && p.key) {
    const idx = moldStepFieldIds.findIndex((ids) => ids.includes(p.key));
    if (idx >= 0) return { step: 'blanks', part: idx, field: p.key };
  }
  if (p.root === 'developer' && p.key && developerPartKeys) {
    const idx = developerPartKeys.findIndex((keys) => keys.includes(p.key));
    if (idx >= 0) return { step: 'blanks', part: idx, field: p.key };
  }
  if (p.root === 'include_transcript' && developerPartKeys) {
    return { step: 'blanks', part: developerPartKeys.length - 1, field: 'completion_webhook_url' };
  }
  return { step: 'live', part: 0, field: null };
}
