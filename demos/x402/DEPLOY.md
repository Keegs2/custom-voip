# x402 demo: run it on the sandbox VM

Single-line commands, run on the sandbox VM with `sudo`. The repository is at
`/opt/revup`. Nothing here touches the platform stacks: the demo is its own
compose project (`x402-demo`).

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
sudo sh -c 'umask 077; { echo "X402_PAY_TO=<SELLER ADDRESS>"; echo "X402_AGENT_PRIVATE_KEY=$(cat /opt/revup/secrets/x402/agent.key)"; echo "X402_RECEIVER_AUTHORIZER_KEY=$(cat /opt/revup/secrets/x402/authorizer.key)"; echo "X402_ADMIN_TOKEN=$(openssl rand -hex 24)"; } > /opt/revup/demos/x402/.env'
```

Fund the **agent's address** with test USDC: open <https://faucet.circle.com>,
choose **Base Sepolia** and **USDC**, paste the agent address. About 5 test
USDC is plenty. No ETH and no approval transaction are needed.

## 3. Start (simulated calls)

```
cd /opt/revup/demos/x402 && sudo docker compose up -d --build
```
```
sudo docker compose -f /opt/revup/demos/x402/docker-compose.yml ps
```
Expect `service` and `agent` both `healthy`.
```
curl -s http://127.0.0.1:8402/health
```
Expect `"ok":true`, schemes `exact`, `upto`, `batch-settlement`, driver
`simulated`. If `batch-settlement` is missing, `X402_RECEIVER_AUTHORIZER_KEY`
is not set.

## 4. Open the page

The service listens on the VM's loopback only. From your computer:

```
ssh -L 8402:127.0.0.1:8402 <the sandbox VM>
```

Open <http://localhost:8402>. The sign-in token is the `X402_ADMIN_TOKEN`
line:

```
sudo grep X402_ADMIN_TOKEN /opt/revup/demos/x402/.env
```

## 5. What to test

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
Back to simulated calls:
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
Close the channel from the page before removing the data, or the deposit
stays in the channel until its withdrawal delay passes:
```
cd /opt/revup/demos/x402 && sudo docker compose down -v
```
