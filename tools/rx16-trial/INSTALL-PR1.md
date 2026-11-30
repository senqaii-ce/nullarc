# RX16 PR 1 · Operatör ve geri alma

Kurulum bu RX16, incelenmiş MOS-1 `2e7df0d`, MOS-5 `5271e85` ve
`bebc45495f41029d2507935baddbbd9c1c6a58c688471a45972928268be773da`
özetli root yedeği içindir. Sahibin onayı, priz, açık kapak ve uykusuz
oturum gerekir. Başlatıcı her eylem için macOS'un yerel yönetici onayını
ister. Yeniden başlatmalar operatörün ayrı işlemleridir.

## Adayı hazırla

1. Bu dalın incelenmiş commit’ini ve Mac Operatörü’nün 2e7df0d + 5271e85
   hazırlık kayıtlarını kullan. Düğme şablonu, `install_pr1.py`,
   `revert_pr1.py` ve `backup_pr1.py` aynı checkout’tan gelmeli. Düğme
   gerçek Command Line Tools Python 3.9 ikilisini
   `bdea59019a38eb6600cc9e71e984a97fedadc406448431281e7657030f54987e`
   özeti ve `com.apple.pkg.CLTools_Executables` paketinin
   `26.6.0.0.1781586589` sürümüyle doğrular.
2. Sahibin çalıştıracağı klasörde `candidate/` hazırla. Tam aday kextleri
   `candidate/{PhxBringup,PhxAccel}.kext` altında tut. `NVMTLDriver.new`
   dosyasını `candidate/NVMTLDriver` adıyla koy. MOS-5 stage çıktısından
   `trial.py`, `layout.py`, `bringup5.sh`, iki `local.nullarc.pr1-trial*.plist`,
   `phxctl/{phxctl,mesboot}` ve dokuz `fw/*.bin` dosyasını aynı göreli
   yollarla koy. Kext dizinleri dahil tüm dosyaları hazırlık kayıtlarıyla
   karşılaştır.
3. `candidate/receipt.json` alanları `candidate_sha` ve `launcher_sha`
   (tam commitler), `python_sha256` (çözülmüş ikili), `metal_dependencies`
   (adayın incelemede kabul edilen `otool -arch x86_64 -L` yolları) ve
   `files` nesnesidir. `files` her aday dosyasının göreli yolunu
   `{"sha256": "<64 hex>", "size": <bayt>}` girdisine bağlar. Özetleri
   incelenmiş hazırlık kayıtlarından al ve paket baytlarıyla karşılaştır.
   `receipt.json` kendi `files` listesine girmez.
4. [Salt okunur kurtarma provasındaki](RECOVERY-PR1.md) iki yeniden başlatmayı
   tamamla. Kaynaklar bağımsız doğrulandıktan ve sahip kurulumu onayladıktan
   sonra güncel Tahoe Data UUID'sini ve dönüşteki yeni canlı açılış UUID'sini
   kaydet. `ADA99E49` yalnız yedek açılışını tanımlar. İncelenmiş
   checkout'ta aşağıdaki komutu yetkisiz çalıştır. Üretilen düğmenin ve üç
   Python yükünün özetlerini Mac'te tekrar karşılaştır.

   ```sh
   python3 tools/rx16-trial/install_pr1.py seal-button \
       "$STAGING/candidate/receipt.json" "$REVIEWED_HELPER_SHA" \
       "$TARGET_DATA_UUID" "$CURRENT_TAHOE_BOOT_UUID" "$STAGING/Kur-PR1.command"
   ```

   Üretilen `Kur-PR1.command`, `install_pr1.py`, `revert_pr1.py`, `backup_pr1.py` ve
   `candidate/` aynı kullanıcı klasöründe olmalı. Sahip `Kur-PR1.command`
   dosyasını açar. Paket mührü eksikse düğme yönetici işlemi başlatmadan durur.

## Kurulum ve dört yeniden başlatma

| Aşama | Operatör kontrolü |
| --- | --- |
| Başlangıç | Kabul edilen mevcut Tahoe açılışında GPU kapalı ve NVRAM arması yok. Düğmede **PR 1'i kur** seç. Yedek, eski canlı dosyalar, günlük işaretler, priz ve dahili disk kimliği yeniden doğrulanır. |
| 1. yeniden başlatma | **Kuruldu, GPU kapalı** ve **EFI ayrıldı** sonucuyla armasız yeniden başlat. **GPU-kapalı açılışı doğrula ve tek denemeyi hazırla** eylemini aynı doğrulama oturumunda bir kez kullan. |
| 2. yeniden başlatma | Arma başarıyla okunup doğrulandıysa ayrı olarak yeniden başlat. Belirsizse yeniden başlatma ve ikinci arm yapma. Beklenmedik yeniden başlatma olmuşsa az sonra açıklanan iptal veya geri alma yolunu kullan. |
| 3. yeniden başlatma | Deneme bitince MOS-5'in GPU-kapalı dönüşünü bekle. İlk kanıtlı hızlandırmadan itibaren 7.200 saniye hedeflenir. Başlangıç payıyla birlikte üst sınır 7.680 saniyedir. İlk beş dakika ağır iş yapma. |
| 4. yeniden başlatma | GPU kapalı ve NVRAM arması yokken **Eski sürücü dosyalarını geri al** seç. EFI ayrılması, eski PhxBringup, PhxAccel/eş çekirdek koleksiyonu ve Metal doğrulandıktan sonra armasız yeniden başlat. Eski UUID önekleri 93DC2ED8 / D2158575 / 2CA863F6. Sonra **Eski servisleri geri yükle** seç. |

`~/Desktop/Kur-PR1-sonuc.txt` sahibin hesabına 0600 modunda yazılır.
İptal dahil her sonuçta UTC zamanı, aday ve yardımcı commit, varsa envanter
ve nihai manifest özeti, aşama, hata kategorisi ve EFI/geri alma durumu
yer alır. Nihai manifest, imzalı Metal'in gerçek hedefi, UUID'si ve özeti
hazır kopyayla karşılaştırıldıktan sonra yayımlanır.
Yetkili yardımcı bir sonuç vermeden durursa masaüstü kaydı **belirsiz**
der. İşleme devam etmeden önce operatör kök `journal.json` kaydını kontrol eder.

## Diskteki değişiklikler ve yarım kurulum

- Kök yetkili çalışma alanı `/private/var/root/nullarc-rollback/.install-PR1-ADA99E49/`
  altındadır. `journal.json` her değişen hedefi işlem öncesinde kaydeder.
  Doğrulanmış yedek salt okunur kullanılır.
- Eski dosyalardan `/Library/Extensions/PhxAccel.kext`,
  `/Library/KernelCollections/AuxiliaryKernelExtensions.kc`, onaylı
  `CoreTypes.bundle/Contents/Library/PhxGPU/NVMTLDriver.bundle` ve
  dahili EFI'deki `EFI/OCT-SLEEP/Kexts/PhxBringup.kext` değiştirilir.
  Geçişte aynı klasörde `.<hedef>.nullarc-pr1-{new,old}` kullanılır.
  `config.plist` lint ve özet için okunur. `EFI/OC`, `EFI/BOOT` ve
  `EFI/limine` dahil bölümün tamamı yazma öncesi salt okunur envantere
  karşı kontrol edilir. Yalnız aday ve ayrılmış eski PhxBringup ağaçları bu
  son karşılaştırmadan çıkarılır.
- MOS-5, `/Library/NullarcTrial/`, iki deneme plist'i,
  `/private/var/db/nullarc-pr1-trial/`, `nvmtl-allow.txt` ve üç eski
  servisin durumunu yönetir. Karakutu ayrı kaydedilip durdurulur.
  Günlük işaretler, C6/watchdog işaretleri, CPPC ve postbootcheck korunur.
  Yeni paket, deneme kanıtı çalışma alanındaki `trial-evidence/`
  dizinine alındıktan sonra kaldırılır.
- Kurulum hata verirse aynı açılışta günlükte kayıtlı hedefler geri alınır.
  Data hedefleri, EFI kontrolünden önce geri alınır. Yabancı EFI bağlantısı
  olduğu yerde kalır ve sonuçta gösterilir.
  Eski kext ve eş çekirdek koleksiyonu doğrulanmadıysa, EFI ayrılmadıysa
  veya **kurtarma gerekli** yazıyorsa yeniden başlatma. Operatör
  `journal.json` ile durumu doğrular ve uygun olduğunda aynı açılışta
  **Eski sürücü dosyalarını geri al** eylemini kullanır. Sert donmada
  fiziksel işlem kapı 3 onayı gerektirir.
- Özel hazırlık veya salt okunur EFI önkontrolü düşerse ve hiçbir etkin
  hedefe dokunulmadıysa, nedeni giderdikten ve EFI ayrıldıktan sonra
  **PR 1'i kur** eylemini yeniden çalıştır. Önceki çalışma alanı
  `.install-PR1-ADA99E49.aborted-*` dizinine arşivlenir.
- Belirsiz arm sonrası **Deneme isteğini iptal et** yalnız doğrulanmış
  GPU-kapalı açılışta ve tüketilmiş deneme kaydı yokken isteği ve NVRAM
  armasını temizler. Beklenmedik yeni açılış da bu koşullarda geçerlidir.
  İstek tüketildiyse GPU-kapalı ve arması olmayan yeni açılışta
  **Eski sürücü dosyalarını geri al** eylemi kullanılır.

## Alternatif Tahoe kurtarma açılışı

[Kurtarma provası](RECOVERY-PR1.md) parantezli OpenCore Tahoe girdisini
doğrular. Ortak ya da kaynağı belirsiz EFI, Data grubu veya çekirdek
koleksiyonu kurulumu bekletir. Kurulum ve geri alma, provanın ortak
`Recovery.validated_target` yordamını kullanır. Çevrimdışı yazma yolu
gerçek kurtarma ortamı ve erişim onaylandıktan sonra ayrıca açılabilir.
