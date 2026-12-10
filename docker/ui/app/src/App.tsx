import { lazy, Suspense } from 'react';
import { BrowserRouter, Routes, Route, Navigate, Outlet, useParams } from 'react-router-dom';
import { AuthProvider } from './contexts/AuthContext';
import { SoftphoneProvider } from './contexts/SoftphoneContext';
import { ChatProvider } from './contexts/ChatContext';
import { BuildVersionGuard } from './components/system/BuildVersionGuard';
import { RequireAuth } from './components/auth/RequireAuth';
import { RequireAdmin } from './components/auth/RequireAdmin';
import { RequireProduct } from './components/auth/RequireProduct';
import {
  billingEntitled,
  botsEntitled,
  callQualityEntitled,
  payphoneEntitled,
  programmableVoiceEntitled,
  rcfEntitled,
  trunksEntitled,
  ucaasEntitled,
  voicemailEntitled,
} from './components/auth/entitlements';
import { RouteErrorBoundary } from './components/errors/RouteErrorBoundary';
import { Spinner } from './components/ui/Spinner';
import { AppLayout } from './components/layout/AppLayout';
import { DashboardPage } from './pages/DashboardPage';
import { RcfPage } from './pages/RcfPage';
import { TrunksPage } from './pages/TrunksPage';
// Public documentation — the /docs hub + one guide per product. These are
// static content surfaces (no auth-gated API calls), so they live OUTSIDE
// RequireAuth (inside AppLayout) exactly like the public `/` Dashboard, letting
// a logged-out prospect read every guide before creating an account.
import { DocsHubPage } from './pages/docs/DocsHubPage';
import { RcfDocsPage } from './pages/docs/RcfDocsPage';
import { ProgrammableVoiceDocsPage } from './pages/docs/ProgrammableVoiceDocsPage';
import { SipTrunkingDocsPage } from './pages/docs/SipTrunkingDocsPage';
import { UnifiedCommsDocsPage } from './pages/docs/UnifiedCommsDocsPage';
import { BuildABotDocsPage } from './pages/docs/BuildABotDocsPage';
import { TollFreeDocsPage } from './pages/docs/TollFreeDocsPage';
import { BillingDocsPage } from './pages/docs/BillingDocsPage';
import { PlatformDocsPage } from './pages/docs/PlatformDocsPage';
import { TroubleshootingPage } from './pages/TroubleshootingPage';
import { AdminPage } from './pages/admin/AdminPage';
import { PlatformManagementPage } from './pages/admin/PlatformManagementPage';
import { CustomersAdminPage } from './pages/admin/CustomersAdminPage';
import { CustomerAccountPage } from './pages/admin/CustomerAccountPage';
import { CdrsAdminPage } from './pages/admin/CdrsAdminPage';
import { RatesAdminPage } from './pages/admin/RatesAdminPage';
import { TiersAdminPage } from './pages/admin/TiersAdminPage';
import { CarriersAdminPage } from './pages/admin/CarriersAdminPage';
import { SippAdminPage } from './pages/admin/SippAdminPage';
// Leapfrog wave — toll-free/RespOrg and least-cost outbound. Both are admin
// platform surfaces (RequireAdmin via the Platform shell). The older AI Voice
// Agents admin page was retired: Build-a-Bot (/bots) replaces it.
import { TollFreeAdminPage } from './pages/admin/TollFreeAdminPage';
import { LcoAdminPage } from './pages/admin/LcoAdminPage';
// Homer moved to standalone Troubleshooting page
import { TrunksAdminPage } from './pages/admin/TrunksAdminPage';
import { DIDSearchPage } from './pages/admin/DIDSearchPage';
import { UserDetailPage } from './pages/admin/UserDetailPage';
import { OnboardingAdminPage } from './pages/admin/OnboardingAdminPage';
import { CallQualityPage } from './pages/CallQualityPage';
import { AccountPage } from './pages/AccountPage';
// Payments demo — exec-facing monetary-system demo (docs/PAYMENTS_SYSTEM_DESIGN.md
// §9). Customer Billing & Payments page (any authenticated customer + admin), plus
// two admin surfaces: the Exec Demo Control Panel and the Revenue/Compliance
// dashboard (both RequireAdmin).
import { PaymentsPage } from './pages/payments/PaymentsPage';
import { PaymentsDemoControlPage } from './pages/admin/payments-demo/PaymentsDemoControlPage';
import { PaymentsDashboardPage } from './pages/admin/payments-demo/PaymentsDashboardPage';
// UCaaS communications pages — gated by RequireProduct(ucaasEntitled), the same
// predicate the Sidebar nav uses.
import { CommunicationsPage } from './pages/CommunicationsPage';
import { ChatPage } from './pages/ChatPage';
import { ConferencePage } from './pages/ConferencePage';
import { CalendarPage } from './pages/CalendarPage';
import { DocumentsPage } from './pages/DocumentsPage';
import { VoicemailPage } from './pages/VoicemailPage';
// Phase 8 — net-new media/control surfaces. UCaaS ops (live calls, recordings,
// queues, media streams, live conferences) are gated by ucaasEntitled; the
// programmable-voice config page by programmableVoiceEntitled (api/hybrid).
import { RecordingsPage } from './pages/RecordingsPage';
import { LiveCallsPage } from './pages/LiveCallsPage';
import { MediaStreamsPage } from './pages/MediaStreamsPage';
import { LiveConferencesPage } from './pages/LiveConferencesPage';
import { QueuesPage } from './pages/QueuesPage';
import { ProgrammableVoicePage } from './pages/ProgrammableVoicePage';
// Build-a-Bot — the customer's own voice bots (guided molds + developer mode).
import { BotsHomePage } from './pages/bots/BotsHomePage';
import { BotBuilderPage } from './pages/bots/BotBuilderPage';
import { BotDetailPage } from './pages/bots/BotDetailPage';
// Payphone — the pay-per-call payments demo (platform administrators only).
import { PayphonePage } from './pages/payphone/PayphonePage';

// The two canvas builders are loaded only when one is opened, so nobody who
// never opens a builder downloads the canvas library.
const CallFlowBuilderPage = lazy(() =>
  import('./pages/CallFlowBuilderPage').then((module) => ({ default: module.CallFlowBuilderPage })),
);
const PvFlowBuilderPage = lazy(() => import('./pages/programmable-voice/flows/FlowBuilderPage'));

/** What a lazily loaded full-screen page shows while its code arrives. */
function PageLoading() {
  return (
    <div
      role="status"
      style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', background: 'var(--t-canvas)' }}
    >
      <Spinner />
      <span className="sr-only">Loading…</span>
    </div>
  );
}

/** Redirects /admin/user/:userId → /admin/customers/users/:userId */
function UserDetailRedirect() {
  const { userId } = useParams<{ userId: string }>();
  return <Navigate to={`/admin/customers/users/${userId}`} replace />;
}

export function App() {
  return (
    <BrowserRouter>
      {/* AuthProvider is inside BrowserRouter so it can call useNavigate */}
      <AuthProvider>
        {/* SoftphoneProvider is inside AuthProvider so it can read auth state.
            It does NOTHING (no fetch, no socket, no microphone prompt) unless
            the signed-in account is UCaaS-entitled — see entitlements.ts. */}
        <SoftphoneProvider>
        {/* ChatProvider is inside SoftphoneProvider — both depend on auth, and
            it is equally inert for an account without UCaaS. */}
        <ChatProvider>
        {/* Reloads (or offers to reload) a tab that is behind the deployed build. */}
        <BuildVersionGuard />
        <Routes>
          {/* Redirect old /login bookmarks to the homepage */}
          <Route path="login" element={<Navigate to="/" replace />} />

          {/* Routes inside the sidebar layout */}
          <Route element={<AppLayout />}>
            {/* Public — homepage is visible without authentication */}
            <Route index element={<DashboardPage />} />

            {/* Public documentation — the /docs hub + one guide per product.
                These are static content (no auth-gated API calls), so they live
                OUTSIDE RequireAuth (but inside AppLayout for the chrome), exactly
                like the public `/` Dashboard. A logged-out prospect can browse
                every guide before signing up. Product-access gating elsewhere is
                unaffected — docs are content only. */}
            <Route path="docs"                        element={<DocsHubPage />} />
            <Route path="docs/rcf"                    element={<RcfDocsPage />} />
            <Route path="docs/programmable-voice/*"   element={<ProgrammableVoiceDocsPage />} />
            <Route path="docs/sip-trunking"           element={<SipTrunkingDocsPage />} />
            <Route path="docs/unified-communications" element={<UnifiedCommsDocsPage />} />
            <Route path="docs/build-a-bot"            element={<BuildABotDocsPage />} />
            <Route path="docs/toll-free"              element={<TollFreeDocsPage />} />
            <Route path="docs/billing"                element={<BillingDocsPage />} />
            <Route path="docs/platform"               element={<PlatformDocsPage />} />
            {/* Redirects — old docs paths keep working. /docs/api → Programmable
                Voice (the API DIDs product merged into it); /documentation →
                the hub; /docs/integration → Programmable Voice. */}
            <Route path="documentation"     element={<Navigate to="/docs" replace />} />
            <Route path="docs/api"          element={<Navigate to="/docs/programmable-voice" replace />} />
            <Route path="docs/integration"  element={<Navigate to="/docs/programmable-voice" replace />} />
            {/* The AI Voice Agents guide was replaced by Build-a-Bot. */}
            <Route path="docs/ai-agents"    element={<Navigate to="/docs/build-a-bot" replace />} />

            {/* Protected — all other routes require authentication.

                PRODUCT GUARDS: every product page sits under a
                <RequireProduct entitled={…}> layout route whose predicate is
                the one the Sidebar uses for that product's nav item
                (components/auth/entitlements.ts) and mirrors the server's own
                gate (403 product_not_enabled). A URL typed by hand opens only
                what the nav offers; anything else lands on the dashboard. */}
            <Route element={<RequireAuth />}>
              <Route element={<RequireProduct entitled={rcfEntitled}><Outlet /></RequireProduct>}>
                <Route path="rcf" element={<RcfPage />} />
              </Route>

              <Route element={<RequireProduct entitled={trunksEntitled}><Outlet /></RequireProduct>}>
                <Route path="trunks" element={<TrunksPage />} />
              </Route>

              {/* API DIDs merged into Programmable Voice — the API numbers ARE the
                  programmable numbers. Old /api-dids links/bookmarks redirect
                  (the target is guarded below). */}
              <Route path="api-dids" element={<Navigate to="/programmable-voice" replace />} />
              <Route element={<RequireProduct entitled={programmableVoiceEntitled}><Outlet /></RequireProduct>}>
                <Route path="programmable-voice/*" element={<ProgrammableVoicePage />} />
              </Route>

              {/* Build-a-Bot — guarded by botsEntitled (customers.bots_enabled,
                  admins exempt), the predicate the Sidebar uses. The pages also
                  read GET /bots/status and explain a switched-off product. */}
              <Route element={<RequireProduct entitled={botsEntitled}><Outlet /></RequireProduct>}>
                <Route path="bots"          element={<BotsHomePage />} />
                <Route path="bots/new"      element={<BotBuilderPage />} />
                <Route path="bots/:botId/edit" element={<BotBuilderPage />} />
                <Route path="bots/:botId"   element={<BotDetailPage />} />
                {/* The path collection emails link to (B8): the bot page with
                    that conversation open on the Conversations tab. */}
                <Route path="bots/:botId/conversations/:conversationId" element={<BotDetailPage />} />
              </Route>

              {/* Payphone — platform administrators only (payphoneEntitled, the
                  predicate the Sidebar uses; the server's routes are admin-only). */}
              <Route element={<RequireProduct entitled={payphoneEntitled}><Outlet /></RequireProduct>}>
                <Route path="payphone" element={<PayphonePage />} />
              </Route>

              {/* Call Quality — the customer's own call records (the API scopes
                  and redacts them), plus the platform-wide view for admins. */}
              <Route element={<RequireProduct entitled={callQualityEntitled}><Outlet /></RequireProduct>}>
                <Route path="call-quality" element={<CallQualityPage />} />
              </Route>

              {/* Billing & Payments — every customer account and admins. The
                  page reads GET /payments/status and shows its mutation
                  controls only when the server says this account may use the
                  simulated payments (demo). */}
              <Route element={<RequireProduct entitled={billingEntitled}><Outlet /></RequireProduct>}>
                <Route path="billing" element={<PaymentsPage />} />
              </Route>

              {/* The user's own profile — any signed-in account. */}
              <Route path="account" element={<AccountPage />} />

              {/* UCaaS pages that live INSIDE AppLayout's content column (they
                  do not render their own Sidebar). NOTE: the full-screen UCaaS
                  pages that render their OWN Sidebar + SoftphoneWidget (chat,
                  conference, documents, voicemail) are routed OUTSIDE AppLayout
                  below — putting them here double-wraps them. */}
              <Route element={<RequireProduct entitled={ucaasEntitled}><Outlet /></RequireProduct>}>
                <Route path="communications"    element={<CommunicationsPage />} />
                <Route path="calendar"          element={<CalendarPage />} />
                <Route path="live-calls"        element={<LiveCallsPage />} />
                <Route path="recordings"        element={<RecordingsPage />} />
                <Route path="queues"            element={<QueuesPage />} />
                <Route path="media-streams"     element={<MediaStreamsPage />} />
                <Route path="conferences/live"  element={<LiveConferencesPage />} />
              </Route>

              {/* Redirects from old standalone paths to their new tab locations */}
              <Route path="admin/did-search" element={<Navigate to="/admin/platform/dids" replace />} />
              <Route path="admin/user" element={<Navigate to="/admin/customers/users" replace />} />
              <Route
                path="admin/user/:userId"
                element={<UserDetailRedirect />}
              />

              {/* Customer Management — nested under AdminPage tab shell */}
              <Route
                path="admin"
                element={
                  <RequireAdmin>
                    <AdminPage />
                  </RequireAdmin>
                }
              >
                <Route index                              element={<Navigate to="customers" replace />} />
                <Route path="onboarding"                  element={<OnboardingAdminPage />} />
                <Route path="customers"                   element={<CustomersAdminPage />} />
                <Route path="customers/:customerId"       element={<CustomerAccountPage />} />
                <Route path="trunks"                      element={<TrunksAdminPage />} />
                <Route path="customers/users"             element={<UserDetailPage />} />
                <Route path="customers/users/:userId"     element={<UserDetailPage />} />
              </Route>

              {/* Platform Management — nested under PlatformManagementPage tab shell */}
              <Route
                path="admin/platform"
                element={
                  <RequireAdmin>
                    <PlatformManagementPage />
                  </RequireAdmin>
                }
              >
                <Route index            element={<Navigate to="carriers" replace />} />
                <Route path="carriers"  element={<CarriersAdminPage />} />
                <Route path="cdrs"      element={<CdrsAdminPage />} />
                <Route path="rates"     element={<RatesAdminPage />} />
                <Route path="tiers"     element={<TiersAdminPage />} />
                <Route path="sipp"      element={<SippAdminPage />} />
                <Route path="dids"      element={<DIDSearchPage />} />
                {/* Leapfrog wave — admin-only (inherits RequireAdmin from this shell).
                    The retired AI Voice Agents tab now points at Build-a-Bot. */}
                <Route path="ai-agents" element={<Navigate to="/bots" replace />} />
                <Route path="toll-free" element={<TollFreeAdminPage />} />
                <Route path="lco"       element={<LcoAdminPage />} />
              </Route>

              {/* Payments demo — admin surfaces. The Exec Demo Control Panel and
                  the Revenue/Compliance dashboard. Each is individually
                  RequireAdmin-wrapped (they are prominent nav items, not tabs of
                  an existing shell). /admin/payments redirects to the dashboard. */}
              <Route path="admin/payments" element={<Navigate to="/admin/payments/dashboard" replace />} />
              <Route
                path="admin/payments/control"
                element={
                  <RequireAdmin>
                    <PaymentsDemoControlPage />
                  </RequireAdmin>
                }
              />
              <Route
                path="admin/payments/dashboard"
                element={
                  <RequireAdmin>
                    <PaymentsDashboardPage />
                  </RequireAdmin>
                }
              />
            </Route>
          </Route>

          {/* Full-screen pages — outside AppLayout (no max-width/padding).
              Each full-screen page is wrapped in RouteErrorBoundary AFTER its
              guards: a render crash shows the recoverable fallback instead of
              white-screening the SPA (guards themselves are tiny and inert). */}
          {/* Troubleshooting (SIP traces) is ADMIN ONLY: the trace search API
              is admin-only, so nobody else could load anything here. */}
          <Route
            path="troubleshooting"
            element={
              <RequireAuth>
                <RequireAdmin>
                  <RouteErrorBoundary>
                    <TroubleshootingPage />
                  </RouteErrorBoundary>
                </RequireAdmin>
              </RequireAuth>
            }
          />

          {/* Universal Call Flow Builder — full-screen, outside AppLayout so the
              node graph fills the whole viewport (renders its own Sidebar). The
              legacy /ivr drag-and-drop builder was retired. Admin-gated:
              RequireAuth → RequireAdmin (RequireAdmin must sit inside RequireAuth). */}
          <Route
            path="flows"
            element={
              <RequireAuth>
                <RequireAdmin>
                  <RouteErrorBoundary>
                    <Suspense fallback={<PageLoading />}>
                      <CallFlowBuilderPage />
                    </Suspense>
                  </RouteErrorBoundary>
                </RequireAdmin>
              </RequireAuth>
            }
          />

          {/* Programmable Voice flow builder — full-screen for the same reason,
              and lazy. Same gate as the product home (the more specific path
              wins over `programmable-voice/*` inside AppLayout). */}
          <Route
            path="programmable-voice/flows/:flowId"
            element={
              <RequireAuth>
                <RequireProduct entitled={programmableVoiceEntitled}>
                  <RouteErrorBoundary>
                    <Suspense fallback={<PageLoading />}>
                      <PvFlowBuilderPage />
                    </Suspense>
                  </RouteErrorBoundary>
                </RequireProduct>
              </RequireAuth>
            }
          />

          {/* Full-screen UCaaS pages — each renders its OWN Sidebar +
              SoftphoneWidget, so they live OUTSIDE AppLayout to avoid a second
              sidebar and AppLayout's content box. Gating is the same as inside
              AppLayout: RequireAuth (layout route) → RequireProduct. The
              RouteErrorBoundary (which renders the Outlet) sits INSIDE the
              guard so a page crash degrades to the in-place fallback. */}
          <Route element={<RequireAuth />}>
            <Route
              element={
                <RequireProduct entitled={ucaasEntitled}>
                  <RouteErrorBoundary />
                </RequireProduct>
              }
            >
              <Route path="chat"        element={<ChatPage />} />
              <Route path="conference"  element={<ConferencePage />} />
              <Route path="documents"   element={<DocumentsPage />} />
            </Route>

            {/* Voicemail — the standalone Visual Voicemail product, on its own
                entitlement (voicemail_enabled, or UCaaS), NOT ucaasEntitled:
                a voicemail-only customer carries only that flag. */}
            <Route
              element={
                <RequireProduct entitled={voicemailEntitled}>
                  <RouteErrorBoundary />
                </RequireProduct>
              }
            >
              <Route path="voicemail" element={<VoicemailPage />} />
            </Route>
          </Route>

          {/* Catch-all redirect to home */}
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
        </ChatProvider>
        </SoftphoneProvider>
      </AuthProvider>
    </BrowserRouter>
  );
}
