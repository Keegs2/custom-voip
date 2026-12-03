/**
 * DIDManagementTab — composition root for the DID self-serve tab: My Numbers
 * (assigned), Pending Requests, and Available Numbers, plus the request/release
 * confirmation modals. All inventory data + mutations come from
 * `useDidManagement`.
 */

import type { DashboardTab } from '../../types';
import { useDidManagement } from '../../hooks';
import { useAuth } from '../../../../contexts/useAuth';
import { MyNumbersSection } from './MyNumbersSection';
import { PendingRequestsSection } from './PendingRequestsSection';
import { AvailableNumbersSection } from './AvailableNumbersSection';
import { RequestModal, ReleaseModal } from './modals';

interface DIDManagementTabProps {
  customerId: number | undefined;
  /** False for a read-only account: numbers are listed, never requested/released. */
  canEdit: boolean;
  onSwitchTab: (tab: DashboardTab) => void;
}

export function DIDManagementTab({ customerId, canEdit, onSwitchTab }: DIDManagementTabProps) {
  // Customer-view aware: an admin previewing a customer gets the customer's
  // flow (a release REQUEST), not the admin unassign.
  const { isAdmin } = useAuth();
  const dm = useDidManagement(customerId, isAdmin);

  return (
    <>
      <RequestModal did={dm.requestTarget} onConfirm={dm.confirmRequest} onCancel={() => dm.setRequestTarget(null)} isPending={dm.requestPending} />
      <ReleaseModal immediate={isAdmin} did={dm.releaseTarget} onConfirm={dm.confirmRelease} onCancel={() => dm.setReleaseTarget(null)} isPending={dm.releasePending} />

      <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
        <MyNumbersSection
          items={dm.assignedItems}
          isLoading={dm.myLoading}
          isError={dm.myError}
          onRelease={canEdit ? dm.setReleaseTarget : undefined}
          onSwitchToNumbers={() => onSwitchTab('numbers')}
        />
        <PendingRequestsSection items={dm.pendingItems} />
        {/* Requesting a number is a write: not offered to a read-only account. */}
        {canEdit && (
          <AvailableNumbersSection
            items={dm.availItems}
            isLoading={dm.availLoading}
            isError={dm.availError}
            onRequest={dm.setRequestTarget}
            requestingDid={dm.requestingDid}
          />
        )}
      </div>
    </>
  );
}
