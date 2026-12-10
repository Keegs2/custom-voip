/**
 * Programmable Voice documentation (public, inside AppLayout): the guide at
 * `/docs/programmable-voice` and its pages under it (`flows`, `api`, `instructions`,
 * `webhooks`, `limits`, `errors`, `reference`). The page is chosen from the
 * address, so one route (`docs/programmable-voice/*`) serves them all.
 *
 * `/docs/programmable-voice/errors#<code>` is what every `/v2` error links to
 * (`doc_url`); see `programmable-voice/nav.ts`.
 */

import type { ReactElement } from 'react';
import { useLocation } from 'react-router-dom';
import { PvDocsShell } from './programmable-voice/PvDocsShell';
import { pvDocsPageFor, type PvDocsPageId } from './programmable-voice/nav';
import { GuidePage } from './programmable-voice/GuidePage';
import { FlowsPage } from './programmable-voice/FlowsPage';
import { ApiPage } from './programmable-voice/ApiPage';
import { InstructionsPage } from './programmable-voice/InstructionsPage';
import { WebhooksPage } from './programmable-voice/WebhooksPage';
import { LimitsPage } from './programmable-voice/LimitsPage';
import { ErrorsPage } from './programmable-voice/ErrorsPage';
import { ReferencePage } from './programmable-voice/ReferencePage';

const PAGES: Record<PvDocsPageId, () => ReactElement> = {
  guide: GuidePage,
  flows: FlowsPage,
  api: ApiPage,
  instructions: InstructionsPage,
  webhooks: WebhooksPage,
  limits: LimitsPage,
  errors: ErrorsPage,
  reference: ReferencePage,
};

export function ProgrammableVoiceDocsPage() {
  const { pathname } = useLocation();
  const page = pvDocsPageFor(pathname);
  const Page = PAGES[page.id];
  return (
    <PvDocsShell page={page}>
      <Page />
    </PvDocsShell>
  );
}
