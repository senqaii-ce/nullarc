#!/usr/bin/env bash
# Office PC setup in one go (bash; works from fish too: `bash ~/nullarc/docs/office/pc/setup-pc.sh`). Safe to rerun.
set -uo pipefail
step() { printf '\n== %s\n' "$*"; }
step "paketler (sudo şifresi sorabilir)"
sudo pacman -S --needed --noconfirm jq clang uv github-cli || echo "UYARI: pacman başarısız"
cd "$HOME/nullarc" || { echo "~/nullarc yok"; exit 1; }
step "kaynaklar"
git fetch mac && git merge --ff-only mac/sleep-s4-ecreg || echo "UYARI: mac dalı birleştirilemedi"
git fetch upstream || echo "UYARI: upstream alınamadı"
step "ajan klasörleri"
for w in lead research review; do
  [ -d "$HOME/nullarc-$w" ] || git worktree add "$HOME/nullarc-$w" --detach HEAD
done
[ -d "$HOME/nullarc-pr" ] || git worktree add "$HOME/nullarc-pr" -b rx16-mesboot-layout upstream/main
git worktree list
step "Claude / Codex / Gemini ayarları"
bash "$HOME/nullarc/docs/office/pc/apply-settings.sh"
bash "$HOME/nullarc/docs/office/pc/setup-engines.sh"
step "Graphify"
uv tool install graphifyy >/dev/null 2>&1 || true
G=$(command -v graphify || echo "$HOME/.local/bin/graphify")
"$G" install && "$G" install --platform codex && "$G" install --platform gemini || echo "UYARI: graphify kurulumu"
step "GitHub girişi"
gh auth status >/dev/null 2>&1 && echo "gh: giriş yapılmış" || gh auth login
step "bitti"
