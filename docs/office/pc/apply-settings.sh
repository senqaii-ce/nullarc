#!/usr/bin/env bash
# Merges docs/office/pc/claude-settings.json into ~/.claude/settings.json on the office PC (keeps everything else,
# adds the deny rules to any existing ones). Makes a timestamped backup first. Needs jq.
set -euo pipefail
S="$HOME/.claude/settings.json"
N="$(cd "$(dirname "$0")" && pwd)/claude-settings.json"
command -v jq >/dev/null || { echo "jq yok: sudo pacman -S jq"; exit 1; }
mkdir -p "$HOME/.claude"
[ -f "$S" ] || echo '{}' > "$S"
jq empty "$S" || { echo "$S bozuk; elle düzelt"; exit 1; }
cp "$S" "$S.bak-$(date +%Y%m%d-%H%M%S)"
jq -s '.[0] as $a | .[1] as $b | ($a * $b)
       | .permissions.deny = ((($a.permissions.deny // []) + ($b.permissions.deny // [])) | unique)' \
   "$S" "$N" > "$S.tmp"
mv "$S.tmp" "$S"
echo "tamam: $(jq -c '{sandbox, plugins: .enabledPlugins, deny: (.permissions.deny | length)}' "$S")"
