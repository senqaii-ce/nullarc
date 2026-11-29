# Ofis yapısı — kim, hangi model, neden

Kural: karar veren ve hata yakalayan güçlü model, uygulayan ucuz model. Fiyatlar (1M token, giriş/çıkış) Claude
Code planındaki kullanım payını da aynı oranda tüketir: Fable 5.2 $8/$40 · Opus 5.5 $4/$20 · Sonnet 5.5 $2/$10 ·
Haiku 5.5 $0.10/$0.50. Codex, ChatGPT planından çalışır; Claude limitini tüketmez.

| Ajan | Model | Neden bu model | Klasör | Rol dosyası |
|---|---|---|---|---|
| Batuhan (yönetici) | Opus 5.5 | Akışı yönetir, kimin ne yapacağına karar verir; uzun bağlam ve muhakeme ister | `~/MacOS` | `roles/orchestrator.md` |
| Teknik Lider | Fable 5.2 (yoksa Opus 5.5) | En zor iş: B-47 kök nedeni, hangi denemenin yapılacağı. Az ama kritik iş, en güçlü model | `~/nullarc-lead` | `roles/tech-lead.md` |
| PR Mühendisi | Sonnet 5.5 | Spesifikasyona göre kod yazar; günlük kodlamada hızlı ve Opus'un yarı fiyatı | `~/nullarc-pr` | `roles/pr-engineer.md` |
| Mac Operatörü | Sonnet 5.5 | Prosedürle derleme, kurulum, kayıt okuma; analiz Teknik Lider'de | `~/nullarc` | `roles/mac-operator.md` |
| Gözden Geçiren | Codex (GPT, yüksek muhakeme) | Farklı firmanın modeli Claude'un kaçırdığını yakalar; Claude limitini harcamaz | `~/nullarc-review` | `roles/reviewer.md` |

Haiku ayrı ajan değil: ajanlar geniş aramaları Claude Code'un kendi Explore alt ajanına yaptırır (ucuz, bağlamı
şişirmez).

## Kalite ve bağlam araçları

- **Graphify**: kod tabanının bilgi grafiği. Geniş sorularda dosya dosya okumak yerine `/graphify` (Codex'te
  `$graphify`). Bağlam tasarrufunun ana aracı.
- **Claude Code'un yerleşik becerileri**: PR Mühendisi her dalı Gözden Geçiren'e vermeden önce `/code-review` ve
  `/simplify` çalıştırır (hata ve "slop" kod ayıklama).
- **clangd LSP eklentisi**: C/C++/Objective-C kodunda tanım ve referans bulma (kext'ler ve Metal eklentisi).
- **Munder context kuralları** (clear/compact): açık kalır; uzun oturumlar küçük tutulur.
- **İki farklı firmanın modeli**: Claude yazar, Codex inceler.

## Yetkiler

- Claude ajanları `--permission-mode bypassPermissions`, Codex `-a never -s workspace-write` (Munder varsayılanı):
  ajanlar sormadan çalışır, hive postası ve araç kurulumları engellenmez. Claude sandbox'ı kapalı
  (`pc/claude-settings.json`).
- Ek güvenlik ağı (`pc/claude-settings.json` deny listesi): zorla push, kök/ev dizini silme, PC'de sudo.
- Değişmeyen kapılar: Mac'te sudo senin şifrenle; GitHub'a gönderme ve Mac'e kurulum senin onayınla (Ask me).
