/**
 * The pages of the Programmable Voice documentation and their paths.
 *
 * `/docs/programmable-voice/errors` is a public contract: every `/v2` error
 * carries `doc_url: /docs/programmable-voice/errors#<code>`
 * (`docker/api/src/pv/errors.py`). Do not move it.
 */

export const PV_DOCS_BASE = '/docs/programmable-voice';

export type PvDocsPageId = 'guide' | 'flows' | 'api' | 'instructions' | 'webhooks' | 'limits' | 'errors' | 'reference';

export interface PvDocsPage {
  id: PvDocsPageId;
  /** Path segment under the base; empty for the guide itself. */
  segment: string;
  label: string;
  /** One line under the page title. */
  subtitle: string;
}

export const PV_DOCS_PAGES: PvDocsPage[] = [
  {
    id: 'guide',
    segment: '',
    label: 'Guide',
    subtitle: 'What it does, a first call, authentication, and what is not supported yet.',
  },
  {
    id: 'flows',
    segment: 'flows',
    label: 'Flows',
    subtitle: 'Handle calls without a server: build a flow from blocks, test it, publish it and attach it to a number.',
  },
  {
    id: 'api',
    segment: 'api',
    label: 'API',
    subtitle: 'Conventions and every /v2 route with its request and response.',
  },
  {
    id: 'instructions',
    segment: 'instructions',
    label: 'Instructions',
    subtitle: 'The XML document your server returns, and what each instruction really does.',
  },
  {
    id: 'webhooks',
    segment: 'webhooks',
    label: 'Webhooks',
    subtitle: 'What is sent to your server, how to verify it, and how callbacks are delivered.',
  },
  {
    id: 'limits',
    segment: 'limits',
    label: 'Limits and pricing',
    subtitle: 'Rate limits, call limits, what failing closed means, and how calls are priced.',
  },
  {
    id: 'errors',
    segment: 'errors',
    label: 'Errors',
    subtitle: 'Every error code the API answers, what it means and what to do.',
  },
  {
    id: 'reference',
    segment: 'reference',
    label: 'Reference',
    subtitle: 'Generated from the API’s own OpenAPI document.',
  },
];

export function pvDocsPath(id: PvDocsPageId, anchor?: string): string {
  const page = PV_DOCS_PAGES.find((p) => p.id === id);
  const path = page && page.segment ? `${PV_DOCS_BASE}/${page.segment}` : PV_DOCS_BASE;
  return anchor ? `${path}#${anchor}` : path;
}

/** The page a location shows. An unknown path under the base shows the guide. */
export function pvDocsPageFor(pathname: string): PvDocsPage {
  const rest = pathname.startsWith(PV_DOCS_BASE) ? pathname.slice(PV_DOCS_BASE.length) : '';
  const segment = rest.replace(/^\/+|\/+$/g, '');
  return PV_DOCS_PAGES.find((p) => p.segment === segment) ?? PV_DOCS_PAGES[0];
}

/** The element id a location's hash names, or '' (also for a malformed hash). */
export function anchorOf(hash: string): string {
  try {
    return decodeURIComponent(hash.replace(/^#/, ''));
  } catch {
    return '';
  }
}
