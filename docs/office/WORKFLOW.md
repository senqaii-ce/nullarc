# How work moves through the office

```
owner ──► Batuhan (orchestrator) ──► PR engineer ──► Reviewer ──► Batuhan ──► owner gate 1 (push/PR)
                                                                       │
                       owner gate 2 (install, restart) ◄── Mac operator ◄┘ build/test request
                                                              │
                                       BUGS.md + done ──► Batuhan ──► owner (one line) ──► next PR
```

## Handoff protocol (every agent, every time)

Agents talk only through the hive (Munder's mail). Never leave a result only in your own terminal.

- **Finishing a task**: write one message to your `outbox/` with `"to": "god"` (Batuhan), `"act": "done"`, a short
  `subject`, and a `body` with: what was done; where it is (branch, commit, file); what the next step is and which
  role should take it; anything the owner must decide.
- **Asking another agent**: `"act": "request"` to that agent's id (from the hive's `registry.json`), with a
  self-contained spec: goal, inputs (branch/commit/paths), what done looks like. The receiver answers with
  `"act": "done"` (or `"refuse"` with the reason) to the sender, copying Batuhan's work through him if he asked.
- **Needing the owner**: `"to": "god"`, `"act": "request"`, `"needs_human": true`. Batuhan puts it in **Ask me**.
- One message per event. Do not chat back and forth; two review rounds at most.

## Routing table (Batuhan applies it on every "done")

| Done by | Result | Batuhan sends next |
|---|---|---|
| owner / anyone | new goal or open question | request → Tech lead: decide the next step, write the spec |
| Tech lead | spec ready | request → PR engineer: implement spec S |
| PR engineer | branch ready (tests, /code-review, /simplify done) | request → Reviewer: review branch X |
| Reviewer | CHANGES NEEDED | request → PR engineer: fix the listed points (round 2 at most) |
| Reviewer | ACCEPT | Ask me → owner gate 1: approve push/PR of branch X with this text |
| owner | gate 1 yes | request → PR engineer: push and open the PR; then request → Mac operator: build X on the Mac, prepare the install with rollback |
| Mac operator | install prepared | Ask me → owner gate 2: approve install; owner restarts from the Apple menu |
| Mac operator | trial result in BUGS.md | one line to the owner; request → Tech lead: judge the result, decide the next step |
| anyone | blocked / refused | Ask me → owner with the reason |

Rules that never bend: one change per accelerated boot; no agent reboots the Mac or starts tests on its own; nothing
goes to GitHub without gate 1; nothing is installed without gate 2. Everything else: `AGENTS.md`.
