# Granite CRAG — sandbox deployment (the whole stack on one VM)

The sandbox is the `unified` branch running on **one Linux VM** from the
all-in-one `docker-compose.yml`: Kamailio (SBC), FreeSWITCH, PostgreSQL +
PgBouncer, Redis, the API, the UI, SIP capture, MinIO and coturn. It can place
and receive real carrier calls, so it is configured to fail closed (no default
secret anywhere, SIP admitted from known addresses only, 911 not routed).

Production does not run this branch or this compose file.

All commands are single lines, run on the VM, with `sudo`. The repository lives
at `/opt/revup`. Cloud-side steps (VM, firewall, addresses) are the owner's to
run; this document only says what they must achieve.

---

## 1. What the VM needs

| Need | Why |
|---|---|
| A static public IP, attached 1:1 to the VM | SIP and RTP are advertised with it (`EXTERNAL_SIP_IP` / `EXTERNAL_RTP_IP`) |
| The VM must **not** egress through a shared cloud NAT gateway | The carrier drops media whose source address is not the one in the SDP. Put the VM on a subnet outside the NAT gateway, or tag it to route straight to the internet |
| 8 vCPU / 16 GB or more | The compose file reserves 4 CPU / 8 GB for FreeSWITCH alone |
| Docker Engine with the compose plugin | — |

### Firewall

Open **only** this, and nothing else, to the VM:

| Port | Protocol | From | For |
|---|---|---|---|
| 5060 | UDP, TCP | the carrier's signaling ranges | SIP |
| 16384–49151 | UDP | the carrier's media ranges **and** the networks softphone users sit on | RTP (carrier legs and softphone media) |
| 8443 (and 8080 if you use plain http) | TCP | the networks portal users sit on | the UI — the only HTTP entry point (it proxies the API, the softphone WebSocket and Grafana) |
| 3478 | UDP, TCP | softphone users | TURN / STUN |
| 5349 | TCP | softphone users | TURN over TLS (only with a mounted certificate) |
| 49160–49200 | UDP | softphone users | TURN relay ports |

Keep **closed** from outside the VM: 8088 (API), 8082 and 8083 (mod_verto),
8021 (FreeSWITCH Event Socket), 5080 and 5090 (FreeSWITCH SIP), 5432 / 6432 /
6433 (PostgreSQL / PgBouncer / replica), 6380 (Redis), 9000 / 9001 (MinIO),
9060 / 9061 (HEP), 3000 (Grafana), 3100 (qryn). The compose file publishes the
container ports among these on `127.0.0.1` only; the FreeSWITCH ones are
host-network listeners and rely on the firewall and on FreeSWITCH's own ACLs.

---

## 2. The `.env` file

```
sudo cp /opt/revup/.env.test.example /opt/revup/.env
```

Edit `/opt/revup/.env` and replace every `REPLACE_...` value. The template
explains each variable. The points that matter most:

- **`SBC_INTERNAL_IP` is this VM's own NIC (internal) address** — not
  `127.0.0.1`, not the public IP. Find it with:
  ```
  ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p'
  ```
  FreeSWITCH binds its SIP and softphone listeners on that address and never on
  loopback; Kamailio and FreeSWITCH recognise each other by it. `FREESWITCH_IP`,
  `SBC_PROXY_IP`, `INTERNAL_SUBNET` and `VERTO_PROXY_TARGET` default to values
  derived from it — leave them unset.
- **Secrets**: `openssl rand -hex 32` each, hex only. Enter them without echoing
  them into your shell history, for example:
  ```
  read -rsp 'value: ' V; echo; sudo sed -i "s|^JWT_SECRET_KEY=.*|JWT_SECRET_KEY=$V|" /opt/revup/.env; unset V
  ```
- **`INGEST_SHARED_SECRET`** must be at least 32 characters. FreeSWITCH does not
  start with a shorter one.
- **`POSTGRES_PASSWORD` on an existing database**: the database keeps the
  superuser password it was first created with. On a VM that already has data,
  keep the value it has today. `DB_FS_PASSWORD` and `DB_API_PASSWORD` are applied
  to their roles on every start, so those can be new.

### Moving an existing sandbox `.env` to this layout

| Old line | Now |
|---|---|
| `FREESWITCH_IP=127.0.0.1`, `SBC_INTERNAL_IP=127.0.0.1`, `SBC_PROXY_IP=127.0.0.1`, `SBC_PROXY_IP_FAILOVER=127.0.0.1` | Delete all four and add `SBC_INTERNAL_IP=<this VM's NIC IP>` |
| `API_PORT=8088` | Delete. The API is published on `127.0.0.1:${API_PUBLISH_PORT}` (default 8088) and FreeSWITCH is pointed at it automatically |
| `FREESWITCH_ESL_PASSWORD=...` and `ESL_PASSWORD=...` | Keep only `ESL_PASSWORD` |
| `VERTO_WS_URL=wss://<ip>:8083` | Delete (or set `wss://<ui host>:8443/ws/verto/`). The softphone never connects to 8083 |
| `FS_PUBLIC_IP`, `TURN_HOST` | Optional; both default to `EXTERNAL_SIP_IP` |
| — | Add `DB_FS_PASSWORD`, `DB_API_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`, `BOOTSTRAP_ADMIN_EMAIL`, `BOOTSTRAP_ADMIN_PASSWORD` |

### mod_audio_stream commit (build argument)

The FreeSWITCH image builds every source from a pinned commit. `mod_audio_stream`
takes its commit from `MOD_AUDIO_STREAM_REF` in `.env`; `.env.test.example`
carries the commit this branch was build-tested with (2026-12-02). Keep that
line when you copy the template. Without it the build stops with instructions.

### Object-storage image

`docker-compose.yml` uses the MinIO image already on the VM. A host that does
not have it may be refused an anonymous pull of `minio/minio`; in that case set
`MINIO_IMAGE` in `.env` to a MinIO image you can pull.

---

## 3. Start or update

Updating recreates the containers: **calls in progress are dropped.** Do it in a
quiet moment.

```
sudo git -C /opt/revup pull
```
```
sudo docker compose -f /opt/revup/docker-compose.yml up -d --build
```

The FreeSWITCH image takes several minutes to build the first time (and after a
change to its Dockerfile). If `docker compose` stops with
`set SOME_VARIABLE`, that variable is missing from `.env`.

If FreeSWITCH restarts in a loop after an update, an old process may still hold
its ports (host networking):

```
sudo docker compose -f /opt/revup/docker-compose.yml stop freeswitch; sudo killall -9 freeswitch; sudo docker compose -f /opt/revup/docker-compose.yml up -d freeswitch
```

### Updating a VM that already has a database (once, for the 2026-12 update)

A database that already exists does not re-run the init scripts, so three
things are done by hand, in this order. Do them BEFORE the `up -d --build`
above (the database container can stay up while you do).

1. Apply the new schema scripts (each is safe to run again):
   ```
   sudo docker exec -i voip-postgres sh -c 'for f in /docker-entrypoint-initdb.d/3[4-9]_*.sql /docker-entrypoint-initdb.d/4[0-7]_*.sql; do echo "== $f"; psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q -f "$f" || exit 1; done; echo ALL-APPLIED'
   ```
   Expect one `== ...` line per script (14 of them) and `ALL-APPLIED` at the end.
   If the container was started from an older checkout and the files are not
   there yet, run `sudo git -C /opt/revup pull` first.
2. Retire the three logins that older versions seeded with a published
   password. This demotes and disables them; nothing is deleted:
   ```
   sudo docker exec -i voip-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "UPDATE users SET role = '"'"'user'"'"', status = '"'"'disabled'"'"', password_hash = '"'"'!'"'"' WHERE email IN ('"'"'admin@customvoip.com'"'"', '"'"'support@granite.com'"'"', '"'"'ucaas@customvoip.com'"'"')"'
   ```
   Expect `UPDATE 3` (or fewer if some were already removed). If one of these
   was the only administrator, the API now creates a new one at its next start
   from `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD`.
3. Everyone signs in again after the update (older session tokens are refused),
   and every softphone gets a new credential automatically at its next sign-in.
   Voicemail PINs that were still the old default were replaced with random
   ones by script 42; set a new PIN from the mailbox settings.

### Users

No database script creates a login. The API creates the first administrator at
startup from `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` when no
administrator exists. Sign in with it and change the password.

The sandbox tenants and their test users are created by
`scripts/sandbox/create_test_users.py`, with a password you type; the header of
that file has the exact command.

---

## 4. Check the result

Each line is independent. `$ESL_PASSWORD` inside the quotes is expanded in the
container, not on the host.

```
sudo docker compose -f /opt/revup/docker-compose.yml ps
```
```
sudo docker logs voip-freeswitch 2>&1 | grep -E 'entrypoint:' | tail -20
```
```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "sofia status"'
```
Both profiles (`internal`, `external`) must show `RUNNING`.

Kamailio configuration syntax (wait for the entrypoint to finish templating
first; without the pause the check reads a half-rendered file):
```
sleep 20; sudo docker exec voip-kamailio kamailio -c -f /etc/kamailio/kamailio.cfg
```
```
sudo docker exec voip-kamailio kamcmd dispatcher.list
```
The FreeSWITCH destination in group 1 must be active (flags `AP`).

FreeSWITCH configuration (reports the file and line of an XML error):
```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "reloadxml"'
```
```
sudo docker logs voip-freeswitch 2>&1 | grep -iE 'error|crit' | grep -viE 'mod_local_stream' | tail -40
```

Who FreeSWITCH accepts SIP from — must print `true` for the NIC address and
`false` for anything else (try `127.0.0.1`):
```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "acl <NIC_IP> trusted"'
```

Softphone directory (replace the extension and customer id with a real pair;
the answer must be `true`):
```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "user_exists id 2001 customer_2.voiceplatform.local"'
```

API health (loopback only):
```
curl -s http://127.0.0.1:8088/health
```

TURN relay policy as started:
```
sudo docker logs voip-coturn 2>&1 | grep coturn-entrypoint
```

Media hairpin rule (present when `MEDIA_HAIRPIN_DNAT=true`):
```
sudo iptables -t nat -S OUTPUT | grep 16384
```

### Calls to make

1. **Inbound carrier call** to a sandbox number → two-way audio. One-way or no
   audio means the VM is egressing through a NAT gateway or `EXTERNAL_*_IP` is
   wrong.
2. **Call forwarding** to an outside number → the far end rings and answers.
3. **Softphone**: sign in to the portal as a user with an extension, open the
   softphone, call another extension, then call an outside number. The outside
   call presents the number assigned to the extension; an extension without an
   assigned number cannot call out.
4. **Softphone on a restrictive network** (or with the browser forced to relay
   candidates only) → media through TURN.
5. **Meeting room**: `*88<room>`; for a room with a PIN, `*88<room>*<pin>`.
6. **911 from a softphone** → an announcement and a hangup, no carrier leg
   (`SANDBOX_BLOCK_911=true`). **933** reads back the callback number and
   location.
7. **SIP ladder** for one of the calls in the portal's troubleshooting page.
8. A **recording** and a **voicemail** appear in the portal and play.

---

## 5. How the single-host addressing works

- Kamailio listens on the public IP (carrier-facing; the entrypoints add that
  address to `lo`, because a cloud VM with a 1:1 public IP does not own it) and
  on the NIC address (FreeSWITCH-facing).
- FreeSWITCH listens on the NIC address: SIP 5080 (from the SBC) and 5090 (to
  the SBC), mod_verto 8082. It accepts SIP **only** from the SBC's address.
- Kamailio lets a request use the carrier bridge only when it comes from
  FreeSWITCH's address **and** a FreeSWITCH SIP port — not from "anything on the
  internal network".
- FreeSWITCH reaches the API at `127.0.0.1:${API_PUBLISH_PORT}`; the API reaches
  the FreeSWITCH Event Socket through `host.docker.internal`, and FreeSWITCH
  admits it by the API container's fixed address.
- The browser softphone connects to `wss://<ui>/ws/verto/`; nginx in the UI
  container terminates TLS and proxies to mod_verto on the NIC address.
- coturn relays only to FreeSWITCH's public media address. Because coturn and
  FreeSWITCH share the host, the FreeSWITCH entrypoint adds one NAT rule that
  delivers those packets to the NIC address FreeSWITCH's RTP sockets use.

`TEST_MODE=true` in `.env` makes every outbound attempt answer with a tone
instead of reaching the carrier.

---

## 6. Optional parts

**SIPp runner** — add `COMPOSE_PROFILES=sipp` and
`SIPP_SERVICE_URL=http://sipp:8001` to `.env`, then:
```
sudo docker compose -f /opt/revup/docker-compose.yml up -d --build sipp api
```
See `docker/sipp/scenarios/README.md`.

**Payphone (the x402 payments demo in the portal)** — a tab for platform
administrators that runs the demo in `demos/x402` (test network only, simulated
calls). The demo is its own compose project; the API needs `PAYPHONE_URL` and
`PAYPHONE_ADMIN_TOKEN` in `.env` and is then recreated alone. Every step, in
order, with the expected output: `demos/x402/DEPLOY.md` (sections 2 to 4).
Both variables empty = the tab says it is not set up.

**Read replica of the shared number inventory** — see `infra/replica/README.md`:
```
sudo docker compose -f /opt/revup/docker-compose.yml --profile replica up -d --build postgres-replica
```

**Build-a-Bot (off by default)** — the live voice bots (`docs/BUILD_A_BOT_ENGINE.md`).
Nothing below is needed unless bots are tried on this sandbox.

1. Owner steps in Google Cloud (not run by agents; replace the placeholders). The
   bots use Vertex AI in the project named in `BAB_PROJECT`, with the VM's own
   service account (no key):
   - enable the API: `gcloud services enable aiplatform.googleapis.com --project <BAB_PROJECT>`
   - grant the VM's service account the Vertex AI user role:
     `gcloud projects add-iam-policy-binding <BAB_PROJECT> --member=serviceAccount:<the VM's service account email> --role=roles/aiplatform.user`
   - the VM's access scopes must allow it (`cloud-platform`); check with
     `gcloud compute instances describe <VM name> --zone <zone> --format="value(serviceAccounts[0].scopes)"`
     (changing scopes needs the VM stopped);
   - the VM needs outbound HTTPS to `<BAB_LOCATION>-aiplatform.googleapis.com`.
2. In `.env` (FreeSWITCH side, then the API side):
   ```
   BAB_ENABLED=true
   BAB_PROJECT=<the project id>
   BOTS_ENABLED=true
   ```
   Optional: `BAB_LOCATION` (us-east1), `BAB_MODEL`, `BAB_CONFIRM_ROUTING`, and for
   emailed collections `SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` /
   `SMTP_PASSWORD` / `SMTP_FROM` (empty = nothing is emailed; the details stay in
   the product). Keep `BAB_DIR` at its default: compose mounts the tmpfs there.
3. Rebuild FreeSWITCH (the audio module and Python are in the image) and restart
   the API. Calls in progress are dropped:
   ```
   sudo docker compose -f /opt/revup/docker-compose.yml up -d --build freeswitch api
   ```
4. Check (each line; expected results in `docs/BUILD_A_BOT_ENGINE.md`, "VM checks"):
   ```
   sudo docker logs voip-freeswitch 2>&1 | grep -m1 'Build-a-Bot'
   ```
   ```
   sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "global_getvar bab_enabled"'
   ```
   ```
   sudo docker exec voip-freeswitch python3 -B -P /usr/local/freeswitch/scripts/bab/run.py probe
   ```
   The last one must say `setup: ACCEPTED`. A `403` at connect or `closed 1008`
   at setup is the permission, the scope or the model name.
5. Entitle a customer (the Build-a-Bot switch on the customer's account page, as
   a platform administrator), build a bot, and from a softphone of that customer
   dial `*268<bot id>` (the "Try it" step shows it).

To switch it off again: `BAB_ENABLED=false` (and `BOTS_ENABLED=false`), then
`sudo docker compose -f /opt/revup/docker-compose.yml up -d freeswitch api`.
Bot numbers are then answered with a rejection (603), never routed elsewhere.

**What this single host does not exercise** — the multi-VM SBC path (load
balancer, two SBCs, cross-SBC in-dialog routing). That path is covered by
`tests/lessons/` and by the per-VM compose files.
