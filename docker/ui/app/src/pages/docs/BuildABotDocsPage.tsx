/**
 * Build-a-Bot — public product guide (route `/docs/build-a-bot`).
 * Content lives in `guides/buildABot.tsx`. Public (outside RequireAuth),
 * inside AppLayout — no top padding.
 */

import { ProductGuide } from './components/ProductGuide';
import { buildABotGuide } from './guides/buildABot';

export function BuildABotDocsPage() {
  return <ProductGuide data={buildABotGuide} />;
}
