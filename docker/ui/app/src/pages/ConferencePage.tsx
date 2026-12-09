/**
 * ConferencePage — full-screen conference management page (thin composition layer).
 *
 * Layout:  Sidebar | 320px left room rail | right detail panel — floating as
 * frosted-glass panels over the app-wide liquid-glass backdrop.
 *
 * This is a FULL-SCREEN route OUTSIDE AppLayout (it renders its own Sidebar +
 * SoftphoneWidget), so — per docs/FRONTEND_GLASS_REFACTOR.md §4 — it mounts its
 * own <GlassBackground/> (AppLayout's instance is not present here).
 *
 * Architecture (see docs/FRONTEND_GLASS_REFACTOR.md):
 *   ConferencePage.tsx  → composition + top-level state ONLY (this file)
 *   conference/hooks.ts → data loading, polling, mutations, detail-panel logic
 *   conference/styles.ts→ centralised CSSProperties / builders (blue glass)
 *   conference/components/ → dumb presentational pieces
 *   conference/types.ts → local types
 *
 * React #310: every hook sits unconditionally at the top, before any return.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { Sidebar } from '../components/layout/Sidebar';
import { SoftphoneWidget } from '../components/softphone/SoftphoneWidget';
import { ConferenceRoom } from '../components/conference/ConferenceRoom';
import { GlassBackground } from '../components/glass/GlassBackground';
import { GLASS } from '../components/glass/glass';
import { useSoftphone } from '../contexts/useSoftphone';
import { createConference, getConference } from '../api/conference';
import { Modal } from '../components/ui/Modal';
import { Button } from '../components/ui/Button';
import { FormField } from '../components/ui/FormField';
import type { Conference, CreateConferencePayload } from '../types/conference';
import { useConferenceData } from './conference/hooks';
import { CONFERENCE_KEYFRAMES } from './conference/styles';
import { conferenceHasPin, dialCodeFor } from './conference/helpers';
import { RoomSidebar } from './conference/components/RoomSidebar';
import { DetailPanel } from './conference/components/DetailPanel';
import { EmptyDetail } from './conference/components/EmptyDetail';
import { CreateRoomModal } from './conference/components/CreateRoomModal';

export function ConferencePage() {
  // ── ALL hooks first (React #310) ──────────────────────────────────────────
  const { makeCall, activeCall } = useSoftphone();
  const {
    conferences,
    selectedId,
    setSelectedId,
    activeConference,
    isLoading,
    allSchedules,
    reload,
    addConference,
    removeConference,
  } = useConferenceData();

  const [showConferenceOverlay, setShowConferenceOverlay] = useState(false);
  const [isStartingNow, setIsStartingNow] = useState(false);
  const [showCreateModal, setShowCreateModal] = useState(false);
  /**
   * The id of the call THIS page's Join started (null = not joined). The
   * room view is "joined" only for that call — never for whatever call
   * happens to be active (an ordinary call must not open the room, and the
   * room must not stay open on a different call).
   */
  const [joinedCallId, setJoinedCallId] = useState<string | null>(null);

  /*
   * Guard against makeCall firing more than once per join action. A ref (not
   * state) so the flag is readable/writable synchronously within one event-loop
   * tick. Cleared when the join fails or the conference call ends.
   */
  const joiningRef = useRef(false);

  /*
   * PIN entry for a PIN-protected room. The media server refuses `*88<room>`
   * without the PIN (`*88<room>*<pin>`). The creator, moderators and admins
   * are sent the PIN by the API and never see this dialog; everyone else is
   * told only that a PIN exists and types it here. Never stored.
   */
  const [pinPromptOpen, setPinPromptOpen] = useState(false);
  const [pinInput, setPinInput] = useState('');

  // The conference call ended (or was replaced): leave the room view.
  useEffect(() => {
    if (joinedCallId === null) return;
    if (activeCall?.id === joinedCallId) return;
    joiningRef.current = false;
    // Deferred so no state is set synchronously in the effect body
    // (react-hooks/set-state-in-effect).
    const t = setTimeout(() => {
      setJoinedCallId(null);
      setShowConferenceOverlay(false);
    }, 0);
    return () => clearTimeout(t);
  }, [activeCall, joinedCallId]);

  /** Open the ConferenceRoom lobby for a room (makeCall fires later, in the lobby). */
  const openLobby = useCallback(
    (conf: Conference) => {
      setSelectedId(conf.id);
      setShowConferenceOverlay(true);
    },
    [setSelectedId],
  );

  /** Place the call into the room, with the PIN when the room has one. */
  const placeConferenceCall = useCallback(
    async (conf: Conference, pin: string | null) => {
      // makeCall never rejects; null = the call could not start (it has
      // already told the user why). Roll the join back: release the guard and
      // close the lobby, so "Join" works again instead of spinning forever.
      const dial = pin ? `${dialCodeFor(conf.room_number)}*${pin}` : dialCodeFor(conf.room_number);
      // `meeting`: the softphone keeps the room's mixed audio independent of
      // its composited video (lib/verto.ts, separateVideoSync).
      const callId = await makeCall(dial, { video: conf.video_enabled, meeting: true });
      if (callId === null) {
        joiningRef.current = false;
        setShowConferenceOverlay(false);
        return;
      }
      setJoinedCallId(callId);
    },
    [makeCall],
  );

  /** Dial into the selected room — guarded against duplicate makeCall. */
  const dialConference = useCallback(async () => {
    if (!activeConference || joiningRef.current) return;
    joiningRef.current = true;
    // Ask the API what this viewer may know about the room's PINs. A failed
    // lookup falls back to the list row, which carries the same fields.
    let detail: Conference = activeConference;
    try {
      detail = await getConference(activeConference.id);
    } catch {
      /* keep the list row */
    }
    const knownPin = (detail.moderator_pin || detail.pin || '').trim();
    if (knownPin) {
      await placeConferenceCall(activeConference, knownPin);
    } else if (conferenceHasPin(detail)) {
      setPinInput('');
      setPinPromptOpen(true); // the guard stays held until the dialog resolves
    } else {
      await placeConferenceCall(activeConference, null);
    }
  }, [activeConference, placeConferenceCall]);

  const cancelPinPrompt = useCallback(() => {
    setPinPromptOpen(false);
    setPinInput('');
    joiningRef.current = false;
  }, []);

  const submitPinPrompt = useCallback(() => {
    const pin = pinInput.trim();
    if (!activeConference || !/^\d{1,10}$/.test(pin)) return;
    setPinPromptOpen(false);
    setPinInput('');
    void placeConferenceCall(activeConference, pin);
  }, [activeConference, pinInput, placeConferenceCall]);

  /** Start Meeting Now: join the first room, or auto-create one then join it. */
  const handleStartNow = useCallback(() => {
    if (isLoading || isStartingNow) return;
    const firstConf = conferences[0] ?? null;
    if (firstConf) {
      openLobby(firstConf);
      return;
    }
    void (async () => {
      setIsStartingNow(true);
      try {
        const payload: CreateConferencePayload = {
          name: 'Quick Meeting',
          max_members: 25,
          video_enabled: true,
          recording_enabled: false,
          pin: null,
          moderator_pin: null,
        };
        const newRoom = await createConference(payload);
        addConference(newRoom);
        openLobby(newRoom);
      } catch {
        // Silently ignore — user can use the Create Room modal instead.
      } finally {
        setIsStartingNow(false);
      }
    })();
  }, [isLoading, isStartingNow, conferences, openLobby, addConference]);

  const handleCreated = useCallback(
    (conf: Conference) => {
      addConference(conf);
      setShowCreateModal(false);
    },
    [addConference],
  );

  return (
    <div className="min-h-screen" style={{ position: 'relative', minHeight: '100vh', background: GLASS.bg }}>
      <style>{CONFERENCE_KEYFRAMES}</style>

      {/* Ambient liquid-glass backdrop (this route is outside AppLayout). */}
      <GlassBackground />

      {/* Fixed sidebar (keeps its own per-product accent — do not recolour). */}
      <Sidebar />

      {/* Main shell — fills the space to the right of the fixed 240px sidebar.
          The offset applies ONLY at md+ (`sidebar-offset`): below md the Sidebar is
          off-canvas behind the hamburger topbar, so an unconditional margin
          would leave a 240px dead gutter on phones/tablets. */}
      <div
        className="sidebar-offset"
        style={{
          position: 'relative',
          zIndex: 1,
          height: '100vh',
          display: 'flex',
          gap: 16,
          padding: 16,
          boxSizing: 'border-box',
          overflow: 'hidden',
        }}
      >
        <RoomSidebar
          isLoading={isLoading}
          isStartingNow={isStartingNow}
          allSchedules={allSchedules}
          conferences={conferences}
          selectedId={selectedId}
          onStartNow={handleStartNow}
          onSelectRoom={setSelectedId}
        />

        {activeConference ? (
          <DetailPanel
            key={activeConference.id}
            conf={activeConference}
            onJoin={openLobby}
            onRefresh={reload}
            onDelete={removeConference}
          />
        ) : (
          <EmptyDetail />
        )}
      </div>

      <Modal
        open={pinPromptOpen}
        onClose={cancelPinPrompt}
        title="Meeting PIN"
        maxWidth="max-w-sm"
        footer={
          <>
            <Button variant="ghost" onClick={cancelPinPrompt}>Cancel</Button>
            <Button onClick={submitPinPrompt} disabled={!/^\d{1,10}$/.test(pinInput.trim())}>Join</Button>
          </>
        }
      >
        <form
          onSubmit={(e) => { e.preventDefault(); submitPinPrompt(); }}
        >
          <FormField
            label="PIN"
            type="password"
            inputMode="numeric"
            autoComplete="off"
            autoFocus
            value={pinInput}
            onChange={(e) => setPinInput(e.target.value.replace(/\D/g, '').slice(0, 10))}
            hint="This room is protected. Enter the PIN you were given."
          />
        </form>
      </Modal>

      {/* Softphone overlay. Not while this user is IN the meeting: the room
          fills the window and has its own microphone and Leave controls, the
          floating widget would sit on top of the video, and the softphone
          takes one call at a time (a second caller hears busy), so there is
          nothing for the widget to offer until the meeting call ends. It
          stays during the lobby, where an incoming call can still be taken. */}
      {!(joinedCallId !== null && activeCall?.id === joinedCallId) && <SoftphoneWidget />}

      {/* Conference room full-screen overlay (includes the lobby pre-join screen) */}
      {showConferenceOverlay && activeConference && (
        <ConferenceRoom
          conferenceId={activeConference.id}
          joinedCallId={joinedCallId}
          conferenceName={activeConference.name}
          onJoin={() => void dialConference()}
          onCancel={() => { joiningRef.current = false; setShowConferenceOverlay(false); }}
        />
      )}

      {/* Create room modal (state preserved for parity with the prior page) */}
      {showCreateModal && (
        <CreateRoomModal onClose={() => setShowCreateModal(false)} onCreate={handleCreated} />
      )}
    </div>
  );
}
