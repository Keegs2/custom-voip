# x402 demo: run it on the sandbox VM

Single-line commands, run on the sandbox VM with `sudo`, one at a time, in
order. The repository is at `/opt/revup`. The demo is its own compose project
(`x402-demo`).

The demo is used from the portal: sign in to Granite CRAG as a platform
administrator and open **Payphone**. The platform API reaches the demo over
the platform's own Docker bridge and keeps the demo's token, so there is no
token to type and no tunnel to open. The demo's own page behind an SSH tunnel
(end of section 4) stays as the fallback.

The only platform change in this document is two lines in `/opt/revup/.env`
and a recreate of the API container (section 4).

## 1. Get the code

```
cd /opt/revup && sudo git fetch origin && sudo git checkout unified && sudo git pull
```

## 2. One-time: wallets and settings

Three throwaway **test** wallets. None ever holds real funds.

```
sudo mkdir -p /opt/revup/secrets/x402 && sudo chmod 700 /opt/revup/secrets/x402
```
```
cd /opt/revup/demos/x402 && sudo docker compose build
```
```
sudo docker run --rm -v /opt/revup/secrets/x402:/keys -v /opt/revup/demos/x402/tools:/tools:ro --user 0 x402-demo-agent python /tools/new_wallet.py --key-file /keys/seller.key
```
```
sudo docker run --rm -v /opt/revup/secrets/x402:/keys -v /opt/revup/demos/x402/tools:/tools:ro --user 0 x402-demo-agent python /tools/new_wallet.py --key-file /keys/agent.key
```
```
sudo docker run --rm -v /opt/revup/secrets/x402:/keys -v /opt/revup/demos/x402/tools:/tools:ro --user 0 x402-demo-agent python /tools/new_wallet.py --key-file /keys/authorizer.key
```

Each prints an address only. Note the **seller** and **agent** addresses.
Then write the settings file (replace `<SELLER ADDRESS>`):

```
sudo sh -c 'umask 077; { echo "X402_PAY_TO=<SELLER ADDRESS>"; echo "X402_AGENT_PRIVATE_KEY=$(cat /opt/revup/secrets/x402/agent.key)"; echo "X402_RECEIVER_AUTHORIZER_KEY=$(cat /opt/revup/secrets/x402/authorizer.key)"; echo "X402_ADMIN_TOKEN=$(openssl rand -hex 24)"; echo "X402_BIND=172.28.0.1"; } > /opt/revup/demos/x402/.env'
```

`X402_BIND=172.28.0.1` publishes the demo on the platform bridge's host
address: the API container reaches it there, and nothing outside the VM does.

If the demo already ran here before the Payphone tab existed, its `.env` is
already written. Add the one line instead (prints nothing):

```
sudo sh -c 'grep -q "^X402_BIND=" /opt/revup/demos/x402/.env || echo "X402_BIND=172.28.0.1" >> /opt/revup/demos/x402/.env'
```
```
sudo grep -c '^X402_BIND=172.28.0.1$' /opt/revup/demos/x402/.env
```
Expect `1`.

Fund the **agent's address** with test USDC: open <https://faucet.circle.com>,
choose **Base Sepolia** and **USDC**, paste the agent address. About 5 test
USDC is plenty. No ETH and no approval transaction are needed.

## 3. Start the demo (simulated calls)

The platform stack must be running first: the address the demo binds to
belongs to its bridge.

```
ip -4 -o addr show | grep -c 'inet 172.28.0.1/'
```
Expect `1`. If it prints `0`, start the platform (`docs/TEST_VM_DEPLOY.md`,
section 3) and come back.

```
cd /opt/revup/demos/x402 && sudo docker compose up -d --build
```
Expect the last lines `Container x402-demo-service-1  Started` and
`Container x402-demo-agent-1  Started` (`Running` when nothing changed). After
adding `X402_BIND` to an existing `.env` this recreates both demo containers.
```
sudo docker compose -f /opt/revup/demos/x402/docker-compose.yml ps
```
Expect `service` and `agent` both `healthy`, and the service's port shown as
`172.28.0.1:8402->8402/tcp`.
```
curl -s http://172.28.0.1:8402/health
```
Expect `"ok":true`, schemes `exact`, `upto`, `batch-settlement`, driver
`simulated`. If `batch-settlement` is missing, `X402_RECEIVER_AUTHORIZER_KEY`
is not set.

## 4. Connect the portal (the Payphone tab)

Put the demo's address and token in the platform's `.env`. The token is copied
from the demo's `.env` without being shown; the command prints nothing and can
be run again safely:

```
sudo sh -c 'umask 077; sed -i "/^PAYPHONE_URL=/d;/^PAYPHONE_ADMIN_TOKEN=/d" /opt/revup/.env; { echo; echo "PAYPHONE_URL=http://172.28.0.1:8402"; echo "PAYPHONE_ADMIN_TOKEN=$(sed -n "s/^X402_ADMIN_TOKEN=//p" /opt/revup/demos/x402/.env)"; } >> /opt/revup/.env'
```
```
sudo sh -c 'grep -c "^PAYPHONE_URL=http://172.28.0.1:8402$" /opt/revup/.env; grep -c "^PAYPHONE_ADMIN_TOKEN=.\{24,\}$" /opt/revup/.env'
```
Expect `1` and `1` (the second counts the token line without showing it).

Recreate the API container, and only it. Calls in progress stay up; the portal
and FreeSWITCH's requests to the API fail for the few seconds it takes:

```
sudo docker compose -f /opt/revup/docker-compose.yml up -d --build --no-deps api
```
Expect `Container voip-api  Started`.
```
sudo docker inspect voip-api --format '{{.State.Health.Status}}'
```
Expect `healthy` (it says `starting` for the first seconds; run it again).
```
sudo docker exec voip-api curl -s -o /dev/null -w '%{http_code}\n' http://172.28.0.1:8402/health
```
Expect `200`: the API container reaches the demo.
```
sudo docker exec voip-api sh -c 'test -n "$PAYPHONE_URL" && test -n "$PAYPHONE_ADMIN_TOKEN" && echo set'
```
Expect `set`.

The tab itself is part of the portal. If the portal was not rebuilt since this
code was pulled, rebuild it too:

```
sudo docker compose -f /opt/revup/docker-compose.yml up -d --build --no-deps ui
```
Expect `Container voip-ui  Started`.

Now sign in to the portal as a platform administrator and open **Payphone**.
What the page can say instead of the demo:

| The page says | Meaning | Fix |
|---|---|---|
| Not set up | `PAYPHONE_URL` or `PAYPHONE_ADMIN_TOKEN` is empty or not usable in the API container | This section, from the top |
| Cannot reach the demo | The demo is stopped, or not published on `172.28.0.1` | Section 3 |
| The platform's token was refused (`payphone_misconfigured`) | The token in `/opt/revup/.env` is not the demo's | The first command of this section, then recreate the API container |

Only platform administrators see the tab; a customer's sign-in gets 403 from
every `/payphone` route. Each scenario run and each "Run billing now" is
written to the platform's admin audit log (`admin_audit_log`, actions
`payphone_agent_run` and `payphone_billing_run`).

To turn the tab off again, remove the two lines and recreate the API container:

```
sudo sed -i '/^PAYPHONE_URL=/d;/^PAYPHONE_ADMIN_TOKEN=/d' /opt/revup/.env
```
```
sudo docker compose -f /opt/revup/docker-compose.yml up -d --no-deps api
```

### Fallback: the demo's own page over an SSH tunnel

The demo still serves its own page, guarded by the token. From your computer:

```
ssh -L 8402:172.28.0.1:8402 <the sandbox VM>
```

Open <http://localhost:8402>. The sign-in token is the `X402_ADMIN_TOKEN`
line:

```
sudo grep X402_ADMIN_TOKEN /opt/revup/demos/x402/.env
```

(Without `X402_BIND` in the demo's `.env` the service listens on `127.0.0.1`
instead: use `8402:127.0.0.1:8402`, and the portal tab cannot reach it.)

## 5. What to test

In the Payphone tab (or on the demo's own page; both show the same things):

1. Header: the agent shows its test-USDC balance.
2. **Top up** $1: one transaction link (basescan); the prepaid balance rises.
3. **Capped call**, 60 seconds, talk 20: the call is rated at 20 seconds and
   that amount, not the ceiling, is settled in one transaction.
4. Capped call with simulated outcome "no answer": nothing is charged.
5. **Open-ended call**, talk 75: a deposit transaction, then vouchers with no
   transactions, then the call is rated and unused time credited. Settlement
   stays "pending".
6. **Run billing now**: one claim and one payout transaction; the call turns
   "settled". Automatic runs happen every 5 minutes.
7. Open-ended call with **Stop paying** ticked: the service ends the call a
   few seconds after the paid time runs out.
8. **Close channel**: the unspent deposit returns to the agent.

Steps 2, 3, 5, 6 and 8 are the first time these run against the live test
network; `docs/PAYMENTS.md` ("Not proven without the live test network")
lists what each one proves.

## 6. Real calls (optional)

Read `docs/TELEPHONY.md` first: sections 5 (settings), 6 (checks) and 7 (what
the platform does with the call record). A real call costs carrier minutes.
Add the `X402_ESL_*` and `X402_ALLOWED_DESTINATIONS` lines to `.env` as that
document says, then switch compose files:

```
cd /opt/revup/demos/x402 && sudo docker compose down && sudo docker compose -f docker-compose.esl.yml up -d --build
```
In this mode both demo containers use the host's network and the service
listens on `127.0.0.1` only, so the Payphone tab reports that it cannot reach
the demo. Use the demo's own page over the tunnel
(`ssh -L 8402:127.0.0.1:8402 <the sandbox VM>`) for real calls.

Back to simulated calls (and to the Payphone tab):
```
cd /opt/revup/demos/x402 && sudo docker compose -f docker-compose.esl.yml down && sudo docker compose up -d
```

## 7. Stop, logs, remove

```
sudo docker compose -f /opt/revup/demos/x402/docker-compose.yml logs --tail 100 service
```
```
cd /opt/revup/demos/x402 && sudo docker compose down
```
Close the channel from the Payphone tab before removing the data, or the deposit
stays in the channel until its withdrawal delay passes:
```
cd /opt/revup/demos/x402 && sudo docker compose down -v
```
