# How work moves through the office

The office runs on its own. Agents decide, act and fix their own problems; the owner is asked only at the three
gates below. Everything not listed there is decided inside the office.

## The only things that go to the owner (Ask me)

1. **Boot-critical changes on the Mac**: EFI files, `config.plist`, kernel collections (`kinst.sh`). The plan comes with
   a verified backup and a rollback; the owner says yes once, then the Mac operator does it.
2. **Public actions under the owner's name**: opening a PR, an issue or a comment on `luuumi-dev/nullarc`. Pushing
   branches to our fork `senqaii-ce/nullarc` needs no approval.
3. **Physical actions**: power-cycling a frozen Mac, plugging something in, a restart when no agent can restart it.

Everything else is autonomous: code, tests, reviews, local commits, pushes to the fork, builds on the Mac, deploying
the Metal plugin, reading logs, installing user-level tools, choosing the next trial, retrying after failures.

## Handoff protocol (every agent, every time)

- Agents talk only through the hive. A result that exists only in a terminal is not delivered.
- **Finishing**: one message to `"to": "god"` (Batuhan), `"act": "done"`, body: what was done; where (branch, commit,
  file, BUGS row); the next step and which role should take it.
- **Asking another agent**: `"act": "request"` to its id (hive `registry.json`) with a self-contained spec: goal,
  inputs, what done looks like. The answer is `"act": "done"` or `"refuse"` with the reason.
- **Blocked**: try two ways yourself first; then `"act": "request"` to Batuhan with what failed and what you tried.
  `needs_human: true` only for the three gates above.
- One message per event; two review rounds at most.

## Routing table (Batuhan applies it on every "done")

| Done by | Result | Batuhan sends next |
|---|---|---|
| owner / anyone | new goal or open question | request → Tech lead: decide the next step, write the spec |
| Tech lead | needs facts (upstream, issues, web, long logs) | request → Researcher |
| Researcher | findings | request → Tech lead with the findings |
| Tech lead | spec ready | request → PR engineer: implement spec S |
| PR engineer | branch ready (tests and self-review done) | request → Reviewer: review branch X |
| Reviewer | CHANGES NEEDED | request → PR engineer: fix the listed points (round 2 at most) |
| Reviewer | ACCEPT | request → PR engineer: push to the fork; request → Mac operator: build X on the Mac and run the trial in the spec |
| Mac operator | trial needs a boot-critical change | Ask me → owner gate 1 |
| Mac operator | trial result in BUGS.md | one line to the owner; request → Tech lead: judge the result, decide the next step |
| Tech lead | change proven on the RX16 | Ask me → owner gate 2: open the upstream PR with this text |
| anyone | stuck after two tries | Batuhan solves or reroutes; owner only for the three gates |

Rules that never bend: one change per accelerated boot; boot-critical changes only after gate 1; nothing public on
upstream without gate 2. Everything else: `AGENTS.md`.
