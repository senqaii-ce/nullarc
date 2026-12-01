# RX16 PR 1 · Yalnız doğrula

Bu paket geri alma hedeflerini ve kurtarma yolunu salt okunur denetler.
Masaüstü sonucu sahibin hesabıyla, atomik olarak ve 0600 modunda yazılır.
Kurulumdan önceki prova iki ayrı yeniden başlatmadır. İkisini de operatör
ve sahip kapı 3 kapsamında yürütür.

## Paketi hazırla

1. Güncel Tahoe açılışında operatör GPU'nun kapalı olduğunu, `phxfb-boot`
   arması ve deneme isteği olmadığını, günlük blok işaretinin yerinde olduğunu
   kaydeder. Geri konacak dahili Tahoe Data biriminin **VolumeUUID** değerini
   Disk İzlencesi verisinden alır. Düğme bu UUID'yi sabitler. Hacim adı ve
   `disk1s7` gibi aygıt numaraları sonraki açılışta değişebilir.
2. İncelenmiş checkout'ta aşağıdaki komutu yetkisiz çalıştır. Gerçek Data
   UUID'sini ve incelemede kabul edilen tam yardımcı commit'ini kullan.

   ```sh
   python3 tools/rx16-trial/revert_pr1.py seal-button \
       "$TARGET_DATA_UUID" "$REVIEWED_HELPER_SHA" "$STAGING/Geri-Al-PR1.command"
   ```

   Düğmenin yazdırdığı SHA-256 ile `revert_pr1.py` ve `backup_pr1.py`
   özetlerini hazırlanan pakette ve Mac'te karşılaştır. Düğmeyi ve bu iki
   Python dosyasını aynı kullanıcı klasörüne yerleştir. Paket şablonu
   mühürlenmeden yetkili eylem açılmaz. Düğme Command Line Tools Python 3.9
   ikilisinin gerçek yolunu, SHA-256 özetini ve paket sürümünü denetler.
   Özet yalnız çalıştırılabilir dosyayı kapsar. Framework dylib'i ve
   standart kütüphane, kurulu Command Line Tools paketine dayanır.
3. Boot kaynağına ait kanıt gözlemleri kesinleşirse, aynı incelemeli aracı
   aşağıda belirtilen küçük kanıt kaydıyla mühürle. Yalnız gözlenen,
   **bu açılışa bağlı** yolları ekle. Eksik alanlar sonuçta belirsiz görünür.

## Provayı yürüt

1. Normal şekilde yeniden başlat. Sahip tek seferlik seçicide adında
   parantez içinde **OpenCore** geçen ayrı Tahoe girdisini seçip oturum
   açar. Girdi ayırt edilemiyorsa dur.
2. Operatör bu açılışın UUID'sini, etkin EFI yapılandırmasını ve yüklediği
   PhxBringup kaynağını, GPU argümanlarını, PhxBringup/PhxAccel kimliklerini,
   `PhxAMDFB` / `NMXAccel` ve arming durumunu, APFS grubunu ve açılışta
   kullanılan yardımcı çekirdek koleksiyonunu (Aux KC) salt okunur
   kaynaklardan kaydeder. Girdi etiketi, aynı kext UUID'si ve aynı özet
   tek başına açılış kaynağını belirlemez.
3. Sahip `Geri-Al-PR1.command` dosyasına çift tıklar ve
   **Yalnız doğrula** ile yerel yönetici onayını verir. Düğme kurtarma
   ortamını ve geri yükleme hedefini ayrı kaydeder. Sabit yedek özeti ve
   kaynak kopyaları yeniden doğrulanır. Mevcut Data dosyaları yedekle
   karşılaştırılır. Eş EFI zaten salt okunur bağlıysa canlı kext ve
   yapılandırma da karşılaştırılır. Diğer durumda sonuç canlı EFI
   karşılaştırmasının beklediğini gösterir. Aynı ESP'de iki ayrı yolun
   bağımsız sayılması için her iki yol salt okunur görünmelidir. EFI
   ayrıkken ayrı adlar tek başına yeterli olmaz.
4. `~/Desktop/Geri-Al-PR1-sonuc.txt` dosyasından sonucu kaydet. **Ortak
   bileşen var** veya **kaynak belirsiz** sonucu önyükleme-kritik kurulumu
   bekletir. Farklı bir EFI yapılandırması, ortak Data grubu veya ortak Aux KC
   varsa tek başına kurtarma güvencesi sağlamaz. **Bağımsız** sonucu yalnız
   kaynak ayrımını gösterir. Canlı hedeflerin ve kurulum onayının ayrıca
   doğrulanması gerekir.
5. İkinci yeniden başlatmada en alttaki güncel Tahoe girdisine dön.
   `ADA99E49` yedeğin alındığı açılıştır. Döndükten sonraki yeni açılış
   UUID'sini kaydet ve eski set, disk/grup ve canlı hedefleri yeniden
   doğrula. Yedek özeti
   `bebc45495f41029d2507935baddbbd9c1c6a58c688471a45972928268be773da`
   olarak kalır.

## Açılış kaynağı kanıtı

Operatör bir açılış kaynağını, yalnız o açılışta gerçekten kullanıldığını
gösteren kaydı inceleyerek eşler. Örneğin yalnız bir KC dosyasının diskte
bulunması, onun yüklendiğini kanıtlamaz. Önyükleyici/KC kayda bağlanamıyorsa
ilgili alanı ekleme. Kanıt kaydı şu alanları kullanır:

- `boot_uuid`, `system_uuid` ve `data_uuid` çalışan açılışa ve dosya
  sistemine aittir. Bunları ilk salt okunur sonuç ile eşle.
- İsteğe bağlı `efi`, doğrulanmış `volume_uuid`, `config`,
  `bringup` ve `observation_sha256` alanlarını içerir. Yollar
  `EFI/<gözlenen-yuva>/config.plist` ve
  `EFI/<gözlenen-yuva>/Kexts/PhxBringup.kext` biçimindedir.
- İsteğe bağlı `kc`, `volume_uuid`, `path` ve `observation_sha256`
  alanlarını içerir. `path` gözlenen Data birimine göre
  `Library/KernelCollections/<dosya>.kc` biçimindedir.
- `observation_sha256` operatörün incelediği, açılışa bağlanmış ve
  hassas içerikten arındırılmış gözlem dosyasının özetidir. Özet kayıtları
  tek başına doğrulamaz. Kaynağın gerçekten seçildiği ayrı kanıtla
  incelenir. Ham boot logu veya plist içeriğini pakete ekleme.

Aynı açılıştan doğrulanan kayıt varsa `recovery-boot-evidence.json` adıyla
düğmenin yanına koy ve `seal-button` komutuna son argüman olarak yolunu ekle.
Araç kaydı paket özetiyle ve çalışan UUID'lerle karşılaştırır. Doğrulanmış
kayıt yoksa düğme yine hedefi kontrol eder ve kaynağın belirsiz olduğunu
raporlar. Başka bir açılışa ait kayıt reddedilir.

Kurulum ve çevrimiçi geri alma `Recovery.validated_target` yordamını kullanır.
Ortak yordam, birim UUID'si ve fiziksel depo/EFI ilişkisini doğrulayıp
yedek envanterini yeniden okuduktan sonra hedefleri verir. APFS listesinde
`APFSVolumeUUID`, birim bilgisi sorgusunda `VolumeUUID` doğrulanır. Bu prova
sürümünde yetkili düğmenin tek eylemi doğrulamadır.
