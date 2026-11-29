# Ofis yapısı — kim, hangi model, neden

Kaynak: Artificial Analysis Intelligence Index v5.0.2 (artificialanalysis.ai/leaderboards/models, 30 Kasım 2026'da
okundu). "Görev başı maliyet" API fiyatıyla ölçülmüş; abonelikte de kullanım payını aynı oranda tüketir.
Abonelikler: Claude, OpenAI (ChatGPT), Google AI Pro (Hindistan; Gemini 4 Neon bu planda yok).

| Ajan | Motor | Model | Endeks | Görev başı | Süre | Neden |
|---|---|---|---|---|---|---|
| Batuhan (yönetici) | Claude Code | Opus 5.5 | 59 | $10.04 | 24.7 dk | Munder'ın en iyi desteklediği yönetici motoru; akış güvenilirliği |
| Teknik Lider | Claude Code | Fable 5.2 | **65** (1.) | $26.54 | 40.6 dk | Listenin en iyisi. Az sayıda ama en kritik karar: B-47 kök nedeni, sıradaki deneme, PR tasarımı |
| PR Mühendisi | Codex | GPT-6.2 Sol | 57 | **$1.01** | **10.8 dk** | En iyi fiyat/performans: Sonnet'ten (55, $10.02) güçlü ve ~10 kat ucuz, en hızlılardan. Zor PR'da GPT-6.2 Astra (62, $4.00) |
| Gözden Geçiren | Gemini CLI | Gemini 4 Carbon | 60 | $7.76 | 37.6 dk | Pro planındaki en güçlü Gemini; kodu yazan (OpenAI) ve tasarlayan (Anthropic) dışında üçüncü bir göz |
| Mac Operatörü | Claude Code | Sonnet 5.5 | 55 | $10.02 | 30.9 dk | Mac'e SSH ve ağ gerekir (Codex sandbox'ı ağı kısıtlar); Claude Code'un yasak listesi ve kuralları burada en sıkı uygulanır |

## Neden bu dağılım

- **Üç firma, üç bakış**: Anthropic tasarlar, OpenAI yazar, Google inceler. Aynı modelin kör noktası tekrar etmez.
- **Üç abonelik yük paylaşır**: Claude (yönetici, lider, operatör), OpenAI (kod), Google (inceleme). Hiçbir plan tek
  başına limite dayanmaz; Google planı boşta kalmaz.
- **Pahalı model az işe**: Fable 5.2 yalnız karar verir; hacimli iş (kod yazma) en ucuz güçlü modelde.
- Haiku ayrı ajan değil: Claude ajanları geniş aramaları Claude Code'un Explore alt ajanına yaptırır.

## Kalite ve bağlam araçları

- **Graphify**: kod tabanının bilgi grafiği; geniş sorularda dosya dosya okumak yerine (Claude `/graphify`, Codex
  `$graphify`). Bağlam tasarrufunun ana aracı.
- **Kalite kapısı**: PR Mühendisi `make test` + kendi diff'ini satır satır temizler; Gözden Geçiren "slop" (ölü kod,
  ilgisiz değişiklik, gereksiz soyutlama, kanıtsız iddia) için ayrıca bakar. Kernel/kext değişikliğinde Teknik Lider
  spesifikasyonu onaylar.
- **clangd LSP eklentisi** (Claude ajanları): C/C++/Objective-C'de tanım ve referans bulma.
- **Munder context kuralları** (clear/compact): açık kalır.

## Yetkiler

- Claude: `--permission-mode bypassPermissions`, sandbox kapalı (`pc/claude-settings.json`). Codex:
  `-a never -s workspace-write` + sandbox içinde ağ açık (`pc/setup-engines.sh`). Gemini: Munder'ın varsayılanı.
- Güvenlik ağı (Claude yasak listesi): zorla push, kök/ev dizini silme, PC'de sudo.
- Değişmeyen kapılar: Mac'te sudo senin şifrenle; GitHub'a gönderme ve Mac'e kurulum senin onayınla (Ask me).
