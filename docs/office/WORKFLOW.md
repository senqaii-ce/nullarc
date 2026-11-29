# How work moves through the office

```
owner ──► Michael ──► PR engineer ──► Reviewer ──► owner approves push/PR
                │                                   │
                └──► Mac operator ◄── build/test ◄──┘  (owner approves install, clicks restart)
                          │
                          └──► BUGS.md (results) ──► Michael ──► owner (one line)
```

1. **Task in**: the owner tells Michael what to do. Michael picks the agent by role (`docs/office/roles/`).
2. **Code change**: PR engineer makes a branch on `upstream/main` with tests, sends it to the Reviewer.
3. **Review**: Reviewer answers ACCEPT or CHANGES NEEDED (two rounds at most).
4. **Owner gate 1**: the owner approves pushing and opening the PR (exact branch and text).
5. **Trial on the RX16**: Mac operator builds on the Mac, prepares the install with the current set as rollback,
   explains it; **owner gate 2**: the owner approves the install. The owner restarts from the Apple menu.
6. **Result**: Mac operator writes the facts into `BUGS.md`, Michael reports one line to the owner.

Rules that never bend: one change per accelerated boot; no agent reboots the Mac or starts tests on its own; nothing
goes to GitHub without gate 1; nothing is installed without gate 2. Everything else: `AGENTS.md`.
