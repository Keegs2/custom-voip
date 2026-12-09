#!/bin/sh
# FreeSWITCH container entrypoint.
#
# Responsibilities (host/runtime config encoded in the repo, never run by hand):
#   1. GCE hairpin-NAT loopback fix  — add the public IP to lo.
#   2. Required secrets              — refuse to start without ESL_PASSWORD and
#                                       INGEST_SHARED_SECRET (no defaults).
#   3. Shared media spool wiring      — voicemail + recordings land on the
#                                       /media/spool volume the API uploads from.
#   (4 TTS defaults, 5 E911 floor, 6 optional media hairpin,
#    7 the Build-a-Bot gate — default off, 8 meeting name banners; see each
#    step below.)
# Then exec the FreeSWITCH binary with the CMD args.
#
# This script IS the image ENTRYPOINT (see Dockerfile). It must `exec` FS as PID 1
# so signals/healthchecks work.
set -e

# -----------------------------------------------------------------------------
# 1. GCE hairpin NAT — add the advertised public IP to the loopback interface.
# Without this, packets FS sends to its OWN public IP (e.g. ACK/BYE to Kamailio's
# Record-Route address) are dropped by GCE's fabric instead of delivered locally.
# Requires NET_ADMIN. No-op when EXTERNAL_SIP_IP is unset/loopback (local dev).
# -----------------------------------------------------------------------------
PUBLIC_IP="${EXTERNAL_SIP_IP:-}"
if [ -n "${PUBLIC_IP}" ] && [ "${PUBLIC_IP}" != "auto-nat" ] && [ "${PUBLIC_IP}" != "127.0.0.1" ]; then
  if ip addr show | grep -q "${PUBLIC_IP}"; then
    echo "entrypoint: public IP ${PUBLIC_IP} already on an interface"
  else
    echo "entrypoint: adding ${PUBLIC_IP}/32 to loopback (GCE hairpin NAT fix)"
    ip addr add "${PUBLIC_IP}/32" dev lo 2>/dev/null || true
  fi
fi

# -----------------------------------------------------------------------------
# 2. Required secrets — fail closed. No secret has a default anywhere.
#    (ESL_PASSWORD, INGEST_SHARED_SECRET, DB_PASS.)
#
# ESL_PASSWORD: event_socket.conf.xml reads the esl_password global, which
# freeswitch.xml sets from this variable when the configuration is parsed. The
# Event Socket gives full control of FreeSWITCH (including originating calls to
# the carrier), so FreeSWITCH does not start without a password, with an empty
# one, or with the well-known public default.
#
# INGEST_SHARED_SECRET (contracts C1/C2): the shared secret FreeSWITCH presents
# to the API — as the HTTP Basic password of the directory fetch (mod_xml_curl)
# and as X-Ingest-Secret on recording / voicemail / CDR / hosted-flow requests.
# It must be at least 32 characters; the API answers 503 to anything shorter,
# which would silently break softphone sign-in and uploads, so refuse here.
# -----------------------------------------------------------------------------
if [ -z "${ESL_PASSWORD:-}" ]; then
  echo "entrypoint: FATAL — ESL_PASSWORD is not set. Set ESL_PASSWORD in .env" >&2
  echo "entrypoint:         (it must equal the API's FREESWITCH_ESL_PASSWORD)." >&2
  exit 1
fi
if [ "${ESL_PASSWORD}" = "ClueCon" ]; then
  echo "entrypoint: FATAL — ESL_PASSWORD is the well-known public default 'ClueCon'." >&2
  echo "entrypoint:         Set a strong ESL_PASSWORD in .env (must match the API)." >&2
  exit 1
fi
# Make sure the value FS templates from is exactly what we validated.
export ESL_PASSWORD

if [ -z "${INGEST_SHARED_SECRET:-}" ]; then
  echo "entrypoint: FATAL — INGEST_SHARED_SECRET is not set. Set it in .env" >&2
  echo "entrypoint:         (same value as the API; at least 32 characters)." >&2
  exit 1
fi
if [ "${#INGEST_SHARED_SECRET}" -lt 32 ]; then
  echo "entrypoint: FATAL — INGEST_SHARED_SECRET is shorter than 32 characters" >&2
  echo "entrypoint:         (${#INGEST_SHARED_SECRET}). Generate one with: openssl rand -hex 32" >&2
  exit 1
fi
# DB_PASS: the password of the read-only `freeswitch` database role. Without
# it no number can be looked up and every call is rejected, so refuse to start
# rather than run a switch that cannot route. There is no default password.
if [ -z "${DB_PASS:-}" ]; then
  echo "entrypoint: FATAL — DB_PASS is not set (password of the freeswitch database role)." >&2
  exit 1
fi

# The ingest secret is read by the configuration through a shell `echo` and
# placed in an XML attribute and a "user:password" pair. Restrict it to
# characters that survive that unchanged, rather than discover a mangled secret
# (and refused softphone sign-ins) at run time.
case "${INGEST_SHARED_SECRET}" in
  *[!A-Za-z0-9._~+=@%/-]*)
    echo "entrypoint: FATAL — INGEST_SHARED_SECRET contains a character outside" >&2
    echo "entrypoint:         A-Z a-z 0-9 . _ ~ + = @ % / -   Use a hex or URL-safe" >&2
    echo "entrypoint:         value (openssl rand -hex 32), the same on the API." >&2
    exit 1 ;;
esac
export INGEST_SHARED_SECRET

# -----------------------------------------------------------------------------
# 3. Shared media spool (Phase 4 — HA storage handoff).
# The /media/spool volume is shared with the API container, which uploads
# voicemail + recordings from it to object storage. FreeSWITCH WRITES there:
#   - mod_voicemail storage-dir  -> /media/spool/voicemail   (voicemail.conf.xml)
#   - $${recordings_dir}         -> /media/spool/recordings  (freeswitch.xml)
# Some code paths (handlers/ucaas.lua self-recorded voicemail, legacy recording
# callers) still write the in-image paths /var/lib/freeswitch/{voicemail,
# recordings}; symlink those onto the spool so EVERY artifact lands on the
# shared volume the API reads. (ucaas.lua keeps its /var/lib path — pinned by a
# characterization test — and the symlink makes it physically resolve to spool.)
# -----------------------------------------------------------------------------
mkdir -p /media/spool/voicemail /media/spool/recordings 2>/dev/null || true
for sub in voicemail recordings; do
  legacy="/var/lib/freeswitch/${sub}"
  target="/media/spool/${sub}"
  if [ ! -L "${legacy}" ]; then
    # Remove the empty image dir (ignore if non-empty / busy) then symlink.
    rm -rf "${legacy}" 2>/dev/null || true
    ln -sfn "${target}" "${legacy}" 2>/dev/null \
      && echo "entrypoint: ${legacy} -> ${target} (shared media spool)" \
      || echo "entrypoint: WARN — could not symlink ${legacy} -> ${target}"
  fi
done

# -----------------------------------------------------------------------------
# 4. TTS engine default (Phase 7).
# The <Say> verb (handlers/api_voice.lua) reads the TTS_ENGINE env var. Piper
# (neural, offline) via mod_tts_commandline is the default; export it here when
# unset so (a) the value is visible in `env`, and (b) the freeswitch.xml
# `$${tts_engine}` exec-set global resolves to the SAME value the Lua hook uses.
# Set TTS_ENGINE=flite (and optionally TTS_DEFAULT_VOICE) to fall back to flite.
# -----------------------------------------------------------------------------
export TTS_ENGINE="${TTS_ENGINE:-tts_commandline}"
export TTS_DEFAULT_VOICE="${TTS_DEFAULT_VOICE:-slt}"
echo "entrypoint: TTS_ENGINE=${TTS_ENGINE} TTS_DEFAULT_VOICE=${TTS_DEFAULT_VOICE}"

# -----------------------------------------------------------------------------
# 5. E911 provisioning floor (LIFE SAFETY — H-2 / H-3).
# scripts/emergency.lua presents EMERGENCY_DEFAULT_CALLBACK as the SIP From on a
# 911 leg when a line has no per-line / DB-assigned DID, and attaches
# EMERGENCY_DEFAULT_LOCATION as the dispatchable location (RAY BAUM's Act) when a
# line has no per-line location. Bandwidth E911 REJECTS a 911 INVITE whose From is
# not a real account DID, and an empty dispatchable location is a RAY BAUM's Act
# provisioning failure. So in PRODUCTION both are REQUIRED and we hard-fail startup
# otherwise (mirrors the ESL ClueCon hard-fail above). Dev (no real public
# EXTERNAL_SIP_IP) only WARNS so the local stack still boots.
#
# "Production" is detected exactly like the hairpin-NAT block: a real public
# EXTERNAL_SIP_IP (PUBLIC_IP set and not auto-nat/127.0.0.1). This is the dev
# bypass — a local stack never sets a real public IP.
# -----------------------------------------------------------------------------
IS_PRODUCTION=false
if [ -n "${PUBLIC_IP}" ] && [ "${PUBLIC_IP}" != "auto-nat" ] && [ "${PUBLIC_IP}" != "127.0.0.1" ]; then
  IS_PRODUCTION=true
fi
# SANDBOX_BLOCK_911=true: scripts/emergency.lua answers a 911 dial locally and
# NEVER bridges it, so there is no 911 leg that could be rejected for a missing
# callback or location. The floor below then only warns. (Only the exact value
# "true" counts, the same test emergency.lua applies.) Without the flag, a host
# with a real public IP keeps the hard requirement.
if [ "${SANDBOX_BLOCK_911:-}" = "true" ]; then
  IS_PRODUCTION=false
  echo "entrypoint: SANDBOX_BLOCK_911=true — 911 is answered locally and never routed to a PSAP."
fi

# Normalize EMERGENCY_DEFAULT_CALLBACK to a 10-digit NANP number: strip non-digits,
# then drop a leading country-code 1 from an 11-digit value.
e911_cb_digits=$(printf '%s' "${EMERGENCY_DEFAULT_CALLBACK:-}" | tr -cd '0-9')
case "${e911_cb_digits}" in
  1??????????) e911_cb_digits=${e911_cb_digits#1} ;;
esac
# Valid NANP DID: NPA [2-9]XX, NXX [2-9]XX, then 4 subscriber digits (10 total).
if printf '%s' "${e911_cb_digits}" | grep -qE '^[2-9][0-9]{2}[2-9][0-9]{6}$'; then
  e911_cb_valid=true
else
  e911_cb_valid=false
fi

if [ "${e911_cb_valid}" != "true" ]; then
  if [ "${IS_PRODUCTION}" = "true" ]; then
    echo "entrypoint: FATAL — EMERGENCY_DEFAULT_CALLBACK is unset or not a valid" >&2
    echo "entrypoint:         10/11-digit NANP DID (got '${EMERGENCY_DEFAULT_CALLBACK:-<unset>}')." >&2
    echo "entrypoint:         Bandwidth E911 rejects a 911 From that is not a real" >&2
    echo "entrypoint:         account DID, so every un-provisioned 911 dial would fail" >&2
    echo "entrypoint:         to reach a PSAP. Set EMERGENCY_DEFAULT_CALLBACK to a real" >&2
    echo "entrypoint:         Granite E911-registered account DID in .env." >&2
    exit 1
  fi
  echo "entrypoint: WARN — EMERGENCY_DEFAULT_CALLBACK unset/invalid; allowed on a dev" >&2
  echo "entrypoint:        host or with SANDBOX_BLOCK_911=true. 911 last-resort callback" >&2
  echo "entrypoint:        is unavailable — set it before carrying real 911 traffic." >&2
fi

# Dispatchable location floor (RAY BAUM's Act). Free-form (Bandwidth by-reference
# key / civic address / location URI), so only require NON-EMPTY here.
if [ -z "${EMERGENCY_DEFAULT_LOCATION:-}" ]; then
  if [ "${IS_PRODUCTION}" = "true" ]; then
    echo "entrypoint: FATAL — EMERGENCY_DEFAULT_LOCATION is empty. RAY BAUM's Act" >&2
    echo "entrypoint:         requires a dispatchable location on every 911 call, and" >&2
    echo "entrypoint:         per-line location wiring is not yet provisioned, so this" >&2
    echo "entrypoint:         default is the floor. Set EMERGENCY_DEFAULT_LOCATION (a" >&2
    echo "entrypoint:         Bandwidth by-reference key or civic address) in .env." >&2
    exit 1
  fi
  echo "entrypoint: WARN — EMERGENCY_DEFAULT_LOCATION empty; allowed on a dev host or" >&2
  echo "entrypoint:        with SANDBOX_BLOCK_911=true. 911 would have NO dispatchable" >&2
  echo "entrypoint:        location — set it before carrying real 911 traffic." >&2
fi

# -----------------------------------------------------------------------------
# 6. Media hairpin for a co-located TURN relay (opt-in: MEDIA_HAIRPIN_DNAT=true).
#
# FreeSWITCH advertises its PUBLIC address in SDP / ICE candidates but binds its
# RTP sockets on the NIC (private) address — on a 1:1-NAT cloud VM the network
# rewrites inbound packets to the NIC address, so that works for every remote
# peer. A process ON THIS HOST that sends media to FreeSWITCH's advertised
# address is the exception: the public address is local (step 1 put it on lo),
# the packet is delivered on loopback still addressed to the public address, and
# no RTP socket is bound there. That is exactly what a co-located coturn relay
# does for a softphone that can only reach the platform through TURN — and what
# a call that hairpins FreeSWITCH -> SBC -> FreeSWITCH on one host does.
#
# The rule rewrites the destination of LOCALLY GENERATED UDP packets sent to
# the public address, in the RTP port range only, to the NIC address.
# conntrack rewrites the replies back, so the relay sees them from the address
# it has a TURN permission for. Signaling ports (5060/5080/5090), the TURN
# listener and the TURN relay range (above 49151) are not touched.
#
# Idempotent; needs NET_ADMIN and the iptables binary (in the image). Any
# failure only logs: relayed softphone media will not work, nothing else is
# affected. Leave it off when coturn runs on another host.
# -----------------------------------------------------------------------------
if [ "${MEDIA_HAIRPIN_DNAT:-false}" = "true" ]; then
  if [ -n "${PUBLIC_IP}" ] && [ "${PUBLIC_IP}" != "auto-nat" ] && [ "${PUBLIC_IP}" != "127.0.0.1" ]; then
    NIC_IP=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1)
    if ! command -v iptables >/dev/null 2>&1; then
      echo "entrypoint: WARN — MEDIA_HAIRPIN_DNAT=true but iptables is not in this image (rebuild it)." >&2
    elif [ -z "${NIC_IP}" ] || [ "${NIC_IP}" = "${PUBLIC_IP}" ]; then
      echo "entrypoint: MEDIA_HAIRPIN_DNAT: no separate NIC address (NIC=${NIC_IP:-unknown}); nothing to do."
    elif iptables -t nat -C OUTPUT -d "${PUBLIC_IP}/32" -p udp --dport 16384:49151 -j DNAT --to-destination "${NIC_IP}" 2>/dev/null; then
      echo "entrypoint: media hairpin rule already present (${PUBLIC_IP} -> ${NIC_IP}, udp 16384:49151)"
    elif iptables -t nat -A OUTPUT -d "${PUBLIC_IP}/32" -p udp --dport 16384:49151 -j DNAT --to-destination "${NIC_IP}" 2>/dev/null; then
      echo "entrypoint: media hairpin rule added (${PUBLIC_IP} -> ${NIC_IP}, udp 16384:49151)"
    else
      echo "entrypoint: WARN — could not add the media hairpin rule (NET_ADMIN / nat table?)." >&2
    fi
  else
    echo "entrypoint: MEDIA_HAIRPIN_DNAT=true but EXTERNAL_SIP_IP is not a public address; nothing to do."
  fi
fi

# -----------------------------------------------------------------------------
# 7. Build-a-Bot gate (docs/BUILD_A_BOT_ENGINE.md, contracts B1 / B9).
#
# conf/freeswitch.xml and conf/autoload_configs/modules.conf.xml include two
# files this step writes on EVERY start, outside the bind-mounted conf
# directory:
#   /etc/freeswitch/bab/vars.xml     the bab_dir global (the audio module's only
#                                    allowed socket directory)
#   /etc/freeswitch/bab/modules.xml  the <load module="mod_bab_audio"/> line
# Both stay EMPTY unless BAB_ENABLED is exactly "true" AND the helper's gate
# passes: BAB_PROJECT / BAB_LOCATION / BAB_MODEL / BAB_DIR valid, BAB_DIR on a
# tmpfs, the module in the image. Then the module loads and sets the
# `bab_enabled` global (the API reads it). Any failure keeps Build-a-Bot OFF
# and says why (setting names only, never values); FreeSWITCH always starts.
# With BAB_ENABLED unset nothing runs here but writing the two empty files.
# The gate also empties BAB_DIR of anything an earlier run left.
# -----------------------------------------------------------------------------
BAB_CONF=/etc/freeswitch/bab
BAB_MODULE=/usr/local/freeswitch/lib/freeswitch/mod/mod_bab_audio.so
# Never stops FreeSWITCH from starting (set -e): a write that fails only leaves
# Build-a-Bot off.
mkdir -p "${BAB_CONF}" 2>/dev/null || true
printf '<include>\n</include>\n' > "${BAB_CONF}/vars.xml" 2>/dev/null || true
printf '<include>\n</include>\n' > "${BAB_CONF}/modules.xml" 2>/dev/null || true
if [ "${BAB_ENABLED:-false}" = "true" ]; then
  export BAB_DIR="${BAB_DIR:-/dev/shm/bab}"
  bab_gate=$(python3 -B -P /usr/local/freeswitch/scripts/bab/run.py gate --module "${BAB_MODULE}" --clean 2>/dev/null || true)
  case "${BAB_DIR}" in
    /*[!A-Za-z0-9._/-]*|*..*) bab_gate="off: BAB_DIR must be a plain absolute path" ;;
  esac
  if [ "${bab_gate}" = "on" ]; then
    if printf '<include>\n  <X-PRE-PROCESS cmd="set" data="bab_dir=%s"/>\n</include>\n' "${BAB_DIR}" > "${BAB_CONF}/vars.xml" 2>/dev/null \
      && printf '<include>\n  <load module="mod_bab_audio"/>\n</include>\n' > "${BAB_CONF}/modules.xml" 2>/dev/null; then
      echo "entrypoint: Build-a-Bot ON (audio module will load; conversation files in BAB_DIR)"
    else
      printf '<include>\n</include>\n' > "${BAB_CONF}/vars.xml" 2>/dev/null || true
      echo "entrypoint: WARN — Build-a-Bot stays OFF: ${BAB_CONF} is not writable" >&2
    fi
  else
    echo "entrypoint: WARN — BAB_ENABLED=true but Build-a-Bot stays OFF: ${bab_gate:-off: the helper gate did not run (python3 missing?)}" >&2
  fi
else
  echo "entrypoint: Build-a-Bot off (BAB_ENABLED is not true)"
fi

# -----------------------------------------------------------------------------
# 8. Meeting video name banners — on only when this image's FreeSWITCH core can
# draw text (it is linked with FreeType). scripts/conference_join.lua reads
# CONF_VIDEO_BANNERS and sets a participant's name banner only when it is
# "true". On a core without FreeType a banner would be drawn as an empty bar
# across the bottom of every tile, so the default is off. An image built before
# FreeType was added has no such step and therefore no banners: nothing to set
# by hand in either case.
# -----------------------------------------------------------------------------
CONF_VIDEO_BANNERS=false
for fs_core in /usr/local/freeswitch/lib/libfreeswitch.so.1 /usr/local/freeswitch/lib/libfreeswitch.so; do
  if [ -e "${fs_core}" ] && ldd "${fs_core}" 2>/dev/null | grep -q 'libfreetype\.so'; then
    CONF_VIDEO_BANNERS=true
    break
  fi
done
export CONF_VIDEO_BANNERS
echo "entrypoint: meeting name banners ${CONF_VIDEO_BANNERS} (FreeType in the FreeSWITCH core)"

exec /usr/local/freeswitch/bin/freeswitch "$@"
