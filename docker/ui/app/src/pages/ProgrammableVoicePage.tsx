/**
 * Programmable Voice (`/programmable-voice`) — the product home: overview,
 * numbers, flows, calls (with the call page), recordings and developer tools.
 * Contract: docs/PV_FOUNDATION_CONTRACT.md K10.
 *
 * Everything is read from the public `/v2` API with the portal session
 * (`src/api/pv.ts`). A platform administrator first picks a customer; in
 * "View as Customer" the previewed customer is used.
 */
import { Navigate, Route, Routes } from 'react-router-dom';
import { Building2 } from 'lucide-react';
import { CallPage } from './programmable-voice/components/CallPage';
import { CallsTab } from './programmable-voice/components/CallsTab';
import { DevelopersTab } from './programmable-voice/components/DevelopersTab';
import { PvFrame } from './programmable-voice/components/Frame';
import { NumbersTab } from './programmable-voice/components/NumbersTab';
import { OverviewTab } from './programmable-voice/components/OverviewTab';
import { RecordingsTab } from './programmable-voice/components/RecordingsTab';
import { FlowsTab } from './programmable-voice/flows/FlowsTab';
import { PV_HOME, PvScopeContext, usePvScopeValue } from './programmable-voice/scope';

function NoCustomer({ canPick }: { canPick: boolean }) {
  return (
    <div className="pv-state">
      <div className="pv-state-icon" aria-hidden="true">
        <Building2 size={22} />
      </div>
      <h2 className="pv-state-title">{canPick ? 'Choose a customer' : 'No customer on this sign-in'}</h2>
      <p className="pv-state-body">
        {canPick
          ? 'Programmable Voice belongs to one customer at a time: their numbers, calls, keys and webhooks. Pick a customer at the top right to open theirs.'
          : 'This sign-in is not linked to a customer, so there is no Programmable Voice to show. Ask a platform administrator to check the account.'}
      </p>
    </div>
  );
}

export function ProgrammableVoicePage() {
  // ALL hooks unconditionally at the top (React #310).
  const { pickCustomer, ...scope } = usePvScopeValue();

  return (
    <PvScopeContext value={scope}>
      <PvFrame onPickCustomer={pickCustomer}>
        {scope.customerId === undefined ? (
          <NoCustomer canPick={scope.picksCustomer} />
        ) : (
          // Keyed by customer: filters, forms and open dialogs never carry over to another customer.
          <Routes key={scope.customerId}>
            <Route index element={<OverviewTab />} />
            <Route path="numbers" element={<NumbersTab />} />
            {/* The builder of one flow (`flows/:flowId`) is a full-screen route of its own in App.tsx. */}
            <Route path="flows" element={<FlowsTab />} />
            <Route path="calls" element={<CallsTab />} />
            <Route path="calls/:callSid" element={<CallPage />} />
            <Route path="recordings" element={<RecordingsTab />} />
            <Route path="developers" element={<DevelopersTab />} />
            <Route path="*" element={<Navigate to={PV_HOME} replace />} />
          </Routes>
        )}
      </PvFrame>
    </PvScopeContext>
  );
}
