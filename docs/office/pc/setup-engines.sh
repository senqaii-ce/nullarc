#!/usr/bin/env bash
# Office PC: engine settings the office needs (run once; safe to run again).
# - Codex: drop any read-only sandbox line, allow network inside the workspace-write sandbox (git fetch/push, gh).
# - Gemini CLI: read AGENTS.md as well as GEMINI.md, so the reviewer sees the office rules.
set -euo pipefail
command -v jq >/dev/null || { echo "jq yok: sudo pacman -S jq"; exit 1; }
C="$HOME/.codex/config.toml"; mkdir -p "$HOME/.codex"; touch "$C"; cp "$C" "$C.bak-$(date +%Y%m%d-%H%M%S)"
{ grep -v '^sandbox_mode *= *"read-only"' "$C" || true; } > "$C.tmp" && mv "$C.tmp" "$C"
if grep -q '^\[sandbox_workspace_write\]' "$C"; then
  grep -q '^network_access *= *true' "$C" || echo "UYARI: $C içinde [sandbox_workspace_write] var; altına network_access = true ekle"
else
  printf '\n[sandbox_workspace_write]\nnetwork_access = true\n' >> "$C"
fi
G="$HOME/.gemini/settings.json"; mkdir -p "$HOME/.gemini"; [ -f "$G" ] || echo '{}' > "$G"
jq empty "$G" || { echo "$G bozuk; elle düzelt"; exit 1; }
cp "$G" "$G.bak-$(date +%Y%m%d-%H%M%S)"
jq '.context.fileName = ((((.context.fileName // []) | if type == "string" then [.] else . end) + ["AGENTS.md", "GEMINI.md"]) | unique)' "$G" > "$G.tmp" && mv "$G.tmp" "$G"
echo "codex: $(grep -c network_access "$C") ağ satırı · gemini: $(jq -c .context.fileName "$G")"
