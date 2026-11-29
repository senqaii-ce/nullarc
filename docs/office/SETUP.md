# Ofis kurulumu — en baştan (PC: CachyOS, Munder Difflin)

Ekip ve model gerekçeleri: `COMPANY.md`. Ofis kendi çalışır; sana yalnız üç kapı için sorar (`WORKFLOW.md`).

## 1. PC terminali (bir kez; tekrar çalıştırmak zararsız)

```
sudo pacman -S --needed jq clang uv
cd ~/nullarc && git fetch mac && git checkout sleep-s4-ecreg && git merge --ff-only mac/sleep-s4-ecreg
git fetch upstream
for w in lead research review; do [ -d ~/nullarc-$w ] || git worktree add ~/nullarc-$w --detach HEAD; done
[ -d ~/nullarc-pr ] || git worktree add ~/nullarc-pr -b rx16-mesboot-layout upstream/main
bash ~/nullarc/docs/office/pc/apply-settings.sh
bash ~/nullarc/docs/office/pc/setup-engines.sh
uv tool install graphifyy; graphify install; graphify install --platform codex; graphify install --platform gemini
gh auth status || gh auth login
```

- `apply-settings.sh`: Claude'un sandbox'ını kapatır, clangd eklentisini açar, yasak listesi ekler (zorla push,
  kök/ev silme, PC'de sudo). Eski ayarı yedekler.
- `setup-engines.sh`: Codex sandbox'ında ağı açar (git, gh, ssh), Gemini'ye `AGENTS.md`'yi okutur.
- `gh auth login`: ajanlar fork'a push edebilsin diye GitHub girişi (senin hesabın).
- Gemini'yi bir kez `gemini` yazarak aç, Google hesabınla giriş yap, çık.

## 2. Mac'te sudo kuralı (bir kez, sen istersen)

Mac Operatörü'nün senin şifren olmadan Mac'i yeniden başlatabilmesi ve onaylı betikleri çalıştırabilmesi için. Mac'teki
Claude oturumuna "sudo kuralını kur" de; `/etc/sudoers.d/nullarc-office` dosyasını kurar: yalnız `shutdown -r now` ve
`/usr/local/libexec/nullarc-office/` altındaki root'a ait betikler. EFI ve kernel değişikliği bunun dışında kalır.

## 3. Munder: yönetici Batuhan (Configuration)

- Role: `Ofisi yönetir, akışı yürütür, sorunları kendisi çözer; sahibine yalnız üç kapı için sorar. Kurallar: ~/nullarc/docs/office/roles/orchestrator.md ve ~/nullarc/AGENTS.md`
- Provider **Claude Code**, model **Opus 5.5**. Restart command: `claude --model claude-opus-5-5 --permission-mode bypassPermissions`
- **Can start temps on its own**: kapalı · **Can add lasting agents on its own**: kapalı
- Settings > Automations/Triggers: zamanlanmış görev yok; Context kuralları (clear/compact) açık.
- **Restart Batuhan**.

## 4. Munder: beş ajan (her biri **Add an agent**; **Isolation** işaretli olmasın)

| Ad | Avatar | Provider · Model | Command | Folder |
|---|---|---|---|---|
| Teknik Lider | Michael | Codex · GPT-6.2 Astra | `codex --model gpt-6.2-astra -a never -s workspace-write` | `~/nullarc-lead` |
| PR Mühendisi | Jim | Codex · GPT-6.2 Sol | `codex --model gpt-6.2-sol -a never -s workspace-write` | `~/nullarc-pr` |
| Gözden Geçiren | Oscar | Claude Code · Opus 5.5 | `claude --model claude-opus-5-5 --permission-mode bypassPermissions` | `~/nullarc-review` |
| Mac Operatörü | Dwight | Codex · GPT-6.2 Sol | `codex --model gpt-6.2-sol --dangerously-bypass-approvals-and-sandbox` | `~/nullarc` |
| Araştırmacı | Pam | Gemini CLI · Gemini 4 Hydrogen | Munder'ın önerdiği komut, model Gemini 4 Hydrogen | `~/nullarc-research` |

Role alanları (Briefing > Role):
- Teknik Lider: `Teknik kararlar: B-47 kök neden, sıradaki deneme, PR tasarımı. Talimatlar: ~/nullarc/docs/office/roles/tech-lead.md`
- PR Mühendisi: `Spesifikasyonu kodlar, testli dal hazırlar. Talimatlar: ~/nullarc/docs/office/roles/pr-engineer.md`
- Gözden Geçiren: `Dalları /code-review ve /simplify ile inceler, kod değiştirmez. Talimatlar: ~/nullarc/docs/office/roles/reviewer.md`
- Mac Operatörü: `RX16'ya SSH ile bağlanan tek ajan: derleme, kurulum, deneme, kayıt. Talimatlar: ~/nullarc/docs/office/roles/mac-operator.md`
- Araştırmacı: `Asıl depo, issue/PR, Mesa/amdgpu ve web takibi, kayıt özetleri. Talimatlar: ~/nullarc/docs/office/roles/researcher.md`

Goal alanı (hepsine aynı): `RX16'da her gün GPU ile kullanılabilen masaüstü: aynı sürümde 3 oturum × 2 saat, kanıtlı PR'larla.`

## 5. İlk mesajlar

- Her ajana (terminaline): `~/nullarc/AGENTS.md, ~/nullarc/docs/office/COMPANY.md, ~/nullarc/docs/office/WORKFLOW.md ve ~/nullarc/docs/office/roles/ altındaki kendi rol dosyanı oku; Batuhan'dan iş bekle.`
- Batuhan'a (Talk): `orchestrator.md, COMPANY.md, WORKFLOW.md ve HANDOFF.md'yi oku. Ofisi sen yürüt: Teknik Lider'e HANDOFF'taki durum ve PR planı üzerinden sıradaki adımı sor, akışı başlat. Bana yalnız üç kapı için gel.`

## 6. Kapanış

- Mac'teki Munder'ı kapat ve Mac'in Giriş Öğeleri'nden kaldır; ofis yalnız PC'de çalışır.
- Mac'teki eski Claude oturumunu kapat (önce 2. adımı yaptıysan).

## Bilmen gereken sınır

Mac hızlandırmalı açılışta donarsa (B-47) güç düğmesine basmak gerekir; bunu hiçbir ajan yapamaz. Ofis böyle bir
durumda sana tek satır yazar ("Mac dondu, güç düğmesiyle yeniden başlat") ve açılınca kaldığı yerden devam eder.
