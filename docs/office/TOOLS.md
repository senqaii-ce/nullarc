# Office tools — what each agent has and how to use it

## Already installed on the office PC

| Tool | Who | Use |
|---|---|---|
| **Graphify** (codebase knowledge graph, local AST, no LLM cost) | Claude agents `/graphify`, Codex agents `$graphify` | Build once per working folder: `/graphify .` (Codex: `$graphify .`). Then ask it before reading files: callers, definitions, how components connect. Rebuild after large changes. Output `graphify-out/` stays untracked (`.git/info/exclude`). |
| **Munder capabilities** (MCP) | every agent | Fetch (web pages), Context7 (library docs), Sequential Thinking, Time |
| **Munder browser** `md-browser` | every agent | Pages that need a real browser; never sign-in, payment or download pages without Batuhan |
| **gh** (signed in as `senqaii-ce`) | PR engineer, researcher | Pushes to the fork, upstream issues/PRs (read); public actions only after gate 2 |
| **superpowers** plugin | Claude agents (Batuhan, reviewer) | Planning, systematic debugging, review checklists |
| **clangd** LSP plugin | Claude agents | Definitions/references in C/C++/Objective-C (limited on the PC: no macOS SDK headers) |
| `/code-review`, `/simplify` | reviewer (Claude) | Every branch review |
| SSH to the Mac, `sudo -n /usr/local/libexec/nullarc-office/restart` | Mac operator only | Builds, installs, logs, restarts |

## Reference sources (set up once by the researcher, read by everyone)

- `~/ref/linux-amd`: sparse clone of Linux `drivers/gpu/drm/amd` (current stable tag) — how amdgpu programs GMC/GFXHUB,
  MES, PSP, SMU, fault handling on GC 11.0.1 / Phoenix.
- `~/ref/mesa-amd`: sparse clone of Mesa `src/amd` (main) — RADV behaviour the Metal plugin relies on.
- A Graphify graph in each (`/graphify .` inside the folder).

Commands (researcher, PC):

```
mkdir -p ~/ref && cd ~/ref
git clone --filter=blob:none --sparse --depth 1 https://github.com/torvalds/linux linux-amd
git -C linux-amd sparse-checkout set drivers/gpu/drm/amd include/uapi/drm
git clone --filter=blob:none --sparse --depth 1 https://gitlab.freedesktop.org/mesa/mesa.git mesa-amd
git -C mesa-amd sparse-checkout set src/amd include
```

## First-time setup task (Batuhan assigns)

1. Researcher: the reference sources above, a graph in each, then a short note to Batuhan with their paths.
2. Every agent: `/graphify .` (Codex `$graphify .`) once in its own working folder; add `graphify-out/` to that
   checkout's `.git/info/exclude` (or the repo's common one) so it never gets committed.
