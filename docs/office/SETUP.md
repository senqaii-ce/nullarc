# Munder Difflin ofis kurulumu (PC, adım adım)

Ofis: yönetici **Batuhan** + 4 kalıcı ajan, üç aboneliğe dağıtılmış (Claude, OpenAI, Google). Kim, hangi model,
neden (Artificial Analysis endeksine göre): `COMPANY.md`.

## 1. PC hazırlığı (terminal, bir kez)

```
sudo pacman -S --needed jq clang
cd ~/nullarc && git pull
git worktree add ~/nullarc-lead   --detach HEAD
git worktree add ~/nullarc-review --detach HEAD
[ -d ~/nullarc-pr ] || git worktree add ~/nullarc-pr -b rx16-mesboot-layout upstream/main
bash ~/nullarc/docs/office/pc/apply-settings.sh
bash ~/nullarc/docs/office/pc/setup-engines.sh
graphify install
graphify install --platform codex
graphify install --platform gemini
gemini   # bir kez aç, Google hesabınla giriş yap, çık
```

- `apply-settings.sh`: Claude sandbox'ını kapatır, clangd eklentisini açar, tehlikeli komutlar için yasak listesi
  ekler. Eski ayar dosyasının yedeğini alır.
- `setup-engines.sh`: Codex'in sandbox içinde ağa çıkmasına izin verir (git/gh için), salt-okunur satırını siler;
  Gemini'nin `AGENTS.md`'yi okumasını sağlar.

## 2. Yönetici: Batuhan (Configuration ekranı)

- Role: `Ofisi yönetir, akışı yürütür, kritik kararları sahibine sorar. Kurallar: ~/nullarc/docs/office/roles/orchestrator.md ve ~/nullarc/AGENTS.md`
- Restart command: `claude --model claude-opus-5-5 --permission-mode bypassPermissions`
- Can start temps on its own: **kapalı** · Can add lasting agents on its own: **kapalı**
- **Restart Batuhan**.

## 3. Ajanlar (her biri için **Add an agent**; Isolation işaretli **olmasın**)

| Ad | Avatar | Command | Folder |
|---|---|---|---|
| Teknik Lider | Michael | `claude --model claude-fable-5-2 --permission-mode bypassPermissions` (Fable listede yoksa `claude-opus-5-5`) | `~/nullarc-lead` |
| PR Mühendisi | Jim | Provider **Codex**, model **GPT-6.2 Sol**: `codex --model gpt-6.2-sol -a never -s workspace-write` | `~/nullarc-pr` |
| Gözden Geçiren | Oscar | Provider **Gemini CLI**, model **Gemini 4 Carbon** (Munder'ın önerdiği komut kalsın) | `~/nullarc-review` |
| Mac Operatörü | Dwight | `claude --model claude-sonnet-5-5 --permission-mode bypassPermissions` | `~/nullarc` |

Role alanları:
- Teknik Lider: `Ofisin teknik kararlarını verir: B-47 kök neden, sıradaki deneme, PR tasarımı. Talimatlar: docs/office/roles/tech-lead.md`
- PR Mühendisi: `Teknik Lider'in spesifikasyonlarını kodlar, testli PR hazırlar. Talimatlar: ~/nullarc/docs/office/roles/pr-engineer.md`
- Gözden Geçiren: `Dalları ve planları inceler; kod değiştirmez. Talimatlar: docs/office/roles/reviewer.md`
- Mac Operatörü: `RX16'ya SSH ile bağlanan tek ajan: derleme, kurulum, kayıt, test. Talimatlar: docs/office/roles/mac-operator.md`

Önceden eklediğin ajanların Command ve Folder alanlarını bu tabloya göre düzelt, **Restart** et.

## 4. İlk mesajlar

- Batuhan: `orchestrator.md, COMPANY.md ve WORKFLOW.md'yi oku. Ofiste dört kalıcı ajan var. Akışı sen yürüt: Teknik Lider'den B-47 ve PR planı için sıradaki adımı iste.`
- Her ajana: `~/nullarc/AGENTS.md, ~/nullarc/docs/office/COMPANY.md, ~/nullarc/docs/office/WORKFLOW.md ve ~/nullarc/docs/office/roles/ altındaki kendi rol dosyanı oku; Batuhan'dan iş bekle.` (PR Mühendisi'nin klasörü asıl deponun kopyası, bu dosyalar orada yok; bu yüzden tam yol.)

## 5. Kapanış

- Mac'teki Munder'ı kapat ve Giriş Öğeleri'nden kaldır.
- Mac'teki eski Claude oturumunu kapat; Mac'e yalnızca Mac Operatörü bağlanır.
