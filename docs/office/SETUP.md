# Munder Difflin ofis kurulumu (PC, adım adım)

Ofiste yönetici klon **Batuhan** (Munder'ın orkestratörü) ve 3 kalıcı ajan olacak. Her ajanın tek işi var:

| Ajan | Motor | Çalışma klasörü | İşi |
|---|---|---|---|
| Mac Operatörü | Claude Code | `~/nullarc` | RX16'ya SSH ile bağlanan tek ajan: derler, kurar, kayıt okur, test yürütür |
| PR Mühendisi | Claude Code | `~/nullarc-pr` | Asıl depoya gidecek PR'ları hazırlar; Mac'e dokunmaz |
| Gözden Geçiren | Codex | `~/nullarc` | Salt-okunur inceler; hiçbir şey yazmaz |

## 1. Hazırlık (PC terminali)

```
cd ~/nullarc && git pull
git worktree add ~/nullarc-pr -b rx16-mesboot-layout upstream/main
```

Codex'i salt-okunur yapmak için `~/.codex/config.toml` dosyasına şu satırı ekle (dosya yoksa oluştur):

```
sandbox_mode = "read-only"
```

## 2. Yönetici klonun (Batuhan) ayarları (Munder > Settings)

- **Orkestratör yeni ajan / temp açabilir** seçeneklerini kapat.
- **Triggers (Automations)**: zamanlanmış görev olmasın. Context kuralları (clear/compact) açık kalabilir.
- Batuhan'a (yönetici klon) ilk mesaj olarak şunu gönder:
  > `~/nullarc/docs/office/roles/orchestrator.md` dosyasını oku ve bu ofisin kuralı olarak uygula.

## 3. Ajanları ekle (her biri için **Add an agent**)

Her ajanda: bir yüz seç, **Name** ve **Role** alanlarına aşağıdakini yaz, **Engine**, **Model** ve **Folder** seç.

**Mac Operatörü**
- Name: `Mac Operatörü`
- Role: `RX16 Mac operatörü. Talimatlar: docs/office/roles/mac-operator.md`
- Engine: Claude Code · Model: en güçlü model (Opus) · Folder: `~/nullarc`

**PR Mühendisi**
- Name: `PR Mühendisi`
- Role: `Asıl depoya PR hazırlar. Talimatlar: ~/nullarc/docs/office/roles/pr-engineer.md`
- Engine: Claude Code · Model: en güçlü model (Opus) · Folder: `~/nullarc-pr`

**Gözden Geçiren**
- Name: `Gözden Geçiren`
- Role: `Salt-okunur inceleme. Talimatlar: docs/office/roles/reviewer.md`
- Engine: Codex · Model: varsayılan · Folder: `~/nullarc`

## 4. Her ajana ilk mesaj (ajana tıkla, terminaline yaz)

- Mac Operatörü: `AGENTS.md, docs/office/HANDOFF.md, docs/office/WORKFLOW.md ve docs/office/roles/mac-operator.md dosyalarını oku. Sonra Mac'e ssh ile bağlanıp sadece okuma yaparak durumu özetle (açılış, GPU modu, son guard satırları). Hiçbir şey değiştirme.`
- PR Mühendisi: `~/nullarc/AGENTS.md, ~/nullarc/docs/office/HANDOFF.md, WORKFLOW.md ve roles/pr-engineer.md dosyalarını oku. Sonra HANDOFF'taki PR 1'e (mesboot layout) başla; bitince Gözden Geçiren'e gönder.`
- Gözden Geçiren: `AGENTS.md ve docs/office/roles/reviewer.md dosyalarını oku ve bekle; inceleme istekleri PR Mühendisi'nden gelecek.`

## 5. Kapanış

- Mac'teki Munder'ı kapat ve Mac'in Giriş Öğeleri'nden kaldır.
- Mac'teki eski Claude oturumunu kapat; bundan sonra Mac'e yalnızca Mac Operatörü bağlanır.
