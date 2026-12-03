/**
 * Build-a-Bot — names for ids the server reports (`routed_to`, collected
 * field ids, `collect_id`), looked up in the bot's own definition so a
 * customer reads "Sales" and "Caller's name", not `sales` / `caller_name`.
 * Generic: it walks field TYPES, never a particular mold.
 */
import type { Bot, Mold } from '../../types/bots';
import { asCollectFields, asDeveloper, asRoutes, moldFields } from './values';

export interface BotLabels {
  route: (id: string | null | undefined) => string;
  field: (id: string) => string;
  group: (id: string, fallback?: string) => string;
}

function humanise(id: string): string {
  const s = id.replace(/_/g, ' ').trim();
  return s ? s[0].toUpperCase() + s.slice(1) : id;
}

export function botLabels(bot: Pick<Bot, 'answers' | 'developer' | 'mode'> | null | undefined, mold: Mold | undefined): BotLabels {
  const routes = new Map<string, string>([['on_call', 'the on-call people']]);
  const fields = new Map<string, string>();
  const groups = new Map<string, string>();
  if (bot) {
    if (bot.mode === 'developer') {
      const d = asDeveloper(bot.developer);
      for (const r of d.routes) routes.set(r.id, r.label || r.id);
      for (const g of d.collect) {
        groups.set(g.id, g.label || g.id);
        for (const f of g.fields) fields.set(f.id, f.label || f.id);
      }
    } else {
      for (const f of moldFields(mold)) {
        if (f.type === 'routes') for (const r of asRoutes(bot.answers[f.id])) routes.set(r.id, r.label || r.id);
        if (f.type === 'collect_fields') {
          groups.set(f.id, f.label);
          for (const c of asCollectFields(bot.answers[f.id])) fields.set(c.id, c.label || c.id);
        }
      }
    }
  }
  return {
    route: (id) => (id ? (routes.get(id) ?? humanise(id)) : ''),
    field: (id) => fields.get(id) ?? humanise(id),
    group: (id, fallback) => groups.get(id) ?? fallback ?? humanise(id),
  };
}

/** A collected value for display. */
export function showValue(v: string | number | boolean | null | undefined): string {
  if (v === null || v === undefined || v === '') return '—';
  if (typeof v === 'boolean') return v ? 'Yes' : 'No';
  return String(v);
}
