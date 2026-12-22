# Redis — Ephemeral Counters and Caches

The Redis 7 image that runs beside FreeSWITCH on every media VM. It holds only short-lived counters and caches; nothing in it is a source of truth.

## Start here

**What it does**

- Runs as container `voip-redis` on each media VM and in local dev. State: LIVE.
- **Not used on the RCF call path.** `docker/freeswitch/scripts/inbound_router.lua` had all Redis code deleted on RCF-V1; RCF calls route from PostgreSQL only.
- Used by the SIP-trunk outbound path (`docker/freeswitch/scripts/trunk_outbound.lua`): high-risk prefix check, per-trunk channel count, velocity limits, and a fallback CPS check. Every use fails open.
- Used by the API (`docker/api/src/db/redis_client.py`) as an optional cache. The API starts and runs without it.
- All data is ephemeral: persistence is off (`save ""`, `appendonly no`). A restart empties it.

**Key files**

| Path | What it is |
|---|---|
| `docker/redis/Dockerfile` | `redis:7-alpine` + `redis.conf`. `CMD` is `redis-server` directly |
| `docker/redis/redis.conf` | The server config (memory cap, no persistence, renamed commands) |
| `docker/redis/scripts/*.lua` | Eight server-side Lua scripts copied into the image. **Not called by any code today** (see [Lua scripts in this directory](#lua-scripts-in-this-directory)) |
| `docker/redis/docker-entrypoint.sh` | Would `SCRIPT LOAD` those scripts at start. **Not wired**: the Dockerfile sets no `ENTRYPOINT` |
| `docker/freeswitch/scripts/lib/redis_client.lua` | The FreeSWITCH client. Its atomic operations are Lua snippets embedded in this file and sent with `EVAL` |
| `docker/freeswitch/scripts/lib/redis_cps.lua` | Tier-aware CPS for API Calling (retired) |
| `docker/api/src/db/redis_client.py` | The API's async client and helpers |
| `docker-compose.media.yml` (service `redis`) | Production definition |
| `docker-compose.yml` (service `redis`) | Local definition |

**Commands**

```bash
# Local
docker compose up -d redis
docker exec voip-redis redis-cli ping
docker exec voip-redis redis-cli --scan --pattern 'trunk:*'   # KEYS is disabled; use SCAN

# Production media VM (owner runs it). --no-deps keeps FreeSWITCH untouched.
sudo docker compose -f docker-compose.media.yml up -d --no-deps --build redis
```

**Rules**

- **Never add Redis to `inbound_router.lua`.** The `redis-lua` library has connection-pooling problems inside `mod_lua`'s threading model. Re-adding needs a synchronous client; the old code is in git history.
- **Every caller fails open.** A Redis outage must never reject or drop a call. Keep `pcall` around each use and treat `REDIS_ERROR` / `REDIS_CONNECTION_FAILED` as "allow".
- **Never store anything that must survive a restart.** There is no persistence and no replication.
- **Never use `KEYS`, `FLUSHALL`, `FLUSHDB` or `DEBUG`.** `redis.conf` renames them to empty, so they fail.
- **Do not restart the whole media stack to change Redis.** Use `up -d --no-deps redis` (root `CLAUDE.md` Gotcha 14: a plain `up -d` can recreate FreeSWITCH and drop calls).
- **Change an atomic operation in `lib/redis_client.lua`,** not in `docker/redis/scripts/`. The files here are not what runs.

**Read next**

| Task | Go to |
|---|---|
| See which keys exist and who writes them | [Key patterns](#key-patterns) |
| Change a trunk limit check | `docker/freeswitch/scripts/lib/redis_client.lua`, then `docker/freeswitch/scripts/CLAUDE.md` |
| Use the cache from the API | [API use](#api-use), then `docker/api/src/CLAUDE.md` |
| Understand what happens when Redis is down | [Failure mode](#failure-mode) |
| Ports and env vars | [Ports and connection settings](#ports-and-connection-settings), `docs/agents/ENVIRONMENT.md` |
| Run it locally | `docs/agents/LOCAL_DEV.md` |

---

## Configuration (redis.conf)

| Setting | Value | Why |
|---|---|---|
| `maxmemory` | `2gb`, policy `volatile-lru` | Only keys with a TTL are evicted |
| `save ""`, `appendonly no` | persistence off | Data is rebuilt from call state and PostgreSQL |
| `io-threads` | 4, reads included | |
| `lua-time-limit` | 100 ms | |
| `latency-monitor-threshold` | 10 ms | |
| `rename-command` | `KEYS`, `FLUSHALL`, `FLUSHDB`, `DEBUG` → `""` | Blocking or destructive commands are disabled |
| `bind` | `0.0.0.0`, no password | Reachability is limited by the network, not by Redis. See below |

The compose files give the container a 2 GB memory limit, equal to `maxmemory`.

## Ports and connection settings

| Where | Network | Port on the host | Who connects |
|---|---|---|---|
| Media VM (`docker-compose.media.yml:345`) | Bridge `redis-network`, published `6379:6379` | 6379 | FreeSWITCH on the host network, at `127.0.0.1:6379` (`REDIS_HOST` / `REDIS_PORT`) |
| Local dev (`docker-compose.yml:49`) | Bridge `voip-network`, published `6380:6379` | 6380 | FreeSWITCH (host network) at `127.0.0.1:6380`; the API inside the network at `redis://redis:6379` |

- Redis is **not** on the host network. It is a bridge container with a published port.
- The media VM publishes 6379 on every host interface and Redis has no password. Only the VPC firewall keeps it private (the compose header says "internal only"; the firewall rules are not in this repo).
- The API reads `REDIS_URL` (`docker/api/src/db/redis_client.py:42`, default `redis://redis:6379`). `docker-compose.services.yml:28` passes it through with no default, and the services compose file has no Redis service. `.env.services.example` points it at a media VM. Which Redis the production API uses, if any, is set in the services VM's `.env` and cannot be checked from this repo.

## Key patterns

Keys that code in this repo reads or writes:

| Key | Type, TTL | Written by | Read by |
|---|---|---|---|
| `trunk:{trunk_id}:calls` | SET of call UUIDs, 7200 s safety TTL | `acquire_channel()` / `release_channel()` in `lib/redis_client.lua` (called from `trunk_outbound.lua`; release runs from `channel_release.lua` as the hangup hook) | same; channel count = `SCARD` |
| `cps:{prefix}:{id}` | SORTED SET sliding window, 2 s | `cps_check()` in `lib/redis_client.lua`; `prefix` is `trunk` or `customer` | same |
| `vel:{customer_id}:cpm` | INT, 60 s | `velocity_check()` in `lib/redis_client.lua`; the API's `/v1/calls` (retired) | same; `get_velocity()` in the API |
| `spend:{customer_id}:{date}` | FLOAT, 86400 s | `velocity_check()` | same; `get_velocity()` |
| `hrp:{prefix}` | STRING risk level | **Nothing in this repo writes it** | `check_prefix()` in `lib/redis_client.lua` (longest match, up to 10 digits) |
| `bandwidth:tns` | STRING (JSON), 300 s | `docker/api/src/services/bandwidth_client.py` | same; deleted by `docker/api/src/routers/number_inventory.py` after number changes |
| `ivr:tts:{key}` | STRING (audio sha), 30 days | `docker/api/src/services/ivr/tts.py` | same |
| IVR preview limiter `{prefix}:{user}:{minute}` | INT, 70 s | `docker/api/src/services/ivr/tts.py` (falls back to in-process when Redis is down) | same |
| `account:{customer_id}:limits` | HASH | `sync_cps_tier_to_redis()` in the API, **which nothing calls** | `lib/redis_cps.lua` (API Calling, retired) |

Keys that are only ever deleted (left from the removed RCF cache):

| Key | Deleted by | Note |
|---|---|---|
| `rcf:{did}` | `invalidate_rcf_cache()` from `routers/rcf.py` and `routers/number_inventory.py` | No code path writes it since Redis was removed from `inbound_router.lua`. `get_rcf_cache()` / `set_rcf_cache()` still exist in `lib/redis_client.lua` but have no caller. The delete is a harmless no-op |
| `trunk_ip:{ip}` | `invalidate_trunk_cache()` from `routers/trunks.py` | No writer in this repo |

Because `hrp:{prefix}` has no writer, the trunk path's high-risk prefix check always reports "not risky" unless someone loads those keys by hand.

## Lua scripts in this directory

`docker/redis/scripts/` holds eight scripts. They describe the intended atomic operations, but **no code loads or calls them**:

- `docker/redis/docker-entrypoint.sh` would `SCRIPT LOAD` each one and write its SHA to `/tmp/*.sha`. The Dockerfile copies that file to `/usr/local/bin/custom-entrypoint.sh` but never sets it as the entrypoint.
- No caller uses `EVALSHA` or reads those SHA files. FreeSWITCH sends its own embedded scripts with `EVAL` (`redis_eval()` in `lib/redis_client.lua`).

| Script | KEYS / ARGV | Intended purpose | Live equivalent |
|---|---|---|---|
| `velocity_check.lua` | `customer_id` / `cpm_limit, cph_limit, daily_limit, estimated_cost` | Calls-per-minute, per-hour and daily spend check | `velocity_check()` in `lib/redis_client.lua` |
| `channel_acquire.lua` | `trunk_id` / `max_channels, call_uuid` | `SADD` the call into `trunk:{id}:calls` if under the cap | `acquire_channel()` |
| `channel_release.lua` | `trunk_id` / `call_uuid` | `SREM` on hangup | `release_channel()` |
| `cps_check.lua` | `trunk_id` or `customer_id` / `cps_limit, key_prefix` | Sliding-window CPS on `cps:{prefix}:{id}` | `cps_check()` |
| `prefix_check.lua` | `destination` | Longest match against `hrp:{prefix}` | `check_prefix()` |
| `cache_rcf.lua` | `did` / forward and caller-id fields, `ttl` | RCF route cache `rcf:{did}` | none (removed from the RCF path) |
| `cache_trunk.lua` | `ip_address` / trunk fields, `ttl` | Trunk config cache `trunk_ip:{ip}` | none |
| `spend_adjust.lua` | `customer_id` / `actual_cost, estimated_cost` | Replace the spend estimate with the actual cost | none |

If you change a live operation, edit `lib/redis_client.lua`. Keeping the matching file here in step is optional; say in the PR which one you changed.

## FreeSWITCH use

| Script | State | What it uses Redis for |
|---|---|---|
| `inbound_router.lua` | LIVE | Nothing. Per-DID channel limits use `mod_hash` (`limit_hash`), not Redis |
| `trunk_outbound.lua` | LIVE (SIP trunking, early access) | `check_prefix`, `acquire_channel` / `release_channel`, `velocity_check`. `cps_check` (per trunk) runs only on the fallback path where Kamailio did not authenticate the call; otherwise Kamailio's `trunk_cps` htable already enforced CPS (`trunk_outbound.lua:609-627`) |
| `channel_release.lua` | LIVE | Hangup hook that releases the trunk channel |
| `api_outbound.lua`, `outbound_api.lua` | retired 2026-09-23 (API Calling) | Reject before any Redis work while `API_CALLING_ENABLED` is off; code kept |
| `startup.lua` | LIVE | Logs whether Redis is reachable at FreeSWITCH start |
| `lib/term_trunks.lua` | LIVE | None. Its cache is FreeSWITCH global variables ("No Redis anywhere") |

`trunk_outbound.lua` loads `redis_client` with a guarded loader: if the module fails to load, `redis` is nil and every check is skipped.

## API use

`docker/api/src/db/redis_client.py`:

- `init_redis()` runs at startup: 5 attempts, 2 s apart. On failure the client is set to `None` and the API continues; every helper becomes a no-op.
- `get_client()` retries a dead connection at most once per 60 s, with a 2 s connect timeout and a lock so requests do not stampede.
- `/health` reports Redis as `healthy`, `unavailable` or an error string and still returns HTTP 200 (`docker/api/src/routers/health.py`). It never triggers a reconnect.
- Helpers: `cache_get`, `cache_set`, `cache_delete`, `incr_with_ttl`, `get_velocity`, `invalidate_rcf_cache`, `invalidate_trunk_cache`, plus the CPS tier helpers used only by the retired `/v1/calls`.

## Multi-zone design

- Each media VM has its own Redis. Nothing is shared across zones or between FS-1 and FS-2.
- Channel counts, CPS windows and velocity counters are therefore per FreeSWITCH node. A customer whose trunk calls land on two nodes is counted separately on each.
- There is no cross-zone invalidation. The API's cache deletes reach only the one Redis its `REDIS_URL` names.

## Failure mode

If Redis is unreachable:

- RCF, voicemail and IVR calls are unaffected (they never use it).
- Trunk outbound calls proceed without the prefix check, CPS limit, Redis channel cap and velocity limit. A real limit violation rejects the call; a Redis error does not (`trunk_outbound.lua:681-702`).
- The API serves every request; cached lookups (Bandwidth number list, TTS cache) go to their source each time.
- No call is dropped because of Redis.

## History

- RCF-V1: Redis route cache, caller-prefix fraud check and velocity limiting deleted from `inbound_router.lua` (connection pooling inside `mod_lua`).
- 2026-09-23: API Calling retired; `api_outbound.lua` / `lib/redis_cps.lua` use is dormant.
- 2026-12-22: guide rewritten from the code. Earlier versions described the scripts in `docker/redis/scripts/` as the running implementation, Redis as host-networked, and an RCF DID cache as live.
