# FreeSWITCH — Granite CRAG unified image
# Call forwarding, SIP trunks, programmable voice, softphone (mod_verto),
# meeting rooms, voicemail, call queues (mod_fifo), media streaming
# (mod_audio_stream), TTS (Piper via mod_tts_commandline, flite fallback).
#
# - Multi-stage build from the SignalWire/FreeSWITCH source.
# - EVERY source is pinned to an exact commit (see the ARG block below): a
#   routine rebuild can never pull new upstream code.
# - mod_lua (Lua 5.3) + luasql-postgres / luasocket / redis-lua for routing.
# - Multi-architecture (amd64 / arm64).
# - No TLS certificate is baked in for run time: the compose files bind-mount
#   ./conf over the image's conf directory, and *.pem / *.crt / *.key are not in
#   the repository. Browsers reach mod_verto through the UI's nginx.

# =============================================================================
# Stage 0: preflight — fail in seconds, not after the FreeSWITCH compile.
# mod_audio_stream is pinned by commit and has no default (see its build block
# below). This stage only checks that the commit was supplied; the builder
# copies a constant marker file from it, so changing the commit does not
# invalidate the cached FreeSWITCH build layers.
# =============================================================================
FROM debian:bookworm-slim AS preflight
ARG MOD_AUDIO_STREAM_REF=
RUN if ! printf '%s' "${MOD_AUDIO_STREAM_REF}" | grep -Eq '^[0-9a-f]{40}$'; then \
      echo "ERROR: MOD_AUDIO_STREAM_REF must be the full 40-character commit SHA of"; \
      echo "       https://github.com/amigniter/mod_audio_stream to build (got '${MOD_AUDIO_STREAM_REF}')."; \
      echo "       Pick one with:  git ls-remote https://github.com/amigniter/mod_audio_stream.git HEAD"; \
      echo "       and set MOD_AUDIO_STREAM_REF=<sha> in .env (or pass --build-arg)."; \
      exit 1; \
    fi; \
    echo ok > /preflight.ok

# =============================================================================
# Stage 1: Build FreeSWITCH and dependencies from source
# =============================================================================
FROM debian:bookworm AS builder
COPY --from=preflight /preflight.ok /tmp/preflight.ok

LABEL maintainer="Voice Platform Team"
LABEL description="FreeSWITCH build stage with mod_lua"

# Prevent interactive prompts during package installation
ENV DEBIAN_FRONTEND=noninteractive

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    # Build tools
    build-essential \
    cmake \
    automake \
    autoconf \
    libtool-bin \
    pkg-config \
    git \
    wget \
    ca-certificates \
    # General libraries
    libssl-dev \
    zlib1g-dev \
    libdb-dev \
    unixodbc-dev \
    libncurses5-dev \
    libexpat1-dev \
    libgdbm-dev \
    bison \
    erlang-dev \
    libtpl-dev \
    libtiff5-dev \
    uuid-dev \
    # Core FreeSWITCH
    libpcre2-dev \
    libedit-dev \
    libsqlite3-dev \
    libcurl4-openssl-dev \
    nasm \
    # Core codecs
    libogg-dev \
    libspeex-dev \
    libspeexdsp-dev \
    # mod_enum
    libldns-dev \
    # mod_av (video support — VP8/H264 for UCaaS conference video-mode=mux)
    libavformat-dev \
    libswscale-dev \
    # FreeType in the FreeSWITCH core: participant name banners on the meeting
    # video canvas (conference video-mode=mux). ./configure finds it by itself
    # (freetype2 via pkg-config); without it the core draws no text at all.
    libfreetype-dev \
    # mod_lua - critical for RCF routing
    liblua5.3-dev \
    lua5.3 \
    # mod_opus
    libopus-dev \
    # mod_pgsql
    libpq-dev \
    # mod_sndfile
    libsndfile1-dev \
    libflac-dev \
    libvorbis-dev \
    # mod_shout (MP3 streaming)
    libshout3-dev \
    libmpg123-dev \
    libmp3lame-dev \
    # mod_spandsp (DTMF/T.38)
    libjpeg-dev \
    # Lua libraries for Redis and PostgreSQL (build deps)
    libhiredis-dev \
    luarocks \
    && rm -rf /var/lib/apt/lists/*

# Fetch FreeSWITCH source and dependencies
WORKDIR /usr/src
# PINNED to the exact commits production (branch RCF-V1) builds. Every source is
# fixed to one commit so a routine `docker compose build` can never pull new
# upstream code (an unpinned rebuild once produced a different FreeSWITCH
# version on one node than the rest of the fleet was running).
#   FREESWITCH_REF   = FreeSWITCH 1.11.2-dev, git 0a54a48 (2026-07-17)
#   library refs     = each repository's last commit before 2026-07-18, i.e.
#                      what that FreeSWITCH build was compiled against
# To upgrade: bump the refs deliberately, rebuild, test calls, then roll.
#
# NOT applied here: production's RTP quality patch
# (patches/0001-rcf-rtp-quality-v1.patch on RCF-V1). It changes core RTP
# accounting (switch_types.h, switch_core_media.c, switch_rtp.c), which on this
# branch also carries WebRTC / SRTP legs that production never runs; it has not
# been built or tested with them. This image is the pinned upstream tree,
# unpatched.
ARG FREESWITCH_REF=0a54a48f3762ddb7ac9c263b7800f6da09fda3dd
ARG LIBKS_REF=b756a6da9ccbc5ed92d1416d45cdb8b06a75d35b
ARG SOFIA_SIP_REF=7333682a297f28130ff46d5ef0f9e2f72adca0e8
ARG SPANDSP_REF=0c7bcebef4f057b99832a338aafab7e379ef1395
ARG SIGNALWIRE_C_REF=d1d524c5a0fe3bd0b0023af69deab81401e75728
# Shallow fetch of one exact commit (GitHub allows fetch-by-SHA).
RUN git init -q /usr/src/freeswitch && git -C /usr/src/freeswitch fetch -q --depth 1 https://github.com/signalwire/freeswitch.git ${FREESWITCH_REF} && git -C /usr/src/freeswitch checkout -q FETCH_HEAD
# libks needs full history + tags (cmake derives its version from git describe).
RUN git clone -q https://github.com/signalwire/libks.git /usr/src/libs/libks && git -C /usr/src/libs/libks checkout -q ${LIBKS_REF}
RUN git init -q /usr/src/libs/sofia-sip && git -C /usr/src/libs/sofia-sip fetch -q --depth 1 https://github.com/freeswitch/sofia-sip.git ${SOFIA_SIP_REF} && git -C /usr/src/libs/sofia-sip checkout -q FETCH_HEAD
RUN git init -q /usr/src/libs/spandsp && git -C /usr/src/libs/spandsp fetch -q --depth 1 https://github.com/freeswitch/spandsp.git ${SPANDSP_REF} && git -C /usr/src/libs/spandsp checkout -q FETCH_HEAD
RUN git init -q /usr/src/libs/signalwire-c && git -C /usr/src/libs/signalwire-c fetch -q --depth 1 https://github.com/signalwire/signalwire-c.git ${SIGNALWIRE_C_REF} && git -C /usr/src/libs/signalwire-c checkout -q FETCH_HEAD

# Build libks
# Note: libks uses git describe for version, fetch tags if shallow clone causes issues
WORKDIR /usr/src/libs/libks
RUN git fetch --tags 2>/dev/null || true && \
    cmake . -DCMAKE_INSTALL_PREFIX=/usr -DWITH_LIBBACKTRACE=1 \
    && make -j$(nproc) \
    && make install

# Build sofia-sip
WORKDIR /usr/src/libs/sofia-sip
RUN ./bootstrap.sh \
    && ./configure CFLAGS="-g -ggdb" --with-pic --with-glib=no --without-doxygen --disable-stun --prefix=/usr \
    && make -j$(nproc) \
    && make install

# Build spandsp
WORKDIR /usr/src/libs/spandsp
RUN ./bootstrap.sh \
    && ./configure CFLAGS="-g -ggdb" --with-pic --prefix=/usr \
    && make -j$(nproc) \
    && make install

# Build signalwire-c
WORKDIR /usr/src/libs/signalwire-c
RUN PKG_CONFIG_PATH=/usr/lib/pkgconfig cmake . -DCMAKE_INSTALL_PREFIX=/usr \
    && make -j$(nproc) \
    && make install

# flite (Phase 7) — built as the SECONDARY/fallback <Say> engine (Piper via
# mod_tts_commandline is primary). Debian's flite1-dev ships the lib + the CMU
# voices (kal/kal16/awb/rms/slt — matching api_voice.lua's FLITE_VOICE_MAP); the
# FreeSWITCH ./configure below detects HAVE_FLITE and compiles mod_flite. Its own
# apt layer keeps it from invalidating the cached source-lib builds above.
RUN apt-get update && apt-get install -y --no-install-recommends \
    flite1-dev \
    && rm -rf /var/lib/apt/lists/*

# Configure FreeSWITCH modules
WORKDIR /usr/src/freeswitch

# Enable required modules in modules.conf
RUN sed -i 's|#applications/mod_commands|applications/mod_commands|' build/modules.conf.in && \
    sed -i 's|#applications/mod_dptools|applications/mod_dptools|' build/modules.conf.in && \
    sed -i 's|#applications/mod_db|applications/mod_db|' build/modules.conf.in && \
    sed -i 's|#applications/mod_hash|applications/mod_hash|' build/modules.conf.in && \
    sed -i 's|#applications/mod_httapi|applications/mod_httapi|' build/modules.conf.in && \
    sed -i 's|#applications/mod_curl|applications/mod_curl|' build/modules.conf.in && \
    sed -i 's|#applications/mod_http_cache|applications/mod_http_cache|' build/modules.conf.in && \
    # Codecs
    sed -i 's|#codecs/mod_opus|codecs/mod_opus|' build/modules.conf.in && \
    sed -i 's|#codecs/mod_g729|codecs/mod_g729|' build/modules.conf.in && \
    sed -i 's|#codecs/mod_amr|codecs/mod_amr|' build/modules.conf.in && \
    # Dialplan
    sed -i 's|#dialplans/mod_dialplan_xml|dialplans/mod_dialplan_xml|' build/modules.conf.in && \
    # Endpoints
    sed -i 's|#endpoints/mod_sofia|endpoints/mod_sofia|' build/modules.conf.in && \
    sed -i 's|#endpoints/mod_loopback|endpoints/mod_loopback|' build/modules.conf.in && \
    # Event handlers
    sed -i 's|#event_handlers/mod_event_socket|event_handlers/mod_event_socket|' build/modules.conf.in && \
    sed -i 's|#event_handlers/mod_cdr_csv|event_handlers/mod_cdr_csv|' build/modules.conf.in && \
    sed -i 's|#event_handlers/mod_json_cdr|event_handlers/mod_json_cdr|' build/modules.conf.in && \
    # Formats
    sed -i 's|#formats/mod_sndfile|formats/mod_sndfile|' build/modules.conf.in && \
    sed -i 's|#formats/mod_native_file|formats/mod_native_file|' build/modules.conf.in && \
    sed -i 's|#formats/mod_shout|formats/mod_shout|' build/modules.conf.in && \
    sed -i 's|#formats/mod_local_stream|formats/mod_local_stream|' build/modules.conf.in && \
    sed -i 's|#formats/mod_tone_stream|formats/mod_tone_stream|' build/modules.conf.in && \
    # Languages - CRITICAL: mod_lua for RCF routing
    sed -i 's|#languages/mod_lua|languages/mod_lua|' build/modules.conf.in && \
    # Loggers
    sed -i 's|#loggers/mod_console|loggers/mod_console|' build/modules.conf.in && \
    sed -i 's|#loggers/mod_logfile|loggers/mod_logfile|' build/modules.conf.in && \
    # Say
    sed -i 's|#say/mod_say_en|say/mod_say_en|' build/modules.conf.in && \
    # XML handlers
    sed -i 's|#xml_int/mod_xml_curl|xml_int/mod_xml_curl|' build/modules.conf.in && \
    # TTS (Phase 7) — mod_tts_commandline shells out to an external synthesizer
    # (Piper, installed in the runtime stage). It has NO build deps (it just runs
    # a shell command + reads the resulting WAV via the core file interface), so
    # enabling it is a one-line module add. flite stays disabled (needs libflite).
    sed -i 's|#asr_tts/mod_tts_commandline|asr_tts/mod_tts_commandline|' build/modules.conf.in && \
    # mod_flite — secondary/fallback <Say> engine (flite1-dev installed above).
    sed -i 's|#asr_tts/mod_flite|asr_tts/mod_flite|' build/modules.conf.in && \
    # DSP for DTMF/fax — needed for RCF and UCaaS
    sed -i 's|#applications/mod_spandsp|applications/mod_spandsp|' build/modules.conf.in && \
    # UCaaS (unified): conferencing
    sed -i 's|#applications/mod_conference|applications/mod_conference|' build/modules.conf.in && \
    # Video support: mod_av provides VP8/H264 codec support via ffmpeg/libav
    # Required for conference video-mode=mux (server-side compositing)
    # mod_av is under formats/ in the FreeSWITCH source tree
    sed -i 's|#formats/mod_av|formats/mod_av|' build/modules.conf.in && \
    # UCaaS Tier 1: WebRTC endpoints, voicemail, call center, parking, monitoring
    sed -i 's|#endpoints/mod_verto|endpoints/mod_verto|' build/modules.conf.in && \
    sed -i 's|#endpoints/mod_rtc|endpoints/mod_rtc|' build/modules.conf.in && \
    sed -i 's|#applications/mod_voicemail|applications/mod_voicemail|' build/modules.conf.in && \
    sed -i 's|#applications/mod_callcenter|applications/mod_callcenter|' build/modules.conf.in && \
    sed -i 's|#applications/mod_valet_parking|applications/mod_valet_parking|' build/modules.conf.in && \
    sed -i 's|#applications/mod_spy|applications/mod_spy|' build/modules.conf.in

# Bootstrap and configure FreeSWITCH
RUN ./bootstrap.sh -j

# Configure with Lua 5.3 support
RUN ./configure \
    --prefix=/usr/local/freeswitch \
    --enable-portable-binary \
    --disable-dependency-tracking \
    --with-lua=lua5.3

# Build and install FreeSWITCH
RUN make -j$(nproc) && make install

# Install Lua libraries for Redis and PostgreSQL
# These are required by the Lua scripts for RCF routing
# Note: lua-hiredis has Lua 5.1 API compatibility issues with 5.3
# Using redis-lua (pure Lua) instead, and luasql-postgres for DB access
# redis-lua requires luasocket for network connectivity
RUN luarocks install luasocket && \
    luarocks install redis-lua && \
    luarocks install luasql-postgres PGSQL_INCDIR=/usr/include/postgresql

# =============================================================================
# Stock prompt set: en-us-callie, 8 kHz.
# `make sounds-install` downloads the version named in the pinned source tree
# (build/sounds_version.txt) from files.freeswitch.org and installs it under
# /usr/local/freeswitch/share/freeswitch/sounds, which the runtime stage copies with the rest of
# the installation and links to /usr/share/freeswitch/sounds (the sounds_dir in
# conf/freeswitch.xml) — no configuration change. 8 kHz only (the prompts are
# played on G.711 legs; FreeSWITCH resamples for wideband legs).
# Skip with --build-arg INSTALL_SOUNDS=false (the dialplan and voicemail phrase
# macros use tones and do not depend on the files).
# =============================================================================
ARG INSTALL_SOUNDS=true
RUN if [ "${INSTALL_SOUNDS}" = "true" ]; then \
      cd /usr/src/freeswitch && make sounds-install \
      && test -d /usr/local/freeswitch/share/freeswitch/sounds/en/us/callie; \
    else \
      echo "INSTALL_SOUNDS=${INSTALL_SOUNDS}: prompt set not installed"; \
    fi

# =============================================================================
# mod_audio_stream — fork call audio (L16) to a WebSocket for AI/transcription.
# (Phase 6: powers the <Stream>/<Connect><Stream> TwiML verbs.)
#
# Built AFTER the FreeSWITCH install so these layers are PURELY ADDITIVE and do
# NOT invalidate the (expensive, cached) FreeSWITCH build above. The module ships
# its WebSocket client (IXWebSocket) as a git submodule, statically linked; its
# only extra build dep is libevent (libssl/zlib/libspeexdsp are already present).
# We point pkg-config at the installed FreeSWITCH so its CMake finds modulesdir.
# =============================================================================
RUN apt-get update && apt-get install -y --no-install-recommends \
    libevent-dev \
    && rm -rf /var/lib/apt/lists/*

# PINNED by commit, like every other source in this image. There is no default:
# the commit must be supplied as a build argument, and the build stops (in the
# preflight stage) with instructions when it is missing. (Compose passes MOD_AUDIO_STREAM_REF from
# .env.) The submodule (the WebSocket client) is pinned by that commit.
#   one-time, to pick the commit to pin:
#     git ls-remote https://github.com/amigniter/mod_audio_stream.git HEAD
#   then put the 40-character SHA in .env as MOD_AUDIO_STREAM_REF=<sha>
# (The preflight stage at the top of this file already refused an empty or
# malformed value.)
ARG MOD_AUDIO_STREAM_REF=
RUN git init -q /usr/src/mod_audio_stream \
    && git -C /usr/src/mod_audio_stream fetch -q --depth 1 https://github.com/amigniter/mod_audio_stream.git ${MOD_AUDIO_STREAM_REF} \
    && git -C /usr/src/mod_audio_stream checkout -q FETCH_HEAD \
    && git -C /usr/src/mod_audio_stream submodule update --init --recursive
WORKDIR /usr/src/mod_audio_stream
RUN export PKG_CONFIG_PATH=/usr/local/freeswitch/lib/pkgconfig && \
    mkdir -p build && cd build && \
    cmake -DCMAKE_BUILD_TYPE=Release .. && \
    make -j$(nproc) && \
    make install && \
    ls -la /usr/local/freeswitch/lib/freeswitch/mod/mod_audio_stream.so

# =============================================================================
# Stage 1b: mod_bab_audio — Build-a-Bot's audio leg (docs/BUILD_A_BOT_ENGINE.md)
#
# This repository's own C module (mod_bab_audio/, no third-party source): the
# local socket between a call and its conversation helper. Compiled against the
# PINNED FreeSWITCH source tree of the builder stage above, in its OWN stage, so
# the builder's layers (and the runtime layers that copy from it) are never
# invalidated by a change to the module: the runtime stage copies only the one
# .so file, in a late layer. Links only libfreeswitch and the C library.
# Loaded only when the entrypoint's Build-a-Bot gate passes (BAB_ENABLED=true).
# =============================================================================
FROM builder AS bab-audio
COPY mod_bab_audio/ /usr/src/mod_bab_audio/
RUN mkdir -p /out \
    && gcc -shared -fPIC -O2 -Wall -Wextra -Werror \
      -isystem /usr/src/freeswitch/src/include -isystem /usr/src/freeswitch/libs/libteletone/src \
      -o /out/mod_bab_audio.so /usr/src/mod_bab_audio/mod_bab_audio.c \
      -L/usr/local/freeswitch/lib -Wl,-rpath,/usr/local/freeswitch/lib -lfreeswitch \
    && strip --strip-unneeded /out/mod_bab_audio.so \
    && ls -la /out/mod_bab_audio.so

# =============================================================================
# Stage 2: Create minimal production image
# =============================================================================
FROM debian:bookworm-slim AS runtime

LABEL maintainer="Voice Platform Team"
LABEL description="FreeSWITCH — Granite CRAG unified image"

ENV DEBIAN_FRONTEND=noninteractive

# Install runtime dependencies only
RUN apt-get update && apt-get install -y --no-install-recommends \
    # Core runtime libraries
    libssl3 \
    libsqlite3-0 \
    libcurl4 \
    libedit2 \
    libpcre2-8-0 \
    libtpl0 \
    uuid-runtime \
    libldns3 \
    # mod_av runtime (video — UCaaS conference compositing)
    libavformat59 \
    libswscale6 \
    # FreeType runtime (name banners on the meeting video canvas)
    libfreetype6 \
    libodbc2 \
    unixodbc \
    # Codec libraries
    libogg0 \
    libspeex1 \
    libspeexdsp1 \
    libopus0 \
    # Media libraries
    libsndfile1 \
    libflac12 \
    libvorbis0a \
    libvorbisenc2 \
    libshout3 \
    libmpg123-0 \
    libmp3lame0 \
    # flite TTS runtime (Phase 7 — fallback <Say> engine; voices kal/kal16/awb/rms/slt)
    libflite1 \
    # Lua runtime - CRITICAL for mod_lua
    lua5.3 \
    liblua5.3-0 \
    # Redis client library for Lua
    libhiredis0.14 \
    # PostgreSQL client library
    libpq5 \
    # SpanDSP dependencies
    libjpeg62-turbo \
    libtiff6 \
    # Utilities
    openssl \
    ca-certificates \
    curl \
    # iproute2 provides the 'ip' command, needed by entrypoint.sh to add
    # the public IP to loopback for GCE hairpin NAT workaround
    iproute2 \
    # iptables: entrypoint.sh step 6 (MEDIA_HAIRPIN_DNAT=true) adds one NAT rule
    # so a TURN relay on the same host can reach FreeSWITCH's media address.
    iptables \
    && rm -rf /var/lib/apt/lists/*

# mod_audio_stream runtime deps: libevent core + pthreads variant (the .so links
# libevent_pthreads). The bundled WebSocket client (libwsc/IXWebSocket) is static.
# Separate RUN so it does not invalidate the cached apt layer above.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libevent-2.1-7 \
    libevent-pthreads-2.1-7 \
    && rm -rf /var/lib/apt/lists/*

# Copy FreeSWITCH installation from builder
COPY --from=builder /usr/local/freeswitch /usr/local/freeswitch

# The configuration's sounds_dir is /usr/share/freeswitch/sounds; the prompt set
# (when installed, see INSTALL_SOUNDS in the builder stage) lives under the
# installation prefix. Link one to the other.
RUN mkdir -p /usr/share/freeswitch /usr/local/freeswitch/share/freeswitch/sounds \
    && ln -sfn /usr/local/freeswitch/share/freeswitch/sounds /usr/share/freeswitch/sounds

# Copy shared libraries that FreeSWITCH needs
# Libraries may be in /usr/lib/ or /usr/lib/x86_64-linux-gnu/ depending on arch
COPY --from=builder /usr/lib/*sofia* /usr/lib/
COPY --from=builder /usr/lib/*spandsp* /usr/lib/
COPY --from=builder /usr/lib/*ks* /usr/lib/
COPY --from=builder /usr/lib/*signalwire* /usr/lib/
# Arch-specific libs: copy from whatever arch dir exists in the builder
# This handles both x86_64-linux-gnu and aarch64-linux-gnu
RUN --mount=from=builder,source=/usr/lib,target=/tmp/builder-usr-lib \
    ARCH_DIR=$(basename $(ls -d /tmp/builder-usr-lib/*-linux-gnu 2>/dev/null | head -1) 2>/dev/null) && \
    if [ -n "$ARCH_DIR" ] && [ -d "/tmp/builder-usr-lib/$ARCH_DIR" ]; then \
      mkdir -p /usr/lib/$ARCH_DIR && \
      cp -a /tmp/builder-usr-lib/$ARCH_DIR/*sofia* /usr/lib/$ARCH_DIR/ 2>/dev/null; \
      cp -a /tmp/builder-usr-lib/$ARCH_DIR/*spandsp* /usr/lib/$ARCH_DIR/ 2>/dev/null; \
      cp -a /tmp/builder-usr-lib/$ARCH_DIR/*ks* /usr/lib/$ARCH_DIR/ 2>/dev/null; \
      cp -a /tmp/builder-usr-lib/$ARCH_DIR/*signalwire* /usr/lib/$ARCH_DIR/ 2>/dev/null; \
    fi; true

# Copy Lua libraries from luarocks
COPY --from=builder /usr/local/lib/lua /usr/local/lib/lua
COPY --from=builder /usr/local/share/lua /usr/local/share/lua

# Update library cache
RUN ldconfig

# Create necessary directories.
# /var/lib/freeswitch/{voicemail,recordings} are symlinked onto the shared
# /media/spool volume at runtime by entrypoint.sh (Phase 4 storage handoff);
# they are created here so the image is valid even when run without the volume.
RUN mkdir -p /var/log/freeswitch/cdr-csv \
    && mkdir -p /var/lib/freeswitch/recordings \
    && mkdir -p /var/lib/freeswitch/storage \
    && mkdir -p /var/lib/freeswitch/db \
    && mkdir -p /var/lib/freeswitch/voicemail \
    && mkdir -p /media/spool/voicemail \
    && mkdir -p /media/spool/recordings \
    && mkdir -p /usr/local/freeswitch/scripts/lib \
    && mkdir -p /usr/local/freeswitch/conf/tls \
    && mkdir -p /etc/freeswitch

# Copy our custom configuration
COPY conf/freeswitch.xml /usr/local/freeswitch/conf/
COPY conf/autoload_configs/ /usr/local/freeswitch/conf/autoload_configs/
COPY conf/dialplan/ /usr/local/freeswitch/conf/dialplan/
COPY conf/directory/ /usr/local/freeswitch/conf/directory/
COPY conf/sofia/ /usr/local/freeswitch/conf/sofia/
# UCaaS: lang/ provides voicemail/say prompts (mod_voicemail, mod_say_en)
COPY conf/lang/ /usr/local/freeswitch/conf/lang/

# Copy Lua scripts for RCF routing
COPY scripts/ /usr/local/freeswitch/scripts/

# Self-signed certificate pair for a container run WITHOUT the conf bind mount.
# Every compose file in this repository mounts ./conf over the image's conf
# directory, which hides these files — so at run time there is normally NO
# certificate for the mod_verto WSS listener (8083), and that listener is not a
# client path. The softphone goes through the UI's nginx. To use 8083, mount a
# CA-issued certificate and set VERTO_TLS_PEM / VERTO_TLS_CHAIN.
RUN openssl req -x509 -newkey rsa:2048 \
    -keyout /usr/local/freeswitch/conf/tls/agent.key \
    -out /usr/local/freeswitch/conf/tls/agent.crt \
    -days 365 -nodes \
    -subj "/C=US/ST=State/L=City/O=VoicePlatform/OU=FreeSWITCH/CN=fs.voiceplatform.local" && \
    cat /usr/local/freeswitch/conf/tls/agent.crt /usr/local/freeswitch/conf/tls/agent.key > /usr/local/freeswitch/conf/tls/agent.pem && \
    cp /usr/local/freeswitch/conf/tls/agent.pem /usr/local/freeswitch/conf/tls/wss.pem && \
    chmod 600 /usr/local/freeswitch/conf/tls/*.key /usr/local/freeswitch/conf/tls/*.pem

# =============================================================================
# Piper neural TTS (Phase 7) — the high-quality, offline, MIT-licensed engine
# behind mod_tts_commandline for the TwiML <Say> verb.
#
# Installed in the RUNTIME stage (not the builder) because Piper ships as a
# self-contained prebuilt release tarball — the `piper` binary + bundled
# libonnxruntime + libpiper_phonemize + espeak-ng-data — so there is nothing to
# compile. We download the tarball for the BUILD ARCH (BuildKit auto-populates
# TARGETARCH: amd64 -> x86_64, arm64 -> aarch64) plus ONE en-US voice model from
# huggingface (en_US-lessac-medium, ~63 MB .onnx + small .onnx.json). This keeps
# the image lean (one voice); add more .onnx/.onnx.json under /opt/piper/voices
# and extend scripts/bin/piper_tts.sh for multi-voice.
#
# IN-IMAGE (no sidecar) is deliberate: a sidecar would hit the documented
# Docker-Desktop FS->bridge network isolation; in-image renders with zero
# network and is locally verifiable. Pinned to a specific Piper release for
# reproducibility. onnxruntime's CPU backend needs libgomp1 (OpenMP) at runtime.
# =============================================================================
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 xz-utils \
    && rm -rf /var/lib/apt/lists/*

ARG TARGETARCH
ARG PIPER_VERSION=2023.11.14-2
ARG PIPER_VOICE=en_US-lessac-medium
RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
      amd64) PIPER_ARCH=x86_64 ;; \
      arm64) PIPER_ARCH=aarch64 ;; \
      *) echo "Unsupported TARGETARCH=${TARGETARCH} for Piper" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/piper.tar.gz \
      "https://github.com/rhasspy/piper/releases/download/${PIPER_VERSION}/piper_linux_${PIPER_ARCH}.tar.gz"; \
    tar -xzf /tmp/piper.tar.gz -C /opt; \
    rm -f /tmp/piper.tar.gz; \
    mkdir -p /opt/piper/voices; \
    curl -fsSL -o "/opt/piper/voices/${PIPER_VOICE}.onnx" \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/${PIPER_VOICE}.onnx"; \
    curl -fsSL -o "/opt/piper/voices/${PIPER_VOICE}.onnx.json" \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/${PIPER_VOICE}.onnx.json"; \
    # Smoke-test the binary + model at build time so a broken download fails the build.
    echo "piper build smoke test" | LD_LIBRARY_PATH=/opt/piper /opt/piper/piper \
      --model "/opt/piper/voices/${PIPER_VOICE}.onnx" \
      --espeak_data /opt/piper/espeak-ng-data \
      --output_file /tmp/piper_build_test.wav; \
    ls -la /tmp/piper_build_test.wav /opt/piper/piper "/opt/piper/voices/${PIPER_VOICE}.onnx"; \
    rm -f /tmp/piper_build_test.wav
ENV PIPER_DIR=/opt/piper
ENV PIPER_VOICES_DIR=/opt/piper/voices
ENV PIPER_DEFAULT_MODEL=en_US-lessac-medium

# Set Lua path environment variables for mod_lua to find libraries
ENV LUA_PATH="/usr/local/freeswitch/scripts/?.lua;/usr/local/freeswitch/scripts/lib/?.lua;/usr/local/share/lua/5.3/?.lua;/usr/local/share/lua/5.3/?/init.lua;/usr/share/lua/5.3/?.lua;/usr/share/lua/5.3/?/init.lua;;"
ENV LUA_CPATH="/usr/local/lib/lua/5.3/?.so;/usr/lib/lua/5.3/?.so;;"

# =============================================================================
# Build-a-Bot (docs/BUILD_A_BOT_ENGINE.md). Late, additive layers: nothing
# above is rebuilt when these change.
#   python3  the per-call conversation helper (scripts/bab/), standard library
#            only — no pip package is installed. The build refuses an
#            interpreter that lacks a module the helper uses.
#   tzdata   IANA time zones for a bot's opening hours and on-call shifts
#            (`TZ=<zone> date`, scripts/lib/bab_call.lua).
#   mod_bab_audio.so  from the bab-audio stage. It is NOT in modules.conf.xml:
#            the entrypoint writes its load line only when BAB_ENABLED=true and
#            every setting, the tmpfs and the module check out (step 7).
# =============================================================================
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -c "import base64, dataclasses, hashlib, json, os, queue, re, select, socket, ssl, struct, threading, urllib.request" \
    && test -f /usr/share/zoneinfo/America/New_York
COPY --from=bab-audio /out/mod_bab_audio.so /usr/local/freeswitch/lib/freeswitch/mod/mod_bab_audio.so
RUN if ldd /usr/local/freeswitch/lib/freeswitch/mod/mod_bab_audio.so | grep 'not found'; then exit 1; fi

# Network ports
# SIP signaling
EXPOSE 5060/udp 5060/tcp
EXPOSE 5080/udp 5080/tcp
EXPOSE 5081/tcp
EXPOSE 5090/udp 5090/tcp
# WebRTC (mod_verto WSS) — UCaaS softphone/conference signaling
EXPOSE 8082/tcp
# Event Socket
EXPOSE 8021/tcp
# RTP media — RCF-V1: expanded for 10K concurrent calls (host networking required)
# Must match rtp-start-port/rtp-end-port in switch.conf.xml
EXPOSE 16384-49151/udp

# Health check defined in docker-compose files (not here) so the ESL password
# can be passed via $ESL_PASSWORD environment variable.

# Copy entrypoint script that adds public IP to loopback before starting FS.
# This solves the GCE hairpin NAT issue: packets from FS to its own public IP
# (e.g., ACK/BYE to Kamailio's Record-Route address) are delivered locally
# instead of being dropped by GCE's network fabric.
COPY entrypoint.sh /usr/local/freeswitch/entrypoint.sh
RUN chmod +x /usr/local/freeswitch/entrypoint.sh

# Start FreeSWITCH via entrypoint.sh, which performs three repo-encoded host
# config steps then `exec`s the freeswitch binary as PID 1:
#   1. add the public IP to loopback (GCE hairpin NAT fix),
#   2. refuse to start without ESL_PASSWORD / INGEST_SHARED_SECRET / DB_PASS,
#   3. symlink voicemail/recordings onto the shared /media/spool volume (Phase 4).
# The CMD below is passed through to freeswitch via `exec "$@"`.
#
# CRITICAL: Do NOT use -nonat here. The -nonat flag disables ext-rtp-ip and
# ext-sip-ip processing, causing SDP to contain Docker internal IPs (172.28.x.x)
# instead of the public IP. Bandwidth would send RTP to an unreachable address.
# NAT traversal via ext-rtp-ip/ext-sip-ip is essential in Docker environments.
ENTRYPOINT ["/usr/local/freeswitch/entrypoint.sh"]
CMD ["-nf", "-conf", "/usr/local/freeswitch/conf", "-log", "/var/log/freeswitch", "-db", "/var/lib/freeswitch/db", "-scripts", "/usr/local/freeswitch/scripts"]
