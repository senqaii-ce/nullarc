# RX16 PR 1 · Kurtarma-İncele

Tek seferlik, salt okunur inceleme. Çalışan Tahoe masaüstünden Tahoe Recovery
birimini (A7E7AF35-78C3-44AC-A47B-088242A58442) ve içindeki Tahoe görüntüsünü
salt okunur bağlar, kaydeder, yalnız kendi bağladıklarını ayırır. EFI, NVRAM,
çekirdek koleksiyonu ve Recovery içeriği değişmez. Yeniden başlatma yoktur.

## Paketi hazırla

İncelenmiş checkout'ta yetkisiz çalıştır:

```sh
python3 tools/rx16-trial/inspect_pr1.py seal-button "$REVIEWED_HELPER_SHA" "$STAGING/Kurtarma-Incele.command"
```

Düğmeyi `inspect_pr1.py`, `revert_pr1.py` ve `backup_pr1.py` ile aynı klasöre
koy. Düğme üç dosyanın SHA-256 özetini ve Command Line Tools Python 3.9
ikilisini denetler; biri tutmazsa yönetici penceresi açılmaz.

## Ön koşu (her düğme için kural)

Mac Operatörü, sahip tıklamadan önce, aynı klasörde SSH ile ve sudo olmadan:

```sh
bash Kurtarma-Incele.command --preflight
```

Ön koşu hiçbir şey bağlamaz ve masaüstüne yazmaz. Mühürleri, yardımcı araç
yollarını, çalışan sistemin Tahoe grubu (9C150647-174B-40AC-94D0-3E224A0656DC)
olduğunu, çalışan Data'nın bağlama tablosundaki kaydını, Recovery biriminin
aynı APFS kapsayıcıda, dahili, `Recovery` rollü ve bağlı olmadığını denetler.
Çıktı `Durum: ön koşu temiz` ve çıkış kodu 0 değilse sahip tıklamaz.

## Sahip tıklar

Sahip düğmeyi çift tıklar ve macOS yönetici penceresini onaylar. Sonuç
`~/Desktop/Kurtarma-Incele-sonuc.txt` dosyasına 0600 modunda yazılır:
Recovery klasörleri, Tahoe klasörünün içeriği, görüntünün kendi sürümü,
araçların (sh, zsh, cp, ditto, shasum, diskutil, kmutil, python) görüntüdeki
durumu, uygulama listeleri, Utilities menüsü kanıtı ve Terminal'siz başlatma
yolu. Bir aracın ya da uygulamanın görüntüde bulunması Recovery'de çalıştığını
kanıtlamaz; sonuç bunu "doğrulanmadı" diye yazar. Görüntünün dışına çıkan
bağlantılar izlenmez ("bağlantı, izlenmedi"). Görüntü yoksa durum `görüntü
bulunamadı`, Terminal'siz yol `incelenemedi` olur. OpenCore seçicisinden
Recovery'ye giden yol düğmece okunamaz; sonuç bunu `bilinmiyor` diye yazar.
Recovery, doğrulanmış aygıtıyla ayrılır. `Ayırma: BAŞARISIZ` görülürse operatör
bağlı kalanları inceler.
