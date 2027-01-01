# Homer: SIP capture, search and dashboards

The SIP capture stack on the East services VM (heplify-server → qryn → ClickHouse), the number index that makes number searches cheap, and the Grafana that hosts the SIP dashboard and the NOC dashboards.

## Start here

**What it does**

- Every Kamailio and FreeSWITCH node in all three zones sends a copy of each SIP message as HEP over UDP to `HOMER_IP:9060` (the East services VM). LIVE.
- `heplify-server` renames IPs to node names, then pushes to `qryn`, which stores the SIP text in ClickHouse (`qryn.samples_v3`).
- A ClickHouse materialized view fills `qryn.sip_number_index` at ingest, so a phone-number search is an index lookup, not a text scan. Built 2026-11-03; deployed in the 2026-11-06 maintenance window (owner's record; confirm with the "Index rows and calls" command).
- The API (`docker/api/src/routers/homer.py`) searches, joins the A and B legs of a forwarded call into one ladder, and exports PCAPs. The portal's Troubleshooting page is the main UI.
- Grafana here also serves the Production NOC dashboards. It is a secondary view for SIP.
- HEP is fire-and-forget. If capture is down, traces are lost; calls are not affected.

**Key files**

| Path | What it is |
|---|---|
| `docker-compose.services.yml` | Services `clickhouse-server`, `qryn`, `heplify-server`, `grafana`. Image tags and heplify settings live here. |
| `docker/homer/scripts/ip-alias.lua` | heplify script: raw IP → node name, before labels are made. All three zones and the carriers. |
| `docker/homer/clickhouse-users.xml` | ClickHouse profile: 4 GB per-query memory cap, `materialized_views_ignore_errors=1`. |
| `docker/homer/clickhouse/10_sip_number_index.sql` | Number index DDL: coverage table, index table, materialized view. Applied by hand. |
| `scripts/homer/backfill_sip_number_index.sh` | Fills the index for days before the view existed. Resumable. |
| `scripts/homer/test_sip_number_index_clickhouse.py` | Local proof of the DDL, failure modes and lookup SQL. Not in CI. |
| `docker/api/src/routers/homer.py` | Search, capabilities, PCAP, aliases endpoints. Mounted at `/homer` and `/v1/homer`. |
| `docker/api/src/routers/homer_index.py` | Index lookup SQL, caps, coverage and freshness. |
| `docker/api/src/routers/homer_correlation.py` | A/B leg correlation helpers (X-CID). |
| `docker/api/src/routers/homer_pcap.py` | PCAP export; holds a mirror of the alias map. |
| `docker/api/src/routers/homer_pipeline.py` | Message parsing, de-duplication, number normalization. |
| `docker/homer/grafana/dashboards/homer/sip-search.json` | SIP search dashboard. |
| `docker/homer/grafana/dashboards/noc/*.json` | NOC dashboards: `noc-home`, `call-quality`, `traffic-status`, `infra-overview`, `db-replication`, `stir-shaken`. |
| `docker/homer/grafana/provisioning/` | Datasources (qryn, PostgreSQL, VictoriaMetrics, GCP Monitoring) and dashboard providers. |

**Commands** (services VM, single lines, read-only unless marked; the owner runs anything on production)

| Task | Command |
|---|---|
| Is capture arriving (samples in the last hour) | `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT count() FROM qryn.samples_v3 WHERE timestamp_ns > toUnixTimestamp64Nano(now64(9)) - 3600000000000"` |
| Index rows and calls | `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT count() AS rows, uniqExact(call_id) AS calls FROM qryn.sip_number_index"` |
| Index coverage | `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT kind, day, started_at, index_rows FROM qryn.sip_number_index_coverage FINAL ORDER BY kind, day DESC"` |
| What the API thinks is covered | `GET /v1/homer/search/capabilities` |
| heplify logs | `sudo docker logs --tail 50 voip-heplify-server` |
| Apply an alias change (**pauses capture for the restart**) | `cd /opt/revup && sudo git pull && sudo docker compose -f docker-compose.services.yml restart heplify-server` |
| Apply a dashboard change | `git pull`. Grafana's file providers re-scan the bind-mounted directory on their default interval; if a change does not show, `sudo docker compose -f docker-compose.services.yml restart grafana`. |
| Alias mirror test | `python3 -m pytest tests/test_homer_pcap_export.py -q` |
| Homer API tests | `python3 -m pytest tests/test_homer_index_search.py tests/test_homer_leg_correlation.py tests/test_homer_number_search.py tests/test_homer_pipeline.py -q` |
| Quality-panel SQL test | `python3 -m pytest tests/test_grafana_quality_sql.py -q` |
| Number index: deploy, verify, roll back | [Number index](#number-index) |

**Rules**

| Rule | Why |
|---|---|
| Never restart ClickHouse to load a config change. | A restart pauses SIP capture for 10 to 60 s and nothing buffers it: those traces are lost. The users file hot-reloads when written in place. |
| On rollback, drop the materialized view **first, alone**, and verify it is gone before dropping its tables. | With the view present and its target table missing, every qryn insert fails (Code 60) and capture stops. `materialized_views_ignore_errors` does not cover a missing target. |
| Before any qryn image change, check that `samples_v3` still has `timestamp_ns` and `string`. | qryn tracks `:latest`. A renamed column makes every insert fail through the view. |
| Edits to the view stay total and bounded: no function that can throw, no RE2 `{m,n}`, header block only. | A throwing view leaves an index gap; a slow one slows every capture insert. |
| An IP alias change goes in three places. | `ip-alias.lua`, `HEP_IP_ALIASES` in `homer_pcap.py` (a test fails CI if they differ), and `CANONICAL_ALIASES` in `homer.py`. |
| Every Grafana SQL panel that reads `cdrs` carries `leg IS DISTINCT FROM 'B'`. | Since the A/B leg split, a panel without it counts every carrier call twice. |
| No MOS averages on any panel. | Use shares, percentiles and distributions. |
| Keep `HEPLIFYSERVER_LOKIALLOWOUTOFORDER=true`. | Without it heplify replaces out-of-order timestamps with "now", and INVITEs sort after their own 100 Trying. |
| Never run the backfill during SBC flips or other maintenance steps. | It loads the services VM, which also runs the PG primary and the API. |

**Read next**

| Task | Read |
|---|---|
| Add an IP alias (new VM, new carrier IP) | [IP aliases](#ip-aliases) |
| Change a capture id, or add a node | [HEP Sources & Capture IDs](#hep-sources--capture-ids) |
| Change how a number search works | [Number index](#number-index), then `docker/api/src/CLAUDE.md` |
| Why a forwarded call shows as one ladder | [A/B leg correlation](#ab-leg-correlation) |
| Edit a NOC dashboard | [NOC dashboards](#noc-dashboards), `docs/agents/OBSERVABILITY.md` |
| Capture settings on the senders | `docker/kamailio/CLAUDE.md` (siptrace), `docker/freeswitch/conf/CLAUDE.md` → "Homer capture" |
| The numbered gotcha for this component | `docs/agents/GOTCHAS.md` Gotcha 18 |

## Components

| Container | Image | Ports | Purpose | Limits |
|---|---|---|---|---|
| `voip-heplify-server` | `ghcr.io/sipcapture/heplify-server:1.60.3` (pinned) | 9060 UDP/TCP, 9061 TCP published | Receives HEP, runs `ip-alias.lua`, pushes to qryn. Writes to no database itself (`DBSHEMA=mock`, `DBDRIVER=mock`). | none |
| `voip-qryn` | `qxip/qryn:latest` (**not pinned**) | 3100 published | Loki-compatible API over ClickHouse. | No compose limit on purpose; the V8 heap is capped at 4 GB by `NODE_OPTIONS`. |
| `voip-clickhouse` | `clickhouse/clickhouse-server:23.3-alpine` (pinned) | 8123, not published | Storage. Passwordless `default` user, reachable only on `services-network`. | 3 CPU, 6 GB |
| `voip-grafana` | `grafana/grafana-oss:10.4.3` (pinned) | 3000 published | SIP dashboard and NOC dashboards, served under `/grafana/`. | 1 CPU, 1 GB |

```
Kamailio (siptrace) and FreeSWITCH (sofia capture-server), all zones
        |  HEP v3, UDP :9060
heplify-server  -- ip-alias.lua -->  qryn :3100 (Loki push)  -->  ClickHouse qryn.samples_v3
                                                                     |  materialized view
                                                                     v
                                                          qryn.sip_number_index
API (routers/homer*.py)  -- qryn label queries + ClickHouse :8123 directly -->  portal Troubleshooting page
Grafana :3000  -- qryn as a Loki datasource -->  homer/sip-search.json
```

The API talks to ClickHouse directly for the index lookup, leg correlation and multi-Call-ID fetch, because qryn's LogQL engine returns 500 on large regex alternations.

## HEP Sources & Capture IDs

| Source | Where it is configured | Capture id |
|---|---|---|
| Kamailio | `docker/kamailio/kamailio.cfg` `siptrace` module: `duplicate_uri = sip:HOMER_IP:9060`, `hep_capture_id` from `HEP_CAPTURE_ID` (default 100) | East 100, West 110, Central 120. Both SBCs of a zone share it. |
| FreeSWITCH | `docker/freeswitch/conf/autoload_configs/sofia.conf.xml` `<global_settings>` `capture-server`, id from `HEP_CAPTURE_ID` (default 200) | FS-1: East 200, West 210, Central 220. FS-2: 201, 211, 221. |

- The per-node values are in each VM's `.env`, which is not in the repo. The table comes from `GCP_DEPLOYMENT_PLAN.md` and `PRODUCTION_ARCHITECTURE.md` §2; confirm against the VM when it matters.
- A new zone or node needs a unique id, or ladders cannot tell which node captured a message.
- mod_sofia accepts one global capture server. A `capture-server` inside a profile is silently ignored, so both profiles of a FreeSWITCH node share its id.
- All zones send to the one East stack. Cross-zone HEP is allowed by the tag-to-tag `voip-internal` firewall rule. A per-zone ClickHouse is not built and not planned unless volume requires it.

## heplify-server settings

Set in `docker-compose.services.yml`.

| Setting | Value | Why |
|---|---|---|
| `LOKIURL` | `http://qryn:3100/loki/api/v1/push` | Push target. |
| `LOKIALLOWOUTOFORDER` | `true` | **Required.** heplify keeps one global "last packet time". With the default `false`, a packet arriving out of order gets its timestamp replaced with `time.Now()`, which then poisons the following packets. Symptom: rows with full-nanosecond timestamps 15 to 20 ms late. Real HEP stamps are microsecond precision (stored values end in `000`). qryn accepts out-of-order writes, so the guard only does harm here. |
| `ALEGIDS` | `X-CID` | Set, but it does **not** correlate legs: heplify 1.60.3 labels every packet with its own Call-ID and emits no A-leg label. The API does the correlation. |
| `LOKICALLIDLABELS`, `LOKIFROMTOLABELS`, `LOKIIPPORTLABELS` | `true` | Labels the API and Grafana filter on (`call_id`, `src_ip`, `dst_ip`, …). |
| `LOKIBULK`, `LOKITIMER` | `200`, `1` | Batch size and flush interval (seconds). |
| `DEDUP` | `false` | The API de-duplicates at read time (`homer_pipeline.py`, 50 ms window). |
| `SCRIPTENABLE`, `SCRIPTFOLDER` | `true`, `/scripts` | Runs `ip-alias.lua` (mounted read-only). |

## IP aliases

`docker/homer/scripts/ip-alias.lua` rewrites `SrcIP` / `DstIP` to names such as `SBC-1`, `West-FreeSWITCH-2`, `BW-DAL`, `Sinch-Denver` before labels are generated. Unknown IPs pass through unchanged. Both addresses of a node (VPC and public) map to one name, so the node is one ladder column.

The three maps that must be kept in step:

| Map | File | Kept in step by |
|---|---|---|
| Ingest (source of truth) | `docker/homer/scripts/ip-alias.lua` `aliases` | |
| PCAP export | `docker/api/src/routers/homer_pcap.py` `HEP_IP_ALIASES` | `tests/test_homer_pcap_export.py` parses the Lua and fails CI on any difference. A new carrier family also needs its prefix in `CARRIER_NAME_PREFIXES`. |
| `/v1/homer/aliases` | `docker/api/src/routers/homer.py` `CANONICAL_ALIASES` | By hand. Nothing checks it. |

The UI does not hold a map; it classifies by name (`docker/ui/app/src/components/sip-ladder/ladderOrder.ts`: carrier prefixes, `SigVIP`). Keep the naming pattern when you add entries.

To add an alias:

1. Add the entry to `ip-alias.lua`, in the right zone block, both addresses of the node.
2. Add the same entry, in the same position, to `HEP_IP_ALIASES`.
3. Add it to `CANONICAL_ALIASES`.
4. Run `python3 -m pytest tests/test_homer_pcap_export.py -q`.
5. Deploy: `git pull` on the services VM, restart `heplify-server` (in a quiet moment: packets sent during the restart are lost), rebuild the API.

Old rows keep the name or raw IP they were stored with.

## A/B leg correlation

How a forwarded call becomes one ladder.

| Fact | Detail |
|---|---|
| The problem | FreeSWITCH is a B2BUA. A forwarded call is one A leg plus one B leg **per carrier attempt**, each with its own SIP Call-ID. |
| The only wire link | `X-CID: <A-leg Call-ID>` on every B-leg INVITE. FreeSWITCH sets it in the dial string; Kamailio re-adds it toward carriers. Captured at FS-out, SBC-in and SBC-out. |
| heplify does not help | It labels each packet with its own Call-ID. |
| Who correlates | `docker/api/src/routers/homer.py` `_correlate_legs`, with pure helpers in `homer_correlation.py`. |

Three bounded sources, combined:

| # | Source | Direction | Detail |
|---|---|---|---|
| 1 | Harvest | B → A | X-CID parsed (header-anchored, case-insensitive: `(?mi)^X-CID:[ \t]*([^\r\n]+)`) from every INVITE already fetched. A referenced A leg is fetched too, so searching the forwarded-to number also finds the A leg. |
| 2 | ClickHouse scan | A → B | `qryn.samples_v3`, limited to each A call's own setup window `[first INVITE − 1 s, first final INVITE response + 2 s]` (still in progress → the search end). `multiSearchAny` over at most 50 A Call-IDs per query; fingerprint → `call_id` through `qryn.time_series`. Finds the B legs of a masked caller. |
| 3 | CDR cross-check | A → B | `cdrs` rows with `leg='B'` and `call_id` = the A uuid. The A uuid is the inbound Call-ID (`inbound-use-callid-as-uuid=true`), and the B row's `uuid` is the B Call-ID. Finds a B leg whose INVITE capture was lost, and supplies `leg_attempt`. |

- Every leg of every multi-leg call is then fetched by Call-ID, chunked and paginated.
- The response carries `legs` (`role`, `a_callid`, `attempt`) and `correlation_status` (`ok`, `partial`, `degraded`) with `correlation_reason`. A failed or capped lookup is reported, never swallowed.
- `GET /v1/homer/pcap?correlated=true` uses the same engine.

Limits in `homer.py`: 200 A calls correlated per search, 50 Call-IDs per X-CID scan query, 400 Call-IDs fetched in chunks of 25, 12 s scan budget, 10 s per ClickHouse query, 3 s for the CDR lookup, 2000 packets per PCAP.

Check the ClickHouse assumptions (read-only):

- `sudo docker exec voip-clickhouse clickhouse-client --query "SHOW CREATE TABLE qryn.samples_v3"` (the scan needs `timestamp_ns` as the ORDER BY / partition key and the SIP text in `string`).
- `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT extract('A: 1\r\nx-cid: abc@h  \r\nB: 2', '(?mi)^X-CID:[ \\t]*([^\\r\\n]+)')"` must print `abc@h  `.

## Retention

| Data | Kept | Set by |
|---|---|---|
| SIP messages (`qryn.samples_v3`) | 7 days | qryn's default. `SAMPLES_DAYS` is not set in compose. Source: the header of `10_sip_number_index.sql`; not confirmed on the live table. |
| Number index rows | 8 days (`day + 8`), whole day partitions dropped | DDL `TTL` |
| Coverage rows | Backfill rows 9 days; the single `'mv'` row never expires | DDL `TTL … WHERE kind = 'backfill'` |
| PCAP export | Call-IDs up to 30 days back are accepted (`PCAP_LOOKBACK_DAYS`), but only what is still stored can be exported | `homer.py` |

Data lives in the `clickhouse_data` volume on the services VM. There is no backup of SIP captures.

## Number index

Indexed number search. Built 2026-11-03, deployed in the 2026-11-06 maintenance window (owner's record). Contract for the API side: `docker/api/src/CLAUDE.md` → "Number index".

**Why.** A number search used to be a qryn text scan of every stored SIP message in the window (`{type="sip"} |~ "<digits>"`). On 2026-11-03 a 7-day search read 4.19 GiB of SIP text and died at the per-query memory limit (ClickHouse Code 241) → qryn 500 → API 502. Call-ID searches were fine: they use qryn's label index. The index gives numbers the same shape.

**Objects** (`docker/homer/clickhouse/10_sip_number_index.sql`, database `qryn`)

| Object | Role |
|---|---|
| `sip_number_index_coverage` | ReplacingMergeTree. One `'mv'` row (when the view started) and one `'backfill'` row per completed UTC day. |
| `sip_number_index` | AggregatingMergeTree, `PARTITION BY day`, `ORDER BY (number, role, call_id)`. Columns: `number` (digits), `role`, `call_id` (equal to qryn's `call_id` label), `first_ns` / `last_ns`, `final_code` (last final INVITE response, 0 = none). |
| `sip_number_index_mv` | Materialized view `TO sip_number_index` on `samples_v3` inserts. heplify and qryn are untouched; qryn already runs its own view (`metrics_15s_mv`) on the same table. |

**What is indexed**

| Rule | Detail |
|---|---|
| Where it reads | The header block only: before the first blank line, at most 8 KiB. The SDP body is never read. |
| Which fields | The user part of every `sip:` / `sips:` / `tel:` URI in the Request-URI, From (`f:`), To (`t:`), P-Asserted-Identity and Diversion. |
| Clean-up | User parameters (`;npdi;rn=`) cut, `%XX` dropped, non-digits stripped. 3 to 32 digits kept. |
| Which messages | SIP rows with a Call-ID (`Call-ID:` / `i:`, at most 512 bytes). OPTIONS and REGISTER are skipped. |
| Not indexed | Contact, display names, SDP, X-headers. |
| Roles | From the **initial INVITE only** (no To tag): `ruri`, `from`, `to`, `pai`, `diversion`. Every other message stores its numbers as `other`, because in a callee-sent request From and To are swapped. |
| NANP forms | An 11-digit number starting with 1 is stored twice: with and without the 1. |

**How a search matches**

| Needle | Match |
|---|---|
| The API needle | `normalize_number_needle`: strip non-digits; exactly 11 digits with a leading 1 → drop the 1. |
| 10 digits or more | **Exact**, a primary-key lookup. `5087282017`, `15087282017` and `+1 (508) 728-2017` find the same calls. |
| Fewer than 10 digits | Substring (`508`, `4217`, `15087`). Reads the whole index in the window. |
| `number` | Any role, including `other`. |
| `from_user` | From or PAI. `to_user`: To or R-URI. Initial INVITE. Fields are ANDed. |
| Not matched exactly | A dial-9 form (`915087282017`), `011` / `00` prefixes and national-format foreign numbers are stored as dialed. Those legs are still found through the correlated carrier leg. |
| The 24 h scan path | Keeps the old meaning: substring anywhere in the text. |

Design points to keep:

- The lookup SQL (`homer_index.build_lookup`) puts the number conditions in an explicit `PREWHERE`. ClickHouse 23.3 otherwise moves the `day` predicate there and reads every column of every row.
- No ngram or token bloom filter on `number`: on a 10-symbol alphabet every granule holds nearly every trigram, so it filters nothing.

**Search paths** (`homer.py`)

| Request | Path |
|---|---|
| `call_id` given | qryn label path (unchanged). |
| Number search, index present, filling, and `start_time >= index_covered_from` | Index. |
| Otherwise, window ≤ 24 h | qryn text scan. |
| Otherwise | 422 `window_too_wide`. Never an OOM. |
| A ClickHouse limit is hit | 422 `search_too_broad`. |

- Maximum window 7 days.
- Index paging is by call: 50 calls per page, newest first by each call's first matching message. The next page (`before_ns = oldest_ts_ns`) returns older calls whole. A call is never skipped or repeated; a forwarded call whose legs straddle the cursor can show its correlated legs on both pages.
- `index_covered_from` = the view's start (the later of its `system.tables.metadata_modification_time` and the `'mv'` coverage row), extended back one whole UTC day at a time over days whose backfill started after the view, never older than today − 7 days.
- Freshness: the capability probe compares the newest INVITE in `samples_v3` captured 2 to 15 min ago with the newest index row. More than 5 min behind → `number_index` reads false, searches fall back to the 24 h scan or 422, and the API logs an ERROR "number index is NOT filling". A stalled view never answers "no calls". The probe is cached 60 s (10 s after a failure).

**Query caps**

| Read | `readonly` | Time | Memory | Bytes read | Other |
|---|---|---|---|---|---|
| Index lookup | 2 | 10 s | 1e9 | 6e9 | `max_bytes_before_external_group_by` 5e8 |
| Capability / coverage probe | 2 | 5 s | 2e8 | 5e8 | |
| Fetch and correlation | 2 | 10 s | 1e9 | 4e9 | |
| ClickHouse profile (everything, including Grafana) | | | 4e9 per query | | `docker/homer/clickhouse-users.xml` |
| Container | | | 6 GB | | compose |

A fetch reads every 8192-row granule of `samples_v3` that holds a requested call; at its cap the API answers "The matching calls' SIP is too large to load in one page; choose a shorter window."

**Measured at scale** (local ClickHouse 23.3.22, 30.1M unmerged index rows over 7 days, `--scale`):

| Lookup | Rows read | Bytes | Memory | Time |
|---|---|---|---|---|
| Full number, any form | ~0.57M | 11 MB | ~10 MiB | 8-16 ms |
| Same without PREWHERE | ~0.57M | 48 MB | ~30 MiB | 12-40 ms |
| 4-digit partial | 30.1M | 2.4 GB | 236 MiB | 223 ms |
| 3-digit partial (GROUP BY spills) | 33.3M | 2.9 GB | 517 MiB | 724 ms |

### Ingest safety

| Risk | Protection | Limit of the protection |
|---|---|---|
| The view throws on odd SIP text | Only total functions (no JOIN, no parser that can throw). Proven with junk, random-byte and oversized rows. | |
| The view is slow | Bounded per row: 8 KiB header, no RE2 `{m,n}` repetition (it made inserts 3× slower). | Cost is linear in block size; see the pre-deploy check. |
| The view fails anyway | `materialized_views_ignore_errors = 1` for the default profile (the user qryn inserts as). The `samples_v3` insert still succeeds; the failure is logged in `system.query_views_log` (`status = 'ExceptionWhileProcessing'`). **An index gap is preferred to trace loss.** | It does **not** cover a missing target table or a renamed source column: both fail every qryn insert (Code 60 / 47). |
| Re-inserting the same messages | Idempotent: min / max / argMax only. A re-run backfill changes nothing after a merge. | |

Measured cost (local): small qryn batches (200 rows) add about 55 µs per message. A 50k-row / 95 MB block adds 680 MiB peak memory and 1.1 s; 200k rows / 398 MB adds 1.4 GiB and 5 s.

Why the users file is written in place: the compose mount is a single-file bind mount. `git pull` gives the host file a new inode and the container keeps the old one. ClickHouse 23.3 hot-reloads the users config within seconds once the file inside the container changes.

### Pre-deploy check

Owner, read-only. Do not deploy if a threshold is exceeded.

1. Block sizes and the 24 h average rate: `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT count() AS inserts_24h, round(count() / 86400, 2) AS per_s, max(written_rows) AS max_rows, quantile(0.99)(written_rows) AS p99_rows, formatReadableSize(max(written_bytes)) AS max_bytes, max(memory_usage) AS max_mem FROM system.query_log WHERE type = 'QueryFinish' AND query_kind = 'Insert' AND has(tables, 'qryn.samples_v3') AND event_time > now() - INTERVAL 1 DAY"`
2. Peak rate per minute: `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT max(c) AS peak_inserts_per_min, max(r) AS peak_rows_per_min FROM (SELECT toStartOfMinute(event_time) AS m, count() AS c, sum(written_rows) AS r FROM system.query_log WHERE type = 'QueryFinish' AND query_kind = 'Insert' AND has(tables, 'qryn.samples_v3') AND event_time > now() - INTERVAL 1 DAY GROUP BY m)"`
3. That the log sees qryn's inserts at all: the "Is capture arriving" command in Start here.

| Stop if | Reason |
|---|---|
| `max_rows` > 50000 or `max_bytes` > 100 MB | The view would add more than about 700 MiB and 1 s to such an insert. |
| `per_s` > 20 or `peak_inserts_per_min` > 1200 | About 0.3 core of view CPU at about 15 ms per insert. |
| `inserts_24h` is about 0 while check 3 shows samples growing | qryn is using async inserts and this check is invalid. Stop and ask. |

Expected here: hundreds of rows per insert, about one insert per second. `written_rows` also counts qryn's own view, so it overstates the block size (the safe direction).

### Deploy

Services VM, single lines. Not during SBC flips or another step that loads the services VM. ClickHouse first, then the API. This is the procedure from `docs/runbooks/MAINTENANCE_2026-11-03.md`; the DDL is idempotent, so the same steps re-apply it.

1. `cd /opt/revup && sudo git pull`
2. Run the pre-deploy check. Stop if a threshold is exceeded.
3. Check the users file is well-formed (a broken file is rejected by the hot reload): `python3 -c "import sys,xml.dom.minidom;xml.dom.minidom.parse(sys.argv[1])" /opt/revup/docker/homer/clickhouse-users.xml && echo XML_OK`
4. Write it in place inside the container: `sudo docker exec -i voip-clickhouse sh -c 'cat > /etc/clickhouse-server/users.d/custom-users.xml' < /opt/revup/docker/homer/clickhouse-users.xml`
5. Verify. Expect `materialized_views_ignore_errors 1` and `max_memory_usage 4000000000`. **Do not apply the DDL until it reads 1**: `sleep 10; sudo docker exec voip-clickhouse clickhouse-client --query "SELECT name, value FROM system.settings WHERE name IN ('materialized_views_ignore_errors','max_memory_usage')"`
6. Apply the DDL (coverage table → index table → view → "view started" row): `sudo docker exec -i voip-clickhouse clickhouse-client --multiquery < /opt/revup/docker/homer/clickhouse/10_sip_number_index.sql`
7. After a minute, three checks:
   - Rows grow: the "Index rows and calls" command in Start here.
   - qryn inserts are not failing (must be 0): `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT count() FROM system.query_log WHERE type = 'ExceptionWhileProcessing' AND query_kind = 'Insert' AND has(tables, 'qryn.samples_v3') AND event_time > now() - INTERVAL 15 MINUTE"`
   - The view is healthy (no `ExceptionWhileProcessing`; p99 under 200 ms, else roll back): `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT status, count(), quantile(0.99)(view_duration_ms) AS p99_ms, formatReadableSize(max(peak_memory_usage)) AS peak FROM system.query_views_log WHERE view_name = 'qryn.sip_number_index_mv' AND event_time > now() - INTERVAL 15 MINUTE GROUP BY status"`
8. Backfill, newest day first (resumable; re-run the same line after any failure): `sudo bash /opt/revup/scripts/homer/backfill_sip_number_index.sh`. Each day is 24 hourly inserts capped at 5e8 memory, 2 threads, 900 s. Options: `--days N` (default 8), `--redo YYYY-MM-DD`, `--dry-run`. It refuses to run if the view does not exist.
9. Rebuild the API: `cd /opt/revup && sudo docker compose -f docker-compose.services.yml up -d --build --no-deps api`
10. Verify coverage with the "Index coverage" command, then a Last-7-days number search in Troubleshooting answers with `search_path: "index"`.

### Verify

Read-only, any time.

- Schema the view relies on (`timestamp_ns` Int64, `string` String). **Also run before any qryn image change**; if `string` is gone or renamed, drop the view first (Rollback step 1): `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT name, type FROM system.columns WHERE database = 'qryn' AND table = 'samples_v3' FORMAT PrettyCompact"`
- View health: the `query_views_log` query in Deploy step 7.
- The Call-ID the index stores equals qryn's `call_id` label (`same` must equal `total`): `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT countIf(JSONExtractString(ts.labels, 'call_id') = s.cid) AS same, count() AS total FROM (SELECT fingerprint, extract(substring(string, 1, 16384), '(?mi)^(?:call-id|i)[ \t]*:[ \t]*([^\r\n]*[^\r\n \t])') AS cid FROM qryn.samples_v3 WHERE timestamp_ns >= toUnixTimestamp64Nano(now64(9)) - 600000000000 AND cid != '' LIMIT 20000) AS s INNER JOIN (SELECT fingerprint, any(labels) AS labels FROM qryn.time_series WHERE fingerprint IN (SELECT fingerprint FROM qryn.samples_v3 WHERE timestamp_ns >= toUnixTimestamp64Nano(now64(9)) - 600000000000) GROUP BY fingerprint) AS ts USING fingerprint SETTINGS max_memory_usage = 1000000000, max_execution_time = 60"`

### Rollback: DROP THE VIEW FIRST

> Never drop `sip_number_index` while `sip_number_index_mv` exists. Every qryn insert then fails (Code 60) and SIP capture stops.

1. Drop the view alone: `sudo docker exec voip-clickhouse clickhouse-client --query "DROP VIEW IF EXISTS qryn.sip_number_index_mv"`
2. Verify it is gone (must print 0): `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT count() FROM system.tables WHERE database = 'qryn' AND name = 'sip_number_index_mv'"`. And that qryn inserts succeed (must print 0): `sudo docker exec voip-clickhouse clickhouse-client --query "SELECT count() FROM system.query_log WHERE type = 'ExceptionWhileProcessing' AND query_kind = 'Insert' AND has(tables, 'qryn.samples_v3') AND event_time > now() - INTERVAL 5 MINUTE"`
3. Only then the tables: `sudo docker exec voip-clickhouse clickhouse-client --multiquery --query "DROP TABLE IF EXISTS qryn.sip_number_index; DROP TABLE IF EXISTS qryn.sip_number_index_coverage"`. The API notices within 60 s and falls back to the 24 h scan.
4. The API works with no index, so it normally needs no rollback. Only if the API itself misbehaves: check out the commit before the change, `sudo docker compose -f docker-compose.services.yml up -d --build --no-deps api`, and return to `RCF-V1` before the next deploy. `materialized_views_ignore_errors` can stay on.

### Known low risks

| Risk | Effect |
|---|---|
| Freshness at night: for 15 min the only INVITEs captured are scanner INVITEs without user digits. | The index is marked stale. 7-day number searches answer 422, ≤ 24 h scans still work. Clears on the next normal call. |
| AND searches across UTC midnight. | A call whose matching rows fall on two UTC days can be ordered by the earlier day's row. A paging edge case; the call still appears. |
| More than 20 calls tied to the same nanosecond at a page boundary. | Only the first 20 ties stay together (`INDEX_TIE_EXTRA`). |
| `max_server_memory_usage` is not set. | ClickHouse 23.3 sizes its server-wide limit from host RAM (90 % of 32 GB), not the container's 6 GB. Concurrent queries whose caps sum past 6 GB are OOM-killed by the kernel instead of refused. Owner-approved follow-up, **not built**: a `config.d` file with `<max_server_memory_usage>5000000000</max_server_memory_usage>`. It changes the compose service, so it needs its own restart window. |

### Local proof

Not in CI: CI has no ClickHouse.

1. `docker run -d --name crag-ch-idx -p 127.0.0.1:18123:8123 -v "$PWD/docker/homer/clickhouse-users.xml:/etc/clickhouse-server/users.d/custom-users.xml" clickhouse/clickhouse-server:23.3-alpine`
2. `CH_CLIENT="docker exec -i crag-ch-idx clickhouse-client" python3 scripts/homer/test_sip_number_index_clickhouse.py --scale`
3. `docker rm -f crag-ch-idx`

It drops and recreates local databases, checks the users file setting, applies the DDL twice, checks extraction on realistic SIP, fuzzes ingest, proves the failure modes (throwing view, dropped target, schema drift, memory-limit block), runs the backfill twice plus `--redo`, runs the API's lookup SQL, benchmarks ingest and, with `--scale`, the 30M-row lookups. Run it after any change to the DDL or the lookup SQL.

## Grafana

| Fact | Detail |
|---|---|
| URL | Port 3000 on the services VM, under `/grafana/`. The UI's nginx proxies `/grafana/` (`docker/ui/nginx.conf`). Local dev: `http://localhost:3000/grafana/`. |
| Access | Anonymous Viewer is on, for embedding. The admin password comes from `GRAFANA_ADMIN_PASSWORD`; the compose default is a placeholder, so set a real one in `.env`. |
| Home dashboard | `noc/noc-home.json`. |
| Plugin | `qxip-flow-panel` (SIP ladder), installed at start from a pinned release URL. |
| Providers | Two: `homer/` and `noc/` ("Production NOC" folder). The SIP dashboard sits in its own subdirectory so its provider does not recurse into `noc/`. |
| Datasources | qryn (as Loki), `voip-cdr-pg` (PostgreSQL), VictoriaMetrics, GCP Monitoring. |

Using the SIP dashboard: open Homer → SIP Search, filter by Call-ID, From user or To user. The logs panel shows messages in time order, the table shows parsed fields, the flow panel draws the ladder for one Call-ID. For a forwarded call use the portal's Troubleshooting page instead: only the API joins the legs.

## NOC dashboards

The dashboard files live here; the metrics path, alerting and SLOs are in `docs/agents/OBSERVABILITY.md`.

### Panels that read `cdrs`: one row per call

Since migration 48 `cdrs` holds one A row per call (`leg='A'`, `call_id=uuid`) plus one B row per carrier bridge attempt (`leg='B'`, `call_id` = the A uuid, `leg_attempt` 1..N, `direction='outbound'`, its own RTP stats). Rows from before 48 have `leg IS NULL`. Contract: `docs/CDR_LEG_SPLIT_CONTRACT.md`.

| Rule | Detail |
|---|---|
| The predicate | Every SQL target that reads `cdrs` carries `leg IS DISTINCT FROM 'B'`, alias-qualified. Counts, ASR, minutes, on-net share, carrier splits **and** call-level quality (the `call_quality_*` / `call_mos` columns live on the A row only). |
| Not a substitute | `direction='inbound'`. |
| Deploy order | Migration 48 must be on the primary before these dashboards deploy, or every `cdrs` panel errors. |
| Deliberate exceptions | Leg-level (per-direction) quality panels. They still spell the A-side predicate (as a `caller_side` label, or `(leg IS DISTINCT FROM 'B' OR leg = 'B')` when both directions are pooled) so the rule stays greppable. |
| `cdr_hourly_stats` | The continuous aggregate has no `leg` dimension. Its only consumer (call-quality id 3, ACD) filters `direction='inbound'`, which drops the B rows. A new consumer needs the same filter. |
| Minutes and volume | A rows only. B rows carry their own `billed_seconds` for rating; no panel shows "billed" totals today. If one is added, decide the per-leg semantics explicitly. |

Leg-aware panels:

- `call-quality.json` id 76 "Carrier legs per call — last 24h (orphan-leg check)": B rows, calls with at least one B, max and average `leg_attempt`, orphan B rows (must be 0), and "B awaiting A" (calls in progress; informational).
- Quality by direction: `call-quality.json` ids 21 (loss p95), 20 (RFC 3550 jitter), 13 (loss distribution), 22 (one-way audio per hour) and `noc-home.json` ids 31, 32. Caller → platform is the A row (what the callee hears); callee → platform is the carrier B rows (what the caller hears). They count legs, never calls.

### Call-quality panels

They read the columns from migration 50 (`docs/CALL_QUALITY_ACCURACY_PLAN.md` E.1). Migration 50 must be on the primary before the dashboards deploy.

| Rule | Detail |
|---|---|
| Grades, one definition | great ≥ 4.34 · good ≥ 4.02 · fair ≥ 3.60 · poor < 3.60 or one-way audio. Applied to the stored 2-decimal E-model MOS. Never reintroduce 3.5 / 4.0 / 4.3. |
| One-way audio (`no_rtp`) | Under 10 % of expected packets in while at least 50 % went out. |
| `no_media` (migration 51) | Under 10 % in and under 50 % out: no audio either way. **Not graded**; it lands in "Not graded" and is never counted as one-way. |
| Graded predicates | Call level: `leg IS DISTINCT FROM 'B' AND call_quality_grade IS NOT NULL` (or `call_quality_status='rated'` for MOS percentiles). Leg level: `quality_status = 'rated'` (plus `no_rtp` for one-way). The old floors (`billable_ms >= 10000 AND rtp_audio_in_packet_count >= 500`) are gone. |
| No MOS averages | Shares (Good+ %), percentiles (p50 / p10 MOS, p95 loss and jitter), distributions, one-way counts. |
| Deprecated columns | `quality_pct`, `jitter_min_ms` are always NULL. `r_factor` and `jitter_max_ms` are not charted. |
| Jitter | Empty for rows from unpatched FreeSWITCH images and for history (`jitter_avg_ms` NULL). The old variance-derived peak survives only as `fs_jitter_max_std_ms`. |
| Paging | None on quality (owner decision). One-way audio is dashboard-only. SLIs: `infra/monitoring/SLOS.md` "Voice quality SLI". |

Panel ids. `call-quality.json`: 43 Good-or-better calls 15m · 12 Call MOS p50/p10 · 21 True loss p95 by direction · 20 RFC 3550 jitter by direction · 11 Call grade distribution · 13 Loss distribution · 22 One-way audio per hour + partial inbound media · 30 Graded-call snapshot. `noc-home.json` Voice row: 30 Good+ 15m · 31 Loss p95 15m · 32 Jitter p95 15m · 33 One-way audio 1h.

`tests/test_grafana_quality_sql.py` runs every quality panel's SQL against a temporary PostgreSQL 16 with migrations 50 and 51 and asserts the result shapes, the leg predicate, the thresholds and that no MOS average exists. Run it after any quality-panel edit.

## Known gaps

| Gap | Detail |
|---|---|
| qryn is `:latest`. | An image pull can change the `samples_v3` schema under the view. Run the schema check first. |
| `CANONICAL_ALIASES` in `homer.py` has drifted. | It lists no FS-2 node, no Sinch or Verizon entry and no Verizon VIPs, while `ip-alias.lua` does. Nothing tests it. |
| `max_server_memory_usage` is not set. | See Known low risks. |
| No buffer in front of ClickHouse. | Any ClickHouse or heplify restart loses the SIP sent during it. |
| Per-node capture ids are only in `.env` files. | Not verifiable from the repo. |

## History

- Homer 7 (PostgreSQL + homer-app) was replaced by this stack. Old captures were not migrated; the HEP senders needed no change.
- heplify-server pinned to 1.60.3 (it was untagged `:latest`); `LOKIALLOWOUTOFORDER=true` added after ladders showed INVITEs after their own 100 Trying.
- Undated: West and Central node IPs, then the FS-2 nodes, added to `ip-alias.lua` (the earlier guide still called the map East-only).
- 2026-09-23: A/B leg split; the `leg IS DISTINCT FROM 'B'` rule for `cdrs` panels. Leg correlation moved into the API (X-CID from fetched INVITEs, bounded ClickHouse scan, CDR B rows); the old window-wide `|~ "X-CID:"` qryn scan and the "more than 50 Call-IDs → skip" rule were removed.
- 2026-09: call-quality panels rebuilt on migrations 50/51.
- Undated: Verizon gateway and VIP addresses added to the alias map (dark).
- 2026-11-03: a 7-day number search exhausted ClickHouse memory (Code 241).
- 2026-11-03: number index built; qryn text scan limited to 24 h. Deployed 2026-11-06 (owner's record).
