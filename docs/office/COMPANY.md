# Ofis yapısı — kim, hangi model, neden

Kaynak: Artificial Analysis Intelligence Index v5.0.2 (artificialanalysis.ai/leaderboards/models, 30 Kasım 2026).
Görev başı maliyet API fiyatıyla ölçülmüş; abonelikte kullanım payını aynı oranda tüketir.

## Eldeki modeller (abonelikler: Claude, OpenAI, Google AI Pro Hindistan; Fable kullanılmıyor)

| Model | Abonelik | Endeks | Görev başı | Süre | Not |
|---|---|---|---|---|---|
| GPT-6.2 Astra | OpenAI | **62** | $4.00 | 17.0 dk | Eldeki en güçlü; Opus'tan iyi ve 2,5 kat ucuz |
| Claude Opus 5.5 | Claude | 59 | $10.04 | 24.7 dk | Claude aboneliğinin en güçlüsü; Munder'ın yönetici için önerdiği motor |
| GPT-6.2 Sol | OpenAI | 57 | **$1.01** | **10.8 dk** | En iyi fiyat/performans |
| Claude Sonnet 5.5 | Claude | 55 | $10.02 | 30.9 dk | Sol'dan zayıf, 10 kat pahalı: **kullanılmıyor** |
| Gemini 4 Hydrogen | Google | 54 | $3.16 | 14.5 dk | Google planındaki tek model; hızlı |

## Ekip

| Ajan | Model | Neden |
|---|---|---|
| **Batuhan** (yönetici) | Claude Opus 5.5 | Ofisi yürüten, takılanı çözen. Munder'ın hive'ı en iyi Claude ile çalışıyor; Claude aboneliğini değerlendirir |
| **Teknik Lider** | GPT-6.2 Astra | En kritik kararlar (B-47 kök nedeni, sıradaki deneme, PR tasarımı) eldeki en güçlü modelde |
| **PR Mühendisi** | GPT-6.2 Sol | Hacimli iş (kod) en ucuz güçlü modelde |
| **Gözden Geçiren** | Claude Opus 5.5 | OpenAI'nin yazdığı kodu başka firmanın modeli inceler; Claude Code'un `/code-review` ve `/simplify` becerileri burada |
| **Mac Operatörü** | GPT-6.2 Sol | RX16'da derleme, kurulum, kayıt okuma; prosedür işi, ucuz ve hızlı |
| **Araştırmacı** | Gemini 4 Hydrogen | Asıl depo, issue/PR'lar, Mesa/amdgpu ve web takibi, uzun kayıt özetleri. Lider'in bağlamını boşaltır; Google planını değerlendirir |

Dağılım: Claude 2 ajan (yönetici + inceleme), OpenAI 3 ajan (lider + kod + operatör), Google 1 ajan (araştırma).

## Kalite ve bağlam

- **Graphify** (Claude `/graphify`, Codex `$graphify`, Gemini): kod tabanı grafiği; geniş soruda dosya okumak yerine.
- **Kalite kapısı**: PR Mühendisi `make test` + kendi diff'ini temizler; Gözden Geçiren `/code-review` ve `/simplify`
  çalıştırır, ACCEPT vermeden dal ilerlemez.
- **clangd LSP** (Claude ajanları): C/C++/Objective-C'de tanım/referans.
- **Munder context kuralları** (clear/compact): açık.
