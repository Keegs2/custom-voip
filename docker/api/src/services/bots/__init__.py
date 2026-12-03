"""Build-a-Bot — the API side of the product (docs/BUILD_A_BOT_CONTRACT.md).

Layout (pure modules first; the DB-backed ones build on them):

  settings.py      environment switches (B1, B8, B9); an empty value is "unset"
  voices.py        the 30 voices of the live voice service (B4 /bots/voices)
  molds.py         the five molds: steps, fields, defaults, samples (B2)
  speech.py        how numbers, times and hours are said out loud
  validation.py    pure validation of a bot draft (B3 limits, B4 /validate)
  instructions.py  the versioned system text a live model follows (the product)
  compiler.py      pure ``compile_plan(draft, ctx, version) -> plan`` (B5) —
                   the ONLY writer of plans
  store.py         bots, versions, number bindings (PostgreSQL)
  conversations.py result ingest (B6) and the conversation / collection /
                   usage / do-not-call reads
  outbound.py      Operations Worker jobs and the dialling scheduler (B7)
  mailer.py        the email outbox and SMTP transport (B8)
  webhooks.py      the developer completion webhook
  retention.py     transcript purge
  engine.py        ``engine_ready`` (FreeSWITCH global ``bab_enabled`` over ESL)
  worker.py        the background loops (outbox, dialler, retention)
"""
