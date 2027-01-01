# How the agent guides in this repo are written

These rules keep every guide readable by any coding agent (Claude Code, Codex, Gemini, Copilot, Cursor) and by a new engineer. Follow them when you add or edit a guide.

## Where guides live

| File | What it is |
|---|---|
| `CLAUDE.md` (repo root) | The entry point. Rules, a map of the repo, and which guide to read for each kind of task. |
| `AGENTS.md`, `GEMINI.md` (repo root) | Symlinks to `CLAUDE.md`. One file, three names, so every agent finds it. |
| `docs/agents/*.md` | One guide per topic that spans components (telephony, GCP, deploy, testing, git). |
| `<directory>/CLAUDE.md` | The guide for the code in that directory. `AGENTS.md` beside it is a symlink to it. |
| `<directory>/docs/*.md` | Deep reference split out of a long directory guide (for example `docker/kamailio/docs/STIR.md`). The directory guide keeps the numbered heading as a short stub that states the rules and links here, so a citation such as "§8.13" still resolves. |
| `README.md` (repo root) | The same picture for a human engineer. |
| `docs/README.md` | Index of every design doc, contract, runbook and plan, with its status. |

Edit `CLAUDE.md`, never the symlink. A new directory guide needs its `AGENTS.md` symlink: `ln -s CLAUDE.md AGENTS.md`.

## Shape of a guide

Every guide opens with the same block, at most about 60 lines, so an agent can act after reading only that:

1. **Title and one sentence** saying what the component or topic is.
2. **`## Start here`** with these parts, in this order, each short:
   - **What it does**: three to six bullets.
   - **Key files**: a table of repo-relative paths and what each is for.
   - **Commands**: how to run, test and deploy it. Exact, copy-ready.
   - **Rules**: what must never or always be done here, each with its reason in a few words.
   - **Read next**: links to the sections below and to other guides, by task ("changing X → section Y").
3. **Reference sections** below that hold the detail.

A directory guide should be readable in one sitting. When a section grows past a few screens, move it to `<directory>/docs/` and leave a stub.

## Writing rules

- **Paths are repo-relative and complete**, in backticks: `docker/freeswitch/scripts/inbound_router.lua`, not "the router script". Add `:line` only for something that will not move.
- **Say the state of everything**: `LIVE`, `dark` (deployed, switched off), `built, not deployed`, `planned`, `retired`. Give the date it became so.
- **Only write what the code or config shows.** Check each claim against the file. If you cannot check it (live VM state, a carrier's behaviour), say where the claim comes from.
- **One fact, one home.** State a fact in the guide that owns it and link to it from the others. Do not copy tables between guides.
- **Short sentences. One idea per bullet.** A bullet longer than two lines becomes sub-bullets or a table.
- **Tables for lookups** (files, variables, IPs, commands). **Numbered lists for sequences.** Prose only to explain why.
- **Keep the hard-won knowledge.** Do not delete a lesson, a gotcha or a reason. Restructure it so it can be scanned: what breaks, why, the rule.
- **Keep stable anchors.** Section numbers and gotcha numbers that other files cite (for example "Gotcha 15", "kamailio §8.10") keep their numbers.
- **History goes last.** What changed and when belongs in a short dated list at the end of a guide, not mixed into the reference.
- **Never put secrets in a guide**, and never name another team's internal hostnames or vendors. This repository is public.
- Plain words. No emoji. No bold used as decoration: bold marks the one thing in a line the reader must not miss.
