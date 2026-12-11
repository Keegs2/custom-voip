/**
 * Programmable Voice flows — the instant checks: the obvious mistakes, found
 * as you type, in the same shape and with the same codes as the API's
 * validation results (docs/PV_FLOWS_CONTRACT.md F2). They are a convenience;
 * the API's results are the authority, and it checks more (who owns a
 * number, where a number may be dialled, loops).
 */
import {
  PV_FLOW_LIMITS,
  type PvFlowGraph,
  type PvFlowGraphNode,
  type PvFlowIssue,
} from '../../../types/pvFlow';

/** Characters no text in a flow may hold (and no control characters). */
const FORBIDDEN = /[${}\\`|[\]<>]/;
// eslint-disable-next-line no-control-regex
const CONTROL = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/;

/** Why a text cannot be saved, or null. */
export function textProblem(value: string): string | null {
  if (FORBIDDEN.test(value)) return 'These characters cannot be used: $ { } \\ ` | [ ] < >';
  if (CONTROL.test(value)) return 'This has a character that cannot be used. Type it again rather than pasting.';
  return null;
}

/** A full number: `+`, then 8 to 15 digits. */
export function isFullNumber(value: string): boolean {
  return /^\+[1-9]\d{7,14}$/.test(value);
}

/** A full number or the start of one: `+` and at least 2 digits. */
export function isNumberOrPrefix(value: string): boolean {
  return /^\+[1-9]\d{1,14}$/.test(value);
}

/** 911, 933, 988 and every N11 number, with or without the country code. */
export function isEmergency(value: string): boolean {
  const digits = value.replace(/\D/g, '');
  const short = digits.length === 4 && digits.startsWith('1') ? digits.slice(1) : digits;
  return /^([2-9]11|933|988)$/.test(short);
}

export function isHttpsUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && url.hostname !== '';
  } catch {
    return false;
  }
}

function isTime(value: string): boolean {
  return /^([01]\d|2[0-3]):[0-5]\d$/.test(value);
}

function inRange(value: number, range: { min: number; max: number }): boolean {
  return Number.isInteger(value) && value >= range.min && value <= range.max;
}

type Report = (field: string | null, code: string, message: string, level?: PvFlowIssue['level']) => void;

function checkText(report: Report, field: string, value: string, what: string, required: boolean): void {
  if (value === '') {
    if (required) report(field, 'required', `${what} is empty.`);
    return;
  }
  if (value.length > PV_FLOW_LIMITS.text) report(field, 'too_long', `${what} is longer than ${PV_FLOW_LIMITS.text} characters.`);
  const problem = textProblem(value);
  if (problem !== null) report(field, 'forbidden_characters', `${what}: ${problem.charAt(0).toLowerCase()}${problem.slice(1)}`);
}

function checkUrl(report: Report, field: string, value: string, what: string): void {
  if (value === '') return report(field, 'required', `${what} is empty.`);
  if (value.length > PV_FLOW_LIMITS.url) return report(field, 'too_long', `${what} is longer than ${PV_FLOW_LIMITS.url} characters.`);
  if (!isHttpsUrl(value)) return report(field, 'invalid_url', `${what} must be a full web address that starts with https://.`);
  const problem = textProblem(value);
  if (problem !== null) report(field, 'forbidden_characters', `${what}: ${problem.charAt(0).toLowerCase()}${problem.slice(1)}`);
}

function checkRange(report: Report, field: string, value: number, range: { min: number; max: number }, what: string): void {
  if (!inRange(value, range)) report(field, 'bad_shape', `${what} must be a whole number from ${range.min} to ${range.max}.`);
}

function checkNode(node: PvFlowGraphNode, report: Report): void {
  const limits = PV_FLOW_LIMITS;
  if (node.label !== undefined) {
    const problem = textProblem(node.label);
    if (problem !== null) report('label', 'forbidden_characters', `The name: ${problem.charAt(0).toLowerCase()}${problem.slice(1)}`);
  }
  switch (node.type) {
    case 'start':
    case 'hangup':
      return;
    case 'say':
      return checkText(report, 'text', node.config.text, 'The message', true);
    case 'play':
      return checkUrl(report, 'url', node.config.url, 'The audio address');
    case 'pause':
      return checkRange(report, 'seconds', node.config.seconds, limits.pause, 'The pause');
    case 'menu':
      checkText(report, 'prompt', node.config.prompt, 'The question', true);
      checkRange(report, 'timeout', node.config.timeout, limits.menuTimeout, 'The seconds to wait');
      checkRange(report, 'repeat', node.config.repeat, limits.menuRepeat, 'The times to repeat');
      return;
    case 'hours': {
      if (node.config.tz === '') report('tz', 'required', 'Choose a time zone.');
      const { windows } = node.config;
      if (windows.length < limits.windows.min) report('windows', 'required', 'Add at least one set of opening hours.');
      if (windows.length > limits.windows.max) report('windows', 'too_long', `There can be at most ${limits.windows.max} sets of opening hours.`);
      windows.forEach((window, index) => {
        const which = windows.length > 1 ? `Opening hours ${index + 1}` : 'The opening hours';
        if (window.days.length === 0) report('windows', 'required', `${which}: tick at least one day.`);
        if (!isTime(window.start) || !isTime(window.end)) report('windows', 'invalid_time', `${which}: enter both times.`);
        else if (window.start >= window.end) report('windows', 'invalid_time', `${which}: the closing time must be after the opening time.`);
      });
      return;
    }
    case 'caller': {
      const { numbers } = node.config;
      if (numbers.length < limits.callerNumbers.min) report('numbers', 'required', 'Add at least one number or prefix.');
      if (numbers.length > limits.callerNumbers.max) report('numbers', 'too_long', `There can be at most ${limits.callerNumbers.max} numbers.`);
      for (const number of numbers) {
        if (!isNumberOrPrefix(number)) {
          report('numbers', 'invalid_number', `“${number}” is not a number or prefix. Start with + and the country code, for example +1617.`);
        }
      }
      return;
    }
    case 'forward': {
      const { numbers } = node.config;
      if (numbers.length < limits.forwardNumbers.min) report('numbers', 'required', 'Add the phone number to ring.');
      if (numbers.length > limits.forwardNumbers.max) report('numbers', 'too_long', `A call can ring at most ${limits.forwardNumbers.max} numbers.`);
      for (const number of numbers) {
        if (isEmergency(number)) report('numbers', 'emergency_not_supported', 'Emergency numbers cannot be dialled from a flow.');
        else if (!isFullNumber(number)) {
          report('numbers', 'invalid_number', `“${number}” is not a full phone number. Include the area code, for example +1 617 555 0100.`);
        }
      }
      checkRange(report, 'timeout', node.config.timeout, limits.forwardTimeout, 'The seconds to ring');
      return;
    }
    case 'message':
      checkText(report, 'prompt', node.config.prompt, 'The message', false);
      checkRange(report, 'max_seconds', node.config.max_seconds, limits.messageSeconds, 'The longest message');
      return;
    case 'handoff':
      return checkUrl(report, 'url', node.config.url, 'The server address');
  }
}

/** The instant checks for a whole graph, blocks first and then the shape of the flow. */
export function checkGraph(graph: PvFlowGraph): PvFlowIssue[] {
  const issues: PvFlowIssue[] = [];
  for (const node of graph.nodes) {
    checkNode(node, (field, code, message, level = 'error') => issues.push({ nodeId: node.id, field, code, level, message }));
  }

  if (graph.nodes.length > PV_FLOW_LIMITS.nodes) {
    issues.push({
      nodeId: null,
      field: null,
      code: 'too_large',
      level: 'error',
      message: `A flow can have at most ${PV_FLOW_LIMITS.nodes} blocks. This one has ${graph.nodes.length}.`,
    });
  }

  const next = new Map<string, string[]>();
  for (const edge of graph.edges) next.set(edge.source, [...(next.get(edge.source) ?? []), edge.target]);
  const start = graph.nodes.find((node) => node.type === 'start');
  if (start !== undefined && (next.get(start.id) ?? []).length === 0) {
    issues.push({
      nodeId: start.id,
      field: null,
      code: 'nothing_after_start',
      level: 'error',
      message: 'Nothing happens when a call starts. Connect “Call starts” to a block.',
    });
  }
  if (start !== undefined) {
    const reached = new Set<string>([start.id]);
    const queue = [start.id];
    while (queue.length > 0) {
      for (const target of next.get(queue.pop() ?? '') ?? []) {
        if (!reached.has(target)) {
          reached.add(target);
          queue.push(target);
        }
      }
    }
    for (const node of graph.nodes) {
      if (!reached.has(node.id)) {
        issues.push({
          nodeId: node.id,
          field: null,
          code: 'unreachable',
          level: 'warning',
          message: 'No call can reach this block. Connect something to it, or remove it.',
        });
      }
    }
  }
  return issues;
}

/** The part of an issue's field that names a setting (`numbers[2]` and `numbers.2` both name `numbers`). */
export function fieldKey(field: string | null): string | null {
  return field === null ? null : field.split(/[.[]/)[0];
}

/**
 * What is shown: the instant checks, plus the API's results for anything the
 * instant checks did not already report on the same block and setting.
 */
export function mergeIssues(instant: readonly PvFlowIssue[], server: readonly PvFlowIssue[]): PvFlowIssue[] {
  const covered = new Set(instant.map((issue) => `${issue.nodeId ?? ''}|${fieldKey(issue.field) ?? ''}`));
  const codes = new Set(instant.map((issue) => `${issue.nodeId ?? ''}|${issue.code}`));
  const extra = server.filter((issue) => {
    if (codes.has(`${issue.nodeId ?? ''}|${issue.code}`)) return false;
    return issue.field === null || !covered.has(`${issue.nodeId ?? ''}|${fieldKey(issue.field) ?? ''}`);
  });
  const all = [...instant, ...extra];
  return [...all.filter((issue) => issue.level === 'error'), ...all.filter((issue) => issue.level === 'warning')];
}

/** The id of the control for one setting, so choosing a problem can move the focus to it. */
export function settingId(field: string): string {
  return `pvf-setting-${field}`;
}
