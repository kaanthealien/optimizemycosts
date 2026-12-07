<p align="center">
  <img src="assets/logo.svg" alt="OptimizeMyCosts Logo" width="400">
</p>

<hr>

<p align="center"><a href="./README.md">English</a> · <strong>Türkçe</strong></p>

<p align="center">
  <a href="https://github.com/kaanthealien/optimizemycosts/releases"><img src="https://img.shields.io/github/v/release/kaanthealien/optimizemycosts?logo=github&label=release" alt="Release"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/pkgs/container/optimizemycosts"><img src="https://img.shields.io/badge/docker-ghcr.io-2496ED?logo=docker&logoColor=white" alt="Docker"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml"><img src="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white" alt="Python"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="License"></a>
  <a href="#"><img src="https://img.shields.io/badge/security-local--first%20%2F%20zero--trust-blueviolet.svg" alt="Zero-Trust"></a>
  <a href="https://astral.sh/"><img src="https://img.shields.io/badge/managed%20by-uv-DE5FE9.svg?logo=astral&logoColor=white" alt="uv"></a>
  <a href="./CONTRIBUTING.md"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg" alt="PRs Welcome"></a>
</p>

<p align="center">
  <strong>Terraform ve Terragrunt değişikliklerini uygulamadan önce AWS maliyet etkisi açısından inceleyin.</strong><br>
  Bulut maliyetlerini önceden tahmin eden ve hatalı yapılandırmaları yakalayan yerel ve güvenli CLI aracı.
</p>

<p align="center">
  <img src="assets/demo.gif" alt="OptimizeMyCosts Terminal Demo" width="900">
</p>



OptimizeMyCosts; desteklenen altyapı maliyetlerini tahmin eden, IaC ve AI
uygulama kodundaki belirli maliyet, gizli anahtar ve gizlilik risklerini
işaretleyen, öncelikle yerel çalışan bir CLI aracıdır.

Plan oluşturmaz, altyapıyı değiştirmez ve gerçek AWS faturanızı hesapladığını
iddia etmez. Bilinmeyen maliyetler bilinmiyor olarak kalır.

## Neler yapar?

- Yerel `terraform show -json` planlarını, birden fazla Terragrunt unit planı
  dahil, inceler.
- Desteklenen AWS On-Demand ve sabit ücret bileşenlerini; katalog kaynağı ve
  açık varsayımlarla tahmin eder.
- Desteklenmeyen kaynakları ve plandan çıkarılamayan kullanıma bağlı ücretleri
  ücretsizmiş gibi göstermeden bildirir.
- Terraform, Docker ve uygulama kodunda belirli maliyet fırsatlarını, koda
  gömülmüş kimlik bilgilerini ve harici LLM veri işleme risklerini tarar.
- Terminal, JSON, Markdown, CSV ve SARIF raporları üretir.
- Kaynak kodunu veya plan JSON’unu fiyat sağlayıcısına göndermeden yerelde çalışır.

## Hızlı başlangıç

### Seçenek 1: Docker (CI/CD için Önerilir)

Kurulum gerekmez. Hemen çalıştırın:

```bash
# Önceden derlenmiş imajı çekin
docker pull ghcr.io/kaanthealien/optimizemycosts:latest

# Terraform planınızı tarayın
docker run --rm \
  -v "$(pwd):/workspace:ro" \
  ghcr.io/kaanthealien/optimizemycosts:latest \
  scan-plan /workspace/plan.json --pricing-source public
```

**Güvenlik:** Workspace salt okunur olarak bağlanır. Konteyner ayrıcalıksız kullanıcı olarak çalışır ve dosyalarınızı hiçbir zaman değiştirmez.

### Seçenek 2: Python + uv

**Gereksinimler:** Python 3.11 veya üzeri ve [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/kaanthealien/optimizemycosts.git
cd optimizemycosts
uv sync --extra dev --extra catalog-build
uv run optimizemycosts scan-plan examples/terraform-plan.json \
  --pricing-source public
```

Depodaki örnek plan sentetiktir; kimlik bilgisi veya kişisel veri içermez ve
altyapı oluşturmaz ya da değiştirmez.

## Terraform veya Terragrunt planını inceleme

Planı, alışık olduğunuz Terraform veya Terragrunt iş akışıyla oluşturun.
Terraform örneği:

```bash
terraform plan -out=tfplan
terraform show -json tfplan > plan.json
```

Ardından yerelde inceleyin:

```bash
uv run optimizemycosts scan-plan plan.json \
  --region eu-central-1 \
  --pricing-source public
```

Birden fazla plan dosyasını veya unit planlarının bulunduğu dizini verebilirsiniz:

```bash
uv run optimizemycosts scan-plan live/ \
  --pricing-source public \
  --format markdown
```

`scan-plan` yalnızca mevcut JSON planlarını okur; `plan` veya `apply`
çalıştırmaz. Dizin taranırken Terraform, Terragrunt, Git ve bağımlılık cache
dizinleri hariç tutulur.

### Makine tarafından okunabilir raporlar ve CI

```bash
uv run optimizemycosts scan-plan live/ \
  --pricing-source public \
  --format sarif \
  --fail-on-cost-increase 100
```

Desteklenen biçimler: `terminal`, `json`, `markdown`, `csv` ve `sarif`.
`--fail-on-cost-increase`, bilinen aylık artışlar belirtilen USD eşiğine
ulaştığında 1 çıkış koduyla sonlanır; bilinmeyen maliyetler sıfır olarak
hesaba katılmaz.

İsteğe bağlı [plan inceleme workflow’u](./.github/workflows/plan-review.yml),
pull request içindeki plan JSON dosyalarını tarar ve özet yorumu ekler. Bu
dosyalar GitHub Actions tarafından işleneceği için kimlik bilgisi, gizli değer,
kişisel veri veya başka hassas bilgi içeren planları depoya eklemeyin.

### CI/CD pipeline’larında Docker

Önceden derlenmiş Docker imajları entegrasyonu kolaylaştırır:

```yaml
# .github/workflows/terraform-maliyet-kontrol.yml
- name: Terraform maliyetlerini kontrol et
  run: |
    docker run --rm \
      -v ${{ github.workspace }}:/workspace:ro \
      ghcr.io/kaanthealien/optimizemycosts:latest \
      scan-plan /workspace/plan.json \
      --pricing-source public \
      --fail-on-cost-increase 100
```

Tam workflow örneği için [examples/github-actions-usage.yml](./examples/github-actions-usage.yml) dosyasına bakın.

## Kaynak kodunu tarama

Terraform planı olmadan ilk maliyet envanteri için:

```bash
uv run optimizemycosts estimate examples/ --offline --json
```

`estimate`, Terraform veya Terragrunt çalıştırmadan yerel Terraform modüllerini
ve Terragrunt unit'lerini okur. Örneğin `estimate ./live --offline`, `live`
altındaki yerel `terragrunt.hcl` unit'lerini araç cache'lerini atlayarak bulur.
Yerel `./` veya `../` kaynakları veya unit ve include içinde Terraform bloğu
yoksa unit dizinindeki Terraform dosyaları; değişken varsayılanları ve girdileri, basit
`var` ve `local` referansları, sabit modül `count` ve map `for_each` değerleri,
provider alias'ları ve birden fazla shallow Terragrunt parent include sırasıyla
çözümlenir; en son child girdileri uygulanır.
Kaynaklardaki sabit map `for_each` de açılır. Kök otomatik `.tfvars` dosyaları
okunur; ortam değişkenleri, ayrıca verilen değişken dosyaları, state ve workspace
okunmaz, bu nedenle gerçek çalıştırmada varsayılanlar değişebilir. Hedef dosyası
çakışmayan sınırlı sabit Terragrunt `generate` desteklenir. Dinamik ifadeler,
deep/no-merge include, birden fazla parent generate bloğunun birleştirilmesi, extra arguments, Terraform JSON ve override
dosyaları, farklı kaynağa kopyalanan unit içi Terraform dosyaları, desteklenmeyen
generate ve Terragrunt dependency çıktıları çözümlenmez;
etkilenen sonuçlar bilinmeyen kalır. Kök Terraform ve alt Terragrunt yapılandırmaları
birlikte bulunursa ayrı ayrı raporlanır.

Uzak modüller ancak açıkça yerel bir dizine eşlenirse okunur:

```json
{"git::https://example.com/vpc.git//module?ref=v1": "./vendor/vpc"}
```

Bu JSON dosyasını `--module-source-map path/to/map.json` ile belirtin. Dizinler
JSON dosyasına göredir; kaynak ve ref birebir eşleşmelidir. Uzak kod indirilmez
ve çalıştırılmaz. Yerel kopyanın kimliği veya sürümü doğrulanmaz; sürüm belirtilen
Terraform registry modülleri bilinmeyen kalır.

Şimdilik sabit değerli kaynak ve adetler için EC2 Linux shared-tenancy On-Demand işlem,
public zonal NAT Gateway, RDS instance, EBS depolama ve bölgesel ALB/NLB sabit ücret
bileşenlerini fiyatlandırır. EKS standart destek cluster saati, cluster’ın
gerçek destek durumunu belirlemeden senaryo olarak gösterilir.
Redshift provisioned single-AZ işlem node saatleri de kısmi hesaplanır; node
tipi, cluster tipi, `multi_az = false` ve multi-node sayısı sabit olmalıdır.
Snapshot'tan geri yükleme çözümlenmez.
OpenSearch için yalnızca `instance_type` ve `instance_count` sabitse veri node
saatleri hesaplanır; dedicated main, warm ve coordinator node'lar, depolama ve
extended support ücretleri bilinmez.
RDS için sabit desteklenen engine, class ve `multi_az`; gp3 için açıkça temel IOPS ve
throughput değerleri gerekir. `aws_lb` için
`load_balancer_type` değeri açıkça `application` veya `network` olmalıdır. Diğer AWS
kaynakları, dinamik adetler ve çözümlenemeyen ifadeler
bilinmeyen olarak gösterilir; dedicated veya çözümlenemeyen EC2 tenancy ve
instance market seçenekleri ve EKS Outposts cluster'ları da desteklenmez.
Kaynakta sabit `region` varsa öncelikle o kullanılır;
yoksa çözümlenen varsayılan veya alias AWS provider'ın sabit bölgesi
kullanılır. Varsayılan provider'da bölge belirtilmemişse `--region` varsayılır;
çözümlenemeyen provider ve bölgeler tahmin edilmez. Her sonuçta `region_source`
(`resource`, `provider` veya `assumed`) gösterilir. Fiyatlandırılan kaynaklar
da kısmidir: depolama, trafik ve diğer ücretler eksik olabilir. Rapor,
yalnızca modellenen bileşenlerin bilinen alt toplamını, fiyatlanan,
doğrudan ücreti olmayan ve bilinmeyen kaynak sayılarını, bilinmeyen adresleri
ve `is_complete` alanını içeren bir `cost_completeness` bloğu içerir. Herhangi
bir kaynak bilinmiyorsa alt toplam tam toplam değildir. Bir kullanım kuralı için
katalogda ürün bulunamazsa yalnızca o kaynak bilinmeyen olur. `scan-plan` aynı
bloğu bilinen aylık değişim için verir; `--fail-on-cost-increase` yalnızca
bilinen artışları değerlendirir, geçen bir kapı bilinmeyen kaynakların eşiğin
altında kalacağını garanti etmez. Yalnızca açıkça gözden geçirilmiş `aws_iam_*`
türleri doğrudan ücretsiz sayılır; isim öneki kanıt değildir, diğer IAM türleri
bilinmeyen kalır.
Doğrudan ücreti olmayan seçili kaynaklar `no-direct-charge` olarak gösterilir;
ilişkili servislerin ücretli olabileceği açıklanır ve tıklanabilir AWS
dokümantasyon bağlantısı eklenir. Bilinmeyen kaynaklar bilinmeyen kalır.
Desteklenen EC2 Graviton alternatifi için bölgesel saatlik katalog fiyatı daha
düşükse koşullu karşılaştırma gösterilir. Linux, çalışma ortamı, mimari ve iş
yükü uyumluluğu doğrulanmalıdır; tasarruf garantisi değildir.
Statik olarak hesaplanan gp2 volume için daha ucuz gp3 temel depolama fiyatı
varsa koşullu alternatif de gösterilir. Geçişten önce performans gereksinimleri
ve ek performans ücretleri doğrulanmalıdır.

`estimate --specs-file kurallar.yaml --pricing-source aws-regional` (veya
`distributed`), çözümlenen kaynak türleri için kullanıcı tanımlı katalog
bileşenlerini hesaplayabilir. Aşağıdaki **kurgusal** kural biçimi gösterir;
doğrulanmış bir AWS fiyat modeli değildir:

```yaml
version: 1
resources:
  aws_example_service:
    components:
      - name: compute
        service_code: ExampleService
        product_family: Compute
        filters:
          instanceType: {attribute: instance_type}
        usage_type_suffix: InstanceHours
        unit: Hrs
        quantity: {fixed: 730}
```

Her bileşen tam ürün ailesi, en az bir tam metin filtresi (veya
`{attribute: terraform_alani}`), kullanım türü soneki, birim ve aylık tam sayı
miktarı (`{fixed: 730}` veya `{attribute: size}`) gerektirir. Miktar çözümlenen
kaynak adediyle çarpılır. Bölge kaynaktan/provider'dan veya `--region`
varsayımından alınır. Katalogda tam bir ürün ve desteklenen tek On-Demand
term bulunmalıdır; eksik, belirsiz veya çözümlenemeyen girdiler bilinmeyen
kalır. Eşleşen açık `--usage-file` senaryosu önceliklidir. Kullanıcı kuralı
o kaynak türünün yerleşik statik tahminini geçersiz kılar ve sonuç
`manual-scenario` olarak gösterilir: uygulanabilirlik, bileşen çakışmaları,
hesap genelindeki kademeler ve diğer ücretler doğrulanmaz. Kademe hesabı
paylaşılan kullanımın sıfır olduğu varsayımıyla başlar. Bu kurallar Python
çalıştırmaz, otomatik fiyat modeli keşfetmez ve tüm AWS servisleri ve
bölgeleri için kapsam sağlamaz.

Aynı dosya `scan-plan --specs-file kurallar.yaml --pricing-source aws-regional`
(veya `distributed`) ile de kullanılabilir. Eşleşen kaynak değişikliklerinde
kullanıcı senaryosu yerleşik plan modelinin yerine geçer ve önceki/sonraki
bileşenleri karşılaştırır. Gerekli bilinmeyen veya hassas değerler ve
çözümlenemeyen provider bölgeleri bilinmeyen kalır. Kullanıcı senaryoları
`--fail-on-cost-increase` hesabına katılmaz.

Deneysel yerleşik kurallar `estimate --specs --pricing-source aws-regional`
(veya `distributed`) ile açılır. Wheel paketine dahildir; kapsamlı servis
modeli değil, açıkça kısmi senaryolardır. Kullanım bazlı bileşenlerdeki
baseline otomatik uygulanmaz: miktarları `--usage-file` ile belirtin. Kurallar
katalog ürünüyle eşleşmeyebilir ve kaynağın tüm yapılandırmasını doğrulamaz.
Belgelenmiş korumaları olan mevcut tahminler için `--specs` kullanmayın.
Deneysel EC2, EBS, EKS, NAT ve RDS kuralları desteklenmeyen veya
çözümlenemeyen yapılandırmayı katalog sorgusundan önce reddeder. Deneysel ECS
task definition, ElastiCache, Redshift ve OpenSearch kuralları node/task
miktarları doğru hesaplanana kadar devre dışıdır. Mevcut tahminler `--specs`
olmadan kullanılabilir.

Statik tahminlerde `--compare-region us-west-2` seçeneğini tekrarlayarak
desteklenen fiyat bileşenlerini veya açık kullanım senaryolarını başka
bölgelerle karşılaştırabilirsiniz. Her karşılaştırma aynı miktarları kullanır;
eksik veya belirsiz fiyatlar bilinmeyen olarak gösterilir. Bunlar kısmi fiyat
karşılaştırmalarıdır, taşıma önerisi değildir: göç, veri transferi, gecikme,
uyumluluk ve diğer ücretler değerlendirilmez.

Alternatif olarak `estimate --usage-profile small|medium|large --pricing-source aws-regional`
ile yalnızca istenirse örnek kullanım senaryosu hesaplanabilir. Bunlar ölçüm veya
sektör ortalaması değildir. Küçük profil örneğin S3 için 100 GB-ay, standart log
grubu için 5 GB ingestion ve 10 GB-ay depolama, Lambda için 1 milyon istek ve
200 ms ortalama süre varsayar; Lambda süresi yalnızca bellek değeri çözümlenirse
hesaplanır. Orta ve büyük profiller değişken kullanım miktarlarını sırasıyla
10 ve 100 ile çarpar; sabit saatler ve kaynak sayıları çarpılmaz.

Profiller mevcut kullanım modelleriyle sınırlıdır. Desteklenmeyen yapılandırma,
çözülemeyen sayım/bölge veya eksik katalog fiyatı nedeni ile birlikte raporlanır.
Her kaynakta kullanılan miktarlar ayrı `usage_profile` alanında gösterilir;
senaryo tutarları bilinen ara toplama eklenmez ve sabit maliyetlerle çakışabilir.
Kaynak adresi için verilen `--usage-file` girdisi profilden önceliklidir.
Katalog kademeleri ücretsiz haklar içerebilir; hesap genelindeki kullanım,
indirimler ve diğer ücretler dahil değildir. Senaryo tam maliyet değildir;
`--offline` gerekli bölgesel katalog verisinin önbellekte olmasını gerektirir.

Açık kullanım girdili bağımsız senaryolar için tahminde görülen, varsa modül
ve Terragrunt unit öneklerini de içeren adreslerle `usage.json` oluşturun:

```json
{
  "aws_s3_bucket.data": {"standard_storage_gb_month": 60000},
  "aws_lambda_function.worker": {"monthly_requests": 1000000, "monthly_duration_gb_seconds": 400000},
  "aws_cloudwatch_log_group.logs": {"standard_custom_ingested_gb": 100, "stored_gb_month": 200},
  "aws_ecr_repository.images": {"active_storage_gb_month": 100},
  "aws_apigatewayv2_api.http": {"monthly_http_request_units": 1000000},
  "aws_sqs_queue.jobs": {"monthly_standard_request_units": 1000000},
  "aws_dynamodb_table.data": {"monthly_read_request_units": 1000000, "monthly_write_request_units": 500000, "stored_gb_month": 50},
  "aws_sns_topic.fifo": {"monthly_fifo_publish_requests": 1000000},
  "aws_sns_topic.standard": {"monthly_standard_request_units": 1000000},
  "aws_athena_workgroup.sql": {"monthly_on_demand_sql_billable_tb": 1.5},
  "aws_athena_workgroup.spark": {"monthly_spark_billable_dpu_hours": 100},
  "aws_kinesis_stream.provisioned": {"monthly_standard_shard_hours": 1460, "monthly_put_payload_units": 1000000},
  "aws_secretsmanager_secret.example": {"secret_months": 1.5, "monthly_api_calls": 10000},
  "aws_kms_key.example": {"key_version_months": 1.5, "monthly_billable_standard_requests": 10000}
}
```

```bash
uv run optimizemycosts estimate ./terraform --region eu-central-1 \
  --pricing-source aws-regional --usage-file usage.json --json
```

`--pricing-source distributed --catalog-url <catalog-url>` da desteklenir;
`--offline` için ilgili katalog verisi önbellekte bulunmalıdır. Paketli `public`
katalog bu kullanım kademelerini içermez. Her adres kök modülde bölgesi
çözümlenebilen, `for_each` ya da birden fazla instance içermeyen tek kaynak
olmalıdır. Yalnızca girilen alanlar fiyatlandırılır; eksik alanlar sıfır değil,
bilinmeyendir:

- S3: aylık ortalama Standard depolama (GB-ay); diğer sınıflar ve istekler hariç.
- Lambda: On-Demand istekler ve **faturalanabilir** GB-saniye. Kaynakta
  `architectures = ["x86_64"]` veya `["arm64"]` açık olmalıdır. GB-saniye,
  faturalanan süreyi ve ayrılan belleği zaten hesaba katmalıdır. Lambda@Edge,
  provisioned concurrency ve diğer ücretler hariçtir.
- CloudWatch Logs: Standard sınıfı custom log alımı (GB) ve aylık ortalama
  depolama (GB-ay). `log_group_class = "STANDARD"` açık olmalıdır; vended log,
  Infrequent Access, sorgular ve diğer ücretler hariçtir.
- ECR: private repository aktif depolaması (GB-ay); arşiv depolama, public
  repository, tarama ve transfer hariçtir.
- API Gateway: HTTP API için faturalanabilir istek birimleri. Kaynakta
  `protocol_type = "HTTP"` açık olmalıdır; REST/WebSocket API, transfer ve diğer
  ücretler hariçtir. Her çağrıyı bir birim varsaymayın; yük boyutunu hesaba
  katan faturalanabilir birim sayısını girin.
- SQS: faturalanabilir Standard ve FIFO istek birimleri. `fifo_queue` açıkça
  `true` veya `false` olmalıdır. FIFO kuyruklarında Standard tarifeli işlemler
  de olabilir; bunları ayrı girin. Fair queue, transfer ve diğer ücretler hariçtir.
- DynamoDB: On-Demand Standard tablo okuma ve yazma istek birimleri ve aylık
  ortalama Standard depolama (GB-ay).
  `billing_mode = "PAY_PER_REQUEST"` ve `table_class = "STANDARD"` açık olmalıdır.
  İndeks depolamasını girilen miktara dahil edin; indeks throughput, replicated
  write, backup ve diğer ücretler hariçtir. Ham istek sayısı değil,
  faturalanabilir birimleri girin.
- SNS: `fifo_topic = true` ile FIFO publish istekleri veya `fifo_topic = false`
  ile Standard API istek birimleri. Yük boyutuna göre faturalanabilir birimleri
  girin; teslim, filtreleme, arşiv ve diğer ücretler hariçtir.
- Athena: `configuration { engine_version { selected_engine_version = "Athena engine version 3" } }`
  tanımlı workgroup için SQL On-Demand faturalanabilir taranmış TB. Girilen miktar
  sorgu başına minimumu ve yuvarlamayı içermelidir. Capacity reservation, Spark,
  S3, Glue, Lambda ve diğer ücretler hariçtir; workgroup'un rezerve kapasite
  kullanıp kullanmadığı çözümlenmez.
- Athena Spark: `selected_engine_version = "PySpark engine version 3"` olan
  workgroup için faturalanabilir DPU-saat; diğer ücretler hariçtir. Spark ürünü
  Athena kataloğundaki her bölgede bulunmaz.
- Kinesis Data Streams: `PROVISIONED` modu ve pozitif `shard_count` açıkça
  belirtilmiş kaynak için standart shard-saat ve faturalanabilir put payload
  birimleri. Gerçek aylık miktarları AWS yuvarlamalarıyla girin; retention,
  enhanced fan-out, metrikler ve diğer ücretler hariçtir. On-demand modları
  modellenmez.
- Secrets Manager: `secret_months` süreye göre oranlanmış secret-ay,
  `monthly_api_calls` tam sayı istek miktarıdır. Replica kullanımını ayrı girin;
  rotation Lambda, KMS ve diğer ücretler hariçtir.
- KMS: `key_version_months` süreye göre oranlanmış, ücretlendirilen anahtar ve
  rotation sürümü-ay miktarıdır. `monthly_billable_standard_requests`, bölgeler
  arasında paylaşılan 20.000 uygun ücretsiz isteğin dağıtılmasından **sonraki**
  tam sayı miktardır. Motor bu hakkı dağıtmaz veya ücretli anahtar sürümlerini
  çıkarmaz. Asimetrik ve farklı fiyatlı diğer istekler, custom key store,
  multi-region replica ve diğer ücretler hariçtir.

Her kaynak ilk kademeden bağımsız fiyatlandırılır. Katalog kademeleri ücretsiz
kullanım içerebilir; hesaptaki diğer kullanımların ortak kademelere etkisi,
diğer ücretsiz haklar, indirimler, vergiler ve diğer ücretler dahil değildir.
Sonuç fatura veya toplam kaynak maliyeti değil,
`scenario` bileşenidir. Kullanım dosyası `scan-plan` için değil, yalnızca
`estimate` için desteklenir.

Diğer kaynak türleri için kullanım dosyasında ham katalog bileşenleri açıkça
seçilebilir. Tek bileşen için:

```json
{
  "aws_codebuild_project.example": {
    "catalog_scenario": {
      "offer_code": "CodeBuild",
      "sku": "REPLACEWITHSKU",
      "unit": "minutes",
      "quantity": 100,
      "tier_start": 0,
      "period": "month"
    }
  }
}
```

SKU ve birimi seçilen bölgede `catalog prices` sonucundaki ürünle değiştirin.
Miktar açıkça girilen aylık kullanımdır; `tier_start` ilgili ortak kademelerde
önceden kullanılan miktardır. Sıfır olsalar bile ikisi de bilinmelidir. Sonuç
`manual-scenario` olur; Terraform eşleştirmesi doğrulanmaz. Ürünün kaynağa
uygunluğunu, faturalama dönemini, ortak kullanımı, ücretsiz hakları ve diğer
ücretleri kullanıcı kontrol etmelidir.

Bir kaynakta birden fazla bileşen için `catalog_scenario` yerine aynı altı
alanı içeren boş olmayan bir `catalog_scenarios` listesi kullanın:

```json
{
  "aws_codebuild_project.example": {
    "catalog_scenarios": [
      {"offer_code": "CodeBuild", "sku": "REPLACEWITHSKU1", "unit": "minutes",
       "quantity": 100, "tier_start": 0, "period": "month"},
      {"offer_code": "CodeBuild", "sku": "REPLACEWITHSKU2", "unit": "minutes",
       "quantity": 200, "tier_start": 0, "period": "month"}
    ]
  }
}
```

Her bileşenin uygunluğu ve kademesi ayrıca kontrol edilmelidir; çakışma ve
eksik ücretler otomatik doğrulanmaz. Toplam, yuvarlanmamış bileşenler
toplandıktan sonra yuvarlanır. Diğer kaynak özellikleri ve modüller çözümlenmez.

Her bölge için ayrı SKU girmek yerine kullanım dosyasında `catalog_selector`
tanımlanabilir. Kök modüldeki herhangi bir AWS Terraform kaynak türünde,
kaynağın çözümlenen bölgesi kullanılır:

```json
{
  "aws_s3_bucket.example": {
    "catalog_selector": {
      "offer_code": "AmazonS3",
      "product_family": "Storage",
      "attributes": {"storageClass": "General Purpose", "volumeType": "Standard", "operation": ""},
      "usage_type_suffix": "TimedStorage-ByteHrs",
      "unit": "GB-Mo",
      "quantity": 100,
      "tier_start": 0,
      "period": "month"
    }
  }
}
```

Birden fazla bileşen için aynı nesnelerden oluşan `catalog_selectors` listesi
kullanılır. Her seçici belirtilen kullanım türü, birim ve desteklenen On-Demand
kademeleriyle bölgede tam bir ürüne eşleşmelidir; eksik veya belirsiz sonuçta
fiyat uydurulmaz. Bu hâlâ **manuel senaryodur**: ürünün Terraform kaynağına
uygunluğunu, miktarı, kademe başlangıcını ve eksik maliyetleri kullanıcı
doğrular; otomatik tavsiye veya toplam maliyet değildir.

Birden fazla servis ve katalogdaki tüm bölgeleri toplu hesaplamak için:

```json
{
  "schema_version": 1,
  "scenarios": [
    {
      "id": "s3-standard-storage",
      "offer_code": "AmazonS3",
      "regions": "all",
      "product_family": "Storage",
      "attributes": {"storageClass": "General Purpose", "volumeType": "Standard", "operation": ""},
      "usage_type_suffix": "TimedStorage-ByteHrs",
      "unit": "GB-Mo",
      "quantity": 100,
      "tier_start": 0,
      "period": "month"
    }
  ]
}
```

```bash
uv run optimizemycosts catalog batch-estimate scenarios.json
uv run optimizemycosts catalog batch-estimate scenarios.json --catalog-url "$OPTIMIZEMYCOSTS_CATALOG_URL" --fetch
```

Başka servisler için listeye senaryo ekleyin; `"all"` yerine bölge listesi de
verilebilir. Komut varsayılan olarak çevrimdışıdır; `--fetch` çok sayıda katalog
parçası dahil ağ indirmelerine izin verir. `"all"` seçilen katalogda listelenen
konumları ifade eder; AWS kapsamının eksiksiz olduğunun kanıtı değildir. Verilen
miktar ve kademe başlangıcı her konumda bağımsız değerlendirilir; gerçek kullanım
olarak toplanmaz. Sonuçta SKU, kademeler ve konum bazında hatalar bulunur.
Çözülemeyen sonuçlar veya eski katalog uyarıları JSON ile birlikte sıfır olmayan
çıkış kodu üretir.

Projeyi desteklenen Terraform, Docker ve uygulama kodu bulguları için tarayın:

```bash
uv run optimizemycosts scan . \
  --scanners terraform,docker,code \
  --pricing-source public
```

Kod tarayıcısı belirli model seçimlerini, koda gömülü kimlik bilgilerini ve
harici LLM kullanımını kontrol eder. Çalışma zamanındaki prompt içeriğini,
sağlayıcının veriyi nerede işlediğini veya mevzuata uyumu belirleyemez.
Bulguları uygulamanızın ve sağlayıcı ayarlarınızın bağlamında değerlendirin.

Basit bir token kullanımı maliyet simülasyonu:

```bash
uv run optimizemycosts llm --model gpt-4o --daily 100
```

Bu, referans fiyatlarla çalışan bir tahmindir; herhangi bir LLM sağlayıcısına
bağlanmaz.

## AWS fiyat kapsamı

Paketli public katalog, aşağıdaki altı bölgenin tamamı için desteklenen fiyat
bileşenlerini içerir. Resmî AWS public offer dosyalarından üretilir ve AWS
kimlik bilgisi gerektirmez:

`eu-central-1` · `eu-west-1` · `us-east-1` · `us-west-2` ·
`ap-southeast-1` · `ap-northeast-1`

| Terraform kaynağı | Mevcut kapsam |
|---|---|
| `aws_instance` | Linux/Shared On-Demand hesaplama; seçili Graviton alternatifleri |
| `aws_db_instance` | Desteklenen MySQL, PostgreSQL ve MariaDB On-Demand instance fiyatları |
| `aws_redshift_cluster` | Single-AZ provisioned işlem node saatleri; managed storage, snapshot ve concurrency scaling bilinmiyor |
| `aws_opensearch_domain` | Yalnızca On-Demand veri node saatleri; diğer node türleri, depolama ve extended support bilinmiyor |
| `aws_elasticache_replication_group` | Redis, Memcached ve Valkey node saatlik ücretleri |
| `aws_ecs_service` | Linux Fargate CPU ve bellek × planlanan istenen görev sayısı |
| `aws_ecs_task_definition` | Doğrudan ücret yok; görev CPU/belleği bağlı servis tahmininde kullanılır |
| `aws_ebs_volume` ve EC2 inline volume’leri | gp2/gp3 depolama |
| `aws_nat_gateway` | Sabit saatlik bileşen; veri işleme ücreti tahmin edilmez |
| `aws_lb` | Bölgesel ALB/NLB sabit saatlik bileşeni; kapasite birimleri ve ilişkili kullanım bilinmiyor |
| `aws_eip` | AWS’e ait public IPv4 saatlik ücreti; BYOIP/özel pool fiyatı varsayılmaz |
| `aws_cloudwatch_log_group` | Kullanıma bağlıdır; log hacmi yoksa bilinmiyor olarak işaretlenir |
| VPC, subnet, route, security group, internet gateway, ECS cluster, IAM ve seçili yardımcı kaynaklar | Kaynağın doğrudan ücreti yoktur; ilişkili servis ve kullanım maliyetleri ayrıdır |

Bu tablo kısmi bir kapsam listesidir; tüm AWS kaynaklarının veya maliyet
bileşenlerinin desteklendiği anlamına gelmez. Hiçbiri kaynak yaşam döngüsü ve
bağımsız fiyat kanıtıyla tamamen doğrulanmış olarak sunulmaz. Desteklenmeyen kaynaklar ayrıca
bildirilir.

`scan-plan` ECS tahmini için servisin görev tanımı ARN'sinin aynı planın
`resource_changes` bölümünde ve aynı bölgede tek bir görev tanımıyla tam
eşleşmesi, açık `FARGATE` launch type ve bilinen Linux CPU, bellek, mimari ve
istenen görev sayısı gerekir.
Değişen ve değişmeyen görev tanımları desteklenir; öncesi ve sonrası ayrı
eşleştirilir. JSON metaverisi eşleşme durumunu ve eşleşen adresi gösterir.
Terraform'un ifade referansları seçilen ARN'yi tek başına kanıtlamaz; bu nedenle
bilinmeyen ARN'ler, belirsiz veya bulunamayan eşleşmeler, Fargate Spot, Windows
ve bilinmeyen bölgeler veya değerler fiyatlandırılmaz. Tahmin, istenen görev
sayısının ayda 730 saat çalıştığını varsayar ve diğer ücretleri içermez.

## AWS tekliflerini ihtiyaç oldukça inceleme

Genel katalog, AWS hesabı veya API anahtarı olmadan güncel AWS public
indekslerinden teklif kodlarını ve konumları keşfeder. Tüm servisleri değil,
yalnızca istenen teklif/konumu indirip indeksler:

```bash
uv run optimizemycosts catalog services --search "Quick Sight"
uv run optimizemycosts catalog regions AmazonQuickSight
uv run optimizemycosts catalog prices AmazonQuickSight --region eu-central-1 --limit 5
uv run optimizemycosts catalog inventory ./terraform --region eu-central-1 --fetch
uv run optimizemycosts catalog inventory plan.json --plan --region eu-central-1 --fetch
```

`prices`, fiyat kademeleri dahil ham AWS ürünlerini ve fiyat koşullarını
döndürür; **aylık maliyet tahmini değildir**. Sonuçları `--sku`,
`--product-family`, tekrarlanabilir `--attribute KEY=VALUE`, `--limit` ve
`--offset` ile daraltabilirsiniz. AWS teklif kodları servis adlarıyla bire bir
örtüşmeyebilir ve her teklif her konumda yayınlanmayabilir. Bir teklifin
bulunması, Terraform maliyet veya tavsiye modelinin de bulunduğu anlamına gelmez.

Kullanıcının seçtiği SKU için `catalog estimate`, Terraform kaynağından bağımsız
bir ham fiyat bileşenini hesaplayabilir:

```bash
uv run optimizemycosts catalog estimate CodeBuild --region us-east-1 \
  --sku REPLACEWITHSKU --unit minutes --quantity 100 --tier-start 0
```

Bu, doğrulanmamış bir senaryodur; otomatik kaynak maliyet modeli değildir.
Bölge, birim, miktar ve kademe başlangıcı açıkça girilmelidir. Yalnızca tek
bölgesel ürün, tek koşulsuz On-Demand şartı ve aynı birimde kesintisiz USD
kademeleri desteklenir; belirsiz veya uyumsuz şartlar hata üretir. Ücretsiz
kademeler fiyat listesinde bulunabilir; uygulanabilirliği ve ortak kullanımı
kullanıcı kontrol etmelidir. `--catalog-url` ve `--offline`, `catalog prices`
ile aynı şekilde çalışır.

`inventory`, kökteki `.tf` kaynaklarını veya `--plan` ile bir Terraform/
Terragrunt plan JSON'undaki yönetilen kaynakları, modül adresleri dahil tarar.
İsme dayalı adaylar **doğrulanmamıştır**; `--map aws_type=OfferCode` ile
eşleştirme belirtilebilir. `related` eşleştirmeleri S3 bucket, Lambda function,
CloudWatch log group, ECR repository, HTTP API, SQS queue, DynamoDB table, SNS
topic ve OpenSearch domain kaynaklarını ilgili servis tekliflerine bağlar;
tam bir kaynak maliyet modeli veya teklifin her fiyatının kaynağa
uygulanabilir olduğunu göstermez. `--fetch` tek adaylı teklifleri açıkça indirir ve
başarısız indirmeleri sıfır olmayan çıkış koduyla bildirir. HCL modül çağrıları,
provider bölgeleri ve dinamik kaynak adetleri çözümlenmez; planlarda provider
alias bölgeleri de çözümlenmez. Kaynak bölgesi bilinmediğinde seçilen bölge
bir varsayımdır. Bilinmeyen veya değişen kaynak bölgeleri indirilmez.

Mevcut Terraform sağlayıcı şemasından kaynak-teklif adaylarını keşfetmek ve
mevcut kullanım kurallarını önbellekteki bölgelerde denetlemek için:

```bash
terraform providers schema -json > provider-schema.json
uv run optimizemycosts catalog schema-candidates provider-schema.json
uv run optimizemycosts catalog resource-coverage provider-schema.json --provider-version 6.73.0
uv run optimizemycosts catalog audit-models --resource aws_s3_bucket --all-regions
uv run optimizemycosts catalog audit-models --all-resources --region eu-central-1
```

`resource-coverage` çevrimdışıdır ve AWS indeksi gerektirmez. Sürüm kullanıcı
tarafından girilir, şema JSON'undan çıkarılmaz; `--lock-file .terraform.lock.hcl`
ile kilit dosyasından okunabilir (rapor `provider_version_source` alanını
kaydeder). Şemadaki her
AWS kaynağının statik ve plan desteğini ayrı gösterir; modelleri kısmi, yalnızca
katalog modeli, bağımsız doğrulaması olmayan doğrudan ücretsiz sınıflandırma
veya desteklenmeyen olarak etiketler. `aws_nat_gateway`, `aws_eip`,
`aws_ebs_volume`, `aws_lb` (ALB/NLB saatlik), `aws_instance`, `aws_db_instance` (MySQL, PostgreSQL ve
MariaDB), `aws_elasticache_replication_group`, `aws_redshift_cluster` ve `aws_opensearch_domain`
`verified` olabilir; bunun için rapor anında tüm doğrulama
kapıları geçmelidir (alıntılanmış AWS dokümanı, gözden geçirilmemiş provider
şeması özniteliği olmaması, katalog fiyatı ve SKU'sunun ham AWS offer
dosyalarından türetilen bağımsız referansla eşleşmesi ve incelenen provider
sürümü). Verified tam fatura anlamına gelmez: NAT veri işleme veya EBS
snapshot gibi kullanıma bağlı ve harici bileşenler dışarıda bırakılmış olarak
listelenir ve asla sıfır sayılmaz; desteklenmeyen yapılandırmalar (regional veya
private NAT, BYOIP/IPAM adresleri, dahil taban değerin üzerindeki gp3, diğer
volume tipleri, Outposts, Spot veya dedicated EC2, diğer RDS motorları, warm OpenSearch düğümleri)
bilinmeyen kalır. Instance tarzı modellerde referans, ham offer dosyalarından türetilen tam bir satır
tablosudur (EC2, RDS, ElastiCache, Redshift, OpenSearch); katalogla iki yönde ve ürünün her anahtar için
gerçekte seçtiği fiyatla karşılaştırılır. Yeni bir provider özniteliği veya
eskimiş fiyat referansı, inceleme yapılana kadar etiketi kaldırır.

AMI işletim sistemini göstermez; bu yüzden EC2 açık bir varsayımla Linux olarak fiyatlanır. Her rapor
(terminal, JSON, Markdown, PR yorumu, SARIF) varsayımı kaynağı ve etkilediği kaynak sayısıyla listeler.
`--assume-os linux` varsayımı açıkça belirtir; `--assume-os none` EC2 instance'larını bilinmeyen bırakır.
Belgelenmiş provider varsayılanları (örneğin RDS `multi_az` veya ElastiCache `engine`) yalnızca yapılandırma
argümanı kesin olarak içermiyorsa uygulanır. Yerleşik spec'ler ayrıca isteğe bağlı veya devre dışı olarak gösterilir.
Kapsam raporu öncelikli kaynaklar için ayrıca ihtiyatlı ücret sınıflandırması,
kanıt bağlantıları ve bilinen bileşen desteğini gösterir. Bağımsız sınıflandırma
kanıtı olmayan kaynaklar, önceki doğrulanmamış doğrudan ücretsiz etiketleri
dahil, ücret sınıflandırmasında bilinmeyen kalır. `service_pricing_reviewed`
yalnızca bağlantıdaki servis fiyatlandırmasının incelendiğini belirtir; modelin
doğrulandığı anlamına gelmez. VPC için doğrudan ücret yok sınıflandırması
yalnızca VPC'nin kendisine aittir; ilişkili servisleri ve trafiği kapsamaz.
VPC Flow Logs için alım ve arşivleme maliyetleri kullanım bilgisi olmadan
bilinmez; ücretsiz sayılmaz.
`schema-candidates` ve `audit-models` çevrimdışıdır ve AWS indekslerinin önbellekte olmasını
gerektirir. `schema-candidates` kaynakları doğrulanmamış teklif adaylarına göre
toplu inceleme gruplarına ayırır; eşleşmeyenleri yalnızca isim önekine göre
gruplar, belirsiz eşleşmeleri ayrı tutar. Gruplar mevcut sınıflandırma ve model
durumlarını sayar; ücret ya da fiyat doğrulamaz. Denetim ayrıca ilgili teklifleri
de önbellekte arar. Sağlayıcı
şemasını ayrıca üretmek için Terraform AWS sağlayıcısı kurulu olmalıdır; araç
Terraform çalıştırmaz veya backend başlatmaz. Şemadaki adaylar isimden veya
mevcut teklif eşleştirmelerinden türetilir, doğrulanmış model değildir. Denetim,
kullanım hesaplamasının kullandığı **aynı** ürün filtrelerini, bölge özelliklerini,
birimleri ve On-Demand kademelerini kontrol eder. Her kural/bölge için
`compatible`, `incompatible` veya `unavailable` döndürür; uyumsuzluk, eksik
veri veya katalog uyarısı varsa çıkış kodu sıfır değildir. Uyumluluk Terraform uygulamasını,
kullanımı, toplam maliyeti veya tavsiye doğruluğunu kanıtlamaz; kural üretmez
ve onaylamaz. Eski önbellek ve eksik ürünler raporlanır; AWS'de hizmetin mevcut
olup olmadığını tek başına kanıtlamaz.
Yeni denetimlerde `reason_code`; usage type eşleşmemesi, ürün filtresi uyuşmazlığı,
birden fazla ürün, geçersiz fiyat koşulu ve erişilemeyen kataloğu ayırır. Bunlar
önbellekteki sorgunun sonucudur, kesin kök neden değildir; eski önbellek uyarıları
ayrıca değerlendirilmelidir.

Katalog ayrıca yenilendikten önceki ve sonraki denetimleri kaydedip çevrimdışı
karşılaştırabilirsiniz:

```bash
uv run optimizemycosts catalog audit-models --resource aws_s3_bucket --region eu-central-1 > before.json
# İlgili kataloğu ayrıca yenileyip aynı seçimi tekrar denetleyin.
uv run optimizemycosts catalog audit-models --resource aws_s3_bucket --region eu-central-1 > after.json
uv run optimizemycosts catalog compare-model-audits before.json after.json
```

Denetimin çıkış kodu sıfır olmasa da JSON yazılır. Karşılaştırma katalog
filtrelerini, SKU, birim, geçerlilik tarihi ve fiyat kademelerini; eklenen,
çıkarılan veya çözümlenemeyen sonuçları kontrol eder. Bunlarda değişiklik,
çözümlenemeyen sonuç veya katalog uyarısı varsa inceleme ister ve sıfır olmayan
kodla çıkar. Yalnızca katalog yayın tarihi değişiklikleri ayrıca raporlanır.
İki snapshot da ürün kullanım türünü içeriyorsa bu türdeki değişiklikler de
bildirilir.
İki dosya da güncel denetim şemasını kullanmalıdır; eski raporları yeniden
üretin. Parmak izi Terraform kontrollerini veya tavsiye mantığını kapsamaz,
dosyalar imzalı değildir; temiz karşılaştırma maliyet veya tavsiye doğruluğunu
kanıtlamaz.

Sıkıştırılmış SQLite kataloğu teklif/konum bazında
`${XDG_CACHE_HOME:-~/.cache}/optimizemycosts/offer-catalog-v2/` altında
saklanır. İndeks ve teklifler 24 saat önbelleklenir; `--offline` yalnızca
mevcut kayıtları kullanır ve eski kayıtlar için uyarır. Yenileme başarısızsa
eski veri uyarıyla kullanılabilir. İlk indirme, geçici AWS JSON dosyası ve
SQLite indeksi için disk alanı gerektirir; 2 GiB üzerindeki indirmeler
reddedilir. Docker'da önbelleği korumak için container UID 1001'in yazabildiği
kalıcı volume gerekir. Mevcut `aws-regional` maliyet modelleri uyumlu genel
katalog önbelleğini kullanabilir; diğer ham teklifler henüz modellenmemiştir.
Haftalık CI tüm lazy kataloğu değil, desteklenen paketli fiyatları yeniler;
genel katalog ihtiyaç olduğunda yenilenir.

### İsteğe bağlı: offline teklif kataloğu ön indirme

Bu bölüm üretici veya AWS'den doğrudan indirme içindir; hedeflenen son kullanıcı
deneyiminde zorunlu bir adım değildir. Planlanan GHCR dağıtımı hazır parçaları
gerektikçe indirecektir; otomatik varsayılan henüz kullanıma hazır değildir.
Bugün varsayılan `public` fiyat kaynağı sınırlı, uygulamayla gelen kataloğu
kullanır. Dağıtılmış katalog için `--pricing-source distributed` ve katalog
adresi açıkça seçilmelidir; offline kullanım için gerekli parçalar kalıcı
depolamada önceden bulunmalıdır.

Seçili teklif ve konumları önceden indirin veya tüm teklifleri ve her birinin
yayınlanmış konumlarını açıkça seçin:

```bash
uv run optimizemycosts catalog preload \
  --service AmazonQuickSight --service AmazonS3 --region eu-central-1
uv run optimizemycosts catalog preload --all-services --all-regions
uv run optimizemycosts catalog prices AmazonQuickSight --region eu-central-1 --offline
```

Ön indirme AWS public dosyalarını kimlik bilgisi olmadan indirir; Terraform
kodunu veya planı okumaz ve göndermez. Sonrasında `--offline` katalog
sorguları ve `--pricing-source aws-regional --offline` tahminleri yerel
kayıtları kullanır; tahminler yine yukarıdaki destekli modellerle sınırlıdır.
Tam indirme önemli miktarda bant genişliği, zaman ve disk alanı gerektirebilir;
gerçek boyut AWS verisine bağlıdır. Teklif başına varsayılan 2 GiB indirme
sınırı `--max-offer-gib` ile değiştirilebilir. İndeksleme sırasında hem geçici
JSON hem SQLite dosyası için disk alanı gerekir.

Ön indirme servis ve bölge indekslerini yeniler, sürümlü URL'leri doğrular ve
değişmeyen SQLite dosyalarını tekrar kullanır. Kesintiden sonra devam etmek
veya değişen sürümleri yenilemek için aynı komutu tekrar çalıştırın. İndirmeler
sınırlı sayıda yeniden denenir ve varsayılan olarak sıralıdır. Aynı servisin
bölgelerini eşzamanlı işlemek için `--workers 2` ile `--workers 8` arası
kullanılabilir. Paralellik ağ, bellek ve geçici disk kullanımını artırır ve
AWS throttling sınırlarına takılabilir. Aynı önbellek veya çıktı dizinine
birden fazla üreticiyi eşzamanlı çalıştırmayın. İlerleme stderr'e, JSON
sonuçları ve konum bazlı hatalar stdout'a yazılır. Hata veya seçilen konumun
bir serviste bulunmaması sıfır olmayan çıkış kodu üretir; tamamlanmış kayıtlar
kullanılabilir kalır. Eski veri başarılı yenileme olarak raporlanmaz. Tüm
kataloğun oluştuğunu varsaymadan önce sonucu kontrol edin.

Kapsam, AWS public teklif indekslerinin yayınladığı bölgesel teklif
dosyalarıdır. Bu dosyalardaki ürünler ve koşul tipleri korunur; ayrı Savings
Plans fiyat listeleri, hesaba özel fiyatlar ve teklif dışındaki diğer veriler
henüz dahil değildir. AWS her servis/konum çiftini yayınlamayabilir. Mevcut
haftalık workflow bu tam kataloğu indirmez; düzenli güncelleme için ön indirme
komutunu kalıcı depolaması olan bir makinede zamanlayabilirsiniz. SQLite
dosyaları Docker çalıştırmaları arasında UID 1001'in yazabildiği bir volume
ile kullanılabilir.

### Yerel SQLite dağıtım prototipi

Üretici, AWS JSON dosyalarını bir kez indirip SQLite'a dönüştürür. Önceden
indirilmiş kayıtları dağıtım dizinine aktarın ve yalnızca bu dizini yerelde
servis edin:

```bash
uv run optimizemycosts catalog preload --service AmazonEC2 --region eu-central-1
uv run optimizemycosts catalog export "$HOME/omc-catalog-export"
python -m http.server 8765 --bind 127.0.0.1 --directory "$HOME/omc-catalog-export"
```

Başka bir terminalde istemci, analiz sırasında yalnızca ihtiyaç duyduğu hazır
SQLite parçasını indirir:

```bash
uv run optimizemycosts estimate ./terraform --pricing-source distributed \
  --catalog-url http://127.0.0.1:8765 --json
uv run optimizemycosts scan-plan plan.json --pricing-source distributed \
  --catalog-url http://127.0.0.1:8765 --json
uv run optimizemycosts catalog prices AmazonEC2 --region eu-central-1 \
  --catalog-url http://127.0.0.1:8765 --limit 1
```

`--catalog-url` yerine `OPTIMIZEMYCOSTS_CATALOG_URL` da kullanılabilir.
İstemci Terraform kodunu veya planı göndermez ve AWS'ye ham JSON isteği
yapmaz; katalog sunucusu istenen parça hash'ini ve istemci IP'sini görebilir.
İndirilmiş parçalar aynı URL ile `--offline` kullanılarak ağsız okunabilir.
Eksik veya bozuk parçalar bilinmeyen maliyet olarak bildirilir; sessizce
AWS'ye geçiş yapılmaz. Kaynak eşleştirmeleri ve maliyet hesapları mevcut
desteklenen modellerle sınırlıdır.

Export yalnızca kaynak önbellekte bulunan parçaları yayınlar; tüm AWS'nin
indirildiğini varsaymaz. Yenilemek için önce `preload`, ardından aynı dizine
`export` çalıştırın. İçerik adresli eski parçalar mevcut istemciler için
korunur; otomatik temizlik henüz yoktur. Manifest 24 saat önbelleklenir,
parçalar SHA-256 ve SQLite metadata ile doğrulanır; her parça en fazla 2 GiB
olabilir. Hash, indirilen dosyanın manifestle eşleştiğini doğrular, ancak
manifest imzalanmadığından kaynağın güvenilir olduğunu kanıtlamaz. HTTPS veya
yalnızca localhost HTTP kabul edilir. Bu yerel prototip; genel hosting ve
haftalık otomatik yayın henüz kurulmuş değildir.

Export'u yerel bir OCI image layout olarak hazırlamak için:

```bash
uv run optimizemycosts catalog export-oci "$HOME/omc-catalog-export" "$HOME/omc-catalog-oci"
```

Üretici, seçili teklifleri yenileyip OCI snapshot'ını tek komutla da
hazırlayabilir:

```bash
uv run optimizemycosts catalog prepare-oci "$HOME/omc-catalog-oci" \
  --service AmazonQuickSight --region eu-central-1
# Her servis ve yayınlanmış konum için açık tercih:
uv run optimizemycosts catalog prepare-oci "$HOME/omc-catalog-oci" \
  --all-services --all-regions
```

Üretici AWS sürümlerini kontrol eder ve değişmeyen SQLite dosyalarını yeniden
indirmez. Yalnızca başarıyla kontrol edilmiş ve halen listelenen kayıtlar
snapshot'a eklenir; AWS bölge indeksi boş olan servisler `empty` olarak
raporlanır. İndirme hatası veya açıkça seçilen bir konumun listelenmemesi OCI
indeksinin değiştirilmesini engeller. Başarısızlıktan önce yenilenmiş önbellek
kayıtları korunur; aynı komut tekrar çalıştırılabilir. Geçici export parça
parça OCI layout'a taşınır; iki yeni tam kopya tutulmaz. Üretici önbelleğine
ek olarak yaklaşık bir katalog kopyası, korunan eski OCI blob'ları, indirme ve
indeksleme geçici dosyaları ve ek yük için alan ayırın. Export ve çıktı farklı
dosya sistemlerindeyse kopyalama sırasında geçici olarak bir parça daha alan
gerekebilir. Komut registry'ye yayın yapmaz.

Layout bir katalog indeksi, her servis için bir OCI artifact manifesti ve her
konum için bir SQLite blob içerir. Yalnızca export edilmiş parçalar eklenir.
Tekrar çalıştırıldığında doğrulanmış blob'lar kullanılır, eski blob'lar korunur
ve doğrulama başarılıysa layout indeksi atomik olarak değiştirilir. Bu komut
registry'ye yayın yapmaz.

Dağıtım istemcisi **public** GHCR kataloğunu OCI URL ile de okuyabilir.
Aşağıdaki adres örnektir; şu anda yayınlanmış bir katalog değildir:

```bash
uv run optimizemycosts scan-plan plan.json --pricing-source distributed \
  --catalog-url oci+https://ghcr.io/example-owner/omc-catalog:latest --json
```

Public GHCR için anonim indirme token'ı otomatik alınır; kullanıcıdan GitHub
veya AWS anahtarı istenmez. Private GHCR paketleri için güvenilir ortamda
`OPTIMIZEMYCOSTS_GHCR_USERNAME` ve `OPTIMIZEMYCOSTS_GHCR_TOKEN` birlikte
tanımlanabilir. Token'ın paket okuma yetkisi olmalıdır; kaynak dosyalara,
komut argümanlarına veya loglara yazılmamalıdır. Kimlik bilgileri yalnızca GHCR
token endpoint'inde kullanılır, blob yönlendirmesine aktarılmaz.
Yerel test için `oci+http://127.0.0.1:PORT/repository:tag` kullanılabilir.
İstemci indeksi, seçilen servis manifestini ve yalnızca gerekli SQLite
parçasını indirir. İndeks 24 saat önbelleklenir; servis manifesti ve parça
SHA-256 ile doğrulanır. Önbellekteki kayıtlar offline kullanılabilir. Registry
istenen repo, parça hash'i ve istemci IP'sini görür; Terraform kodu veya planı
gönderilmez. Katalog indeksi imzalı değildir; hash'ler yayıncının kimliğini
değil, parçanın indeksle tutarlılığını doğrular.

İsteğe bağlı [OCI katalog yayın workflow'u](.github/workflows/publish-oci-catalog.yml)
tüm yayınlanmış konumları hazırlar, ayrı GHCR paketine aday sürümü yükler,
kök digest'i doğrular ve ancak sonra `latest` etiketini günceller. Üretim yayını
GitHub'da henüz çalıştırılmamıştır. Haftalık zamanlama salı 01.37 UTC
(Türkiye saatiyle 04.37) olup repo değişkeni
`OMC_CATALOG_PUBLISH_ENABLED` değeri `true` yapılmadıkça kapalıdır; elle
tam yayın için `publish` onayı gerekir. Elle seçilen `verify` ise iki
QuickSight bölgesini ayrı bir `-aws-catalog-smoke` paketine yükler, geri indirip
digest'i doğrular ve `latest` etiketini değiştirmez. Elle seçilen `prepare_only`
tüm kataloğu GHCR'ye giriş yapmadan, paket yüklemeden ve `latest` etiketini
değiştirmeden hazırlar; parça sayısını, hazırlık süresini ve hazırlık sonrası
disk kullanımını raporlar, üretici önbelleğini sonraki çalıştırma için
kaydetmeyi dener. AWS fiyat
listeleri yine indirilir; runner süresi, disk alanı ve private Actions kotası
kullanılır. `verify_full` ise tüm kataloğu ayrı bir `-aws-catalog-candidate`
paketine çalıştırmaya özel etiketle yükler, kök digest'i doğrular ve seçmeli
OpenSearch fiyatlaması ile çevrimdışı CLI tahminini sınar. Katalog tamamını
tekrar indirmez veya `latest` etiketini güncellemez. Aday paket oluşturabilir
ve tam kataloğu yükler; mevcut bir aday paketin görünürlüğünü önce kontrol
edin. Tam aday yüklemesi ve bu kontroller GitHub'da başarılı oldu; bu, her
servisin maliyet modelinin doğrulandığı anlamına gelmez. `publish`, `verify`,
`verify_full` ve `prepare_only` seçeneklerinden
yalnızca biri seçilmelidir. Ardından verify workflow kimlik bilgileriyle istemcinin yalnızca
istenen bölgeyi indirdiği ve çevrimdışı okuduğu doğrulanır. Önceki tek bölgeli
ORAS gidiş-dönüşü ve iki bölgeli istemci doğrulaması GHCR'de başarılı oldu.
Test ayrıca boş ve ayrı bir test önbelleğiyle başlar; iki geçerli konumun
yanında listelenmeyen bir konum seçerek hazırlığın kısmi snapshot yayınlamadan
başarısız olduğunu kontrol eder. Önbelleği kaydedip geri yükler, iki SQLite
parçasını karşılaştırır ve yalnızca geçerli konumlarla tekrar dener. Değişmeyen
sürümler yeniden kullanılmalıdır. Başarılı hazırlık ve hata sonrası devam
önbellek testleri GitHub'da geçti.
Senaryo listelenmeyen konumu sınar; yarıda kesilen indirmeyi veya runner
sonlanmasını simüle etmez. Test paket ve aday
etiket oluşturur, görünürlüğü değiştirmez. Yeni GHCR paketleri varsayılan olarak
private'tır; mevcut bir test paketinin görünürlüğünü çalıştırmadan önce kontrol
edin. Private paket erişimi, runner disk alanı ve GitHub kullanım limitleri
uygun görülmeden tam yayını etkinleştirmeyin.

Workflow dört worker kullanır ve hazırlık başarısız olsa bile tamamlanan
önbelleği kaydetmeye çalışır. İptal veya runner hatası kaydı engelleyebilir;
GitHub önbelleği silebilir ya da kota yetersiz kalabilir. Bu durumlarda tam AWS
indirmesi tekrar gerekebilir. GitHub'daki tam `prepare_only` çalışması yaklaşık
20 dakikada başarılı oldu; hazırlık ve önbellek kaydından sonra runner'da
6,3 GB boş alan kaldı. Sonraki tam aday çalışması toplam yaklaşık 53 dakika,
yükleme ve digest doğrulaması yaklaşık 47 dakika sürdü; yükleme sırasındaki disk
kullanımı henüz doğrulanmadı. Aday etiketler ve eski OCI blob'ları otomatik silinmez. Public repo
standart runner'ları şu anda ücretsizdir; private repo kullanımında limit ve
olası ücret vardır. Örnek URL kullanıma hazır bir endpoint değildir.
Yukarıdaki HTTP(S) dağıtımı da desteklenmeye devam eder.

#### Docker ile kalıcı katalog

Yerel imajı oluşturup EC2 ve RDS için bir bölgeyi önceden indirin:

```bash
docker build -t optimizemycosts:catalog-local .
docker run --rm \
  --mount type=volume,source=optimizemycosts-aws-catalog,target=/home/omc/.cache \
  optimizemycosts:catalog-local \
  catalog preload --service AmazonEC2 --service AmazonRDS --region us-east-1
```

Docker yeni volume'u otomatik oluşturur. İmaj, önbellek dizinini container
kullanıcısı UID 1001'e ait oluşturur; mevcut bir volume kullanıyorsanız yazma
izinlerini ayrıca doğrulayın. Aynı volume'u sonraki çalıştırmalarda bağlayın:

```bash
docker run --rm --network none \
  --mount type=volume,source=optimizemycosts-aws-catalog,target=/home/omc/.cache,readonly \
  optimizemycosts:catalog-local \
  catalog prices AmazonEC2 --region us-east-1 --limit 1 --offline
```

`--network none` bu sorgunun ağ erişimini tamamen kapatır. Volume, container
silinse veya imaj yeniden oluşturulsa da kalır; `docker volume rm` veri siler.
Tüm teklif ve konumları indirmek için ilk komuttaki `catalog preload`
argümanlarını `--all-services --all-regions` ile değiştirin. Bu büyük bir
indirmedir; tüm katalog önceden imajın içinde bulunmaz.

## Fiyat kaynakları ve tahmin sınırları

- `--pricing-source public`, paketli kataloğu kullanır; gerektiğinde public
  kataloğu HTTPS üzerinden yeniler ve yerelde 24 saat önbelleğe alır. Bu
  varsayılan seçenektir ve AWS hesap kimlik bilgisi gerektirmez.
- `--pricing-source aws-regional`, `estimate`, `scan` ve `scan-plan` için
  isteğe bağlıdır. Desteklenen bir fiyat gerektiğinde yalnızca ilgili servis ve
  bölgenin resmî AWS public offer dosyasını indirir. İstek URL'si servis ve
  bölgeyi belirtir; AWS kimlik bilgisi veya proje kodu gönderilmez. İşlenen destekli fiyatlar
  `${XDG_CACHE_HOME:-~/.cache}/optimizemycosts/regional-v1/` altında 24 saat
  önbelleklenir. Yenileme başarısızsa eski önbellek uyarıyla kullanılabilir;
  bulunamayan veya desteklenmeyen fiyatlar bilinmiyor olarak kalır.
- `--offline` fiyat için ağ isteği yapmaz: `public` paketli kataloğu,
  `aws-regional` ise yalnızca önceden indirilmiş bölgesel önbelleği kullanır.
  Eksik bölgesel önbellek sıfır değil, bilinmiyor olarak bildirilir.
- `--pricing-source api`, kimlik doğrulamalı AWS Price List API’sini sorgular.
- AWS profili kullanmak için `--pricing-source api --profile <ad>` seçin.
- `--offline`, `--pricing-source api` ile birlikte kullanılamaz.
- `--pricing-source none`, fiyat kullanmadan yapısal tarama yapar.

Örnek:

```bash
uv run optimizemycosts estimate ./terraform --region eu-central-1 \
  --pricing-source aws-regional --json
```

Bölgesel kaynak şimdilik paketli katalogla aynı seçili fiyat bileşenlerini
modeller; tüm AWS servislerini veya fiyat boyutlarını desteklemez. AWS her
servisi veya bölgeyi aynı formatta sunmaz. İlk istekte ilgili bölgesel servis
dosyasının tamamı indirilir (EC2 yüzlerce MB olabilir), geçici olarak diske
yazılır ve akış halinde işlenir; 2 GiB üzerindeki indirmeler reddedilir.
Yalnızca sıkıştırılmış normalize sonuç saklanır. Container çalıştırmaları
arasında önbelleği kullanmak için yazılabilir, kalıcı bir volume gerekir.
Yayın tarihi fiyat bazında belirtilir; servislerin katalog tarihleri farklı olabilir.

Otomatik public katalog yenilemesi için ayarlı URL herkese açık olmalıdır;
private depodaki dosyaya anonim erişilemez. Gerekirse
`OPTIMIZEMYCOSTS_AWS_CATALOG_URL` ile erişilebilir bir katalog URL’si belirtin
veya paketli katalog için `--offline` kullanın.

[Katalog workflow’u](./.github/workflows/update-aws-price-catalog.yml)
desteklenen bölgesel fiyatları pazartesi 23.17 UTC'de (Türkiye saatiyle salı
02.17) yeniler, kataloğu ve testleri doğrular,
ardından Docker yayın workflow’unu başlatır. Başlatılan derleme ayrı çalışır;
yayın hataları için o çalışmanın sonucunu kontrol edin. Offline kullanımda yeni
katalog için güncel imajın çekilmesi gerekir.

Saatlik yinelenen ücretlerde, uygun olduğu yerde **ayda 730 saat** varsayılır.
Raporlar mevcut fiyat kaynağı bilgilerini (SKU ve katalog tarihi gibi) içerir.
Tahminler gerçek AWS harcaması değildir; indirimler, Savings Plans, Reserved
Instances, vergiler, veri aktarımı, istek hacmi, depolama büyümesi, autoscaling,
backup ve diğer kullanıma bağlı ücretler hariç olabilir. Tahminin olmaması
ücretsiz olduğu anlamına gelmez.

## Gizlilik ve güvenlik

Yerel taramalar kaynak kodunu veya plan JSON’unu OptimizeMyCosts’a yüklemez.
Public fiyat modu, AWS public fiyatlarından üretilen proje kataloğunu indirebilir;
bölgesel mod public servis/bölge dosyalarını doğrudan AWS'den indirir; API modu, ayarlı AWS
kimlik bilgilerinizle fiyat sorguları gönderir. İsteğe bağlı GitHub workflow’u,
pull request’e eklenmiş planları GitHub Actions içinde işler.

Plan JSON’larını hassas bilgi içerebilecek dosyalar olarak değerlendirin.
Depoya eklemeden, paylaşmadan veya issue’ya koymadan önce içeriğini inceleyip
gerekirse temizleyin. Güvenlik açığı bildirmek için
[güvenlik politikasına](./SECURITY.md) bakın.

## Katkıda bulunma

Katkılarınızı bekliyoruz. Pull request açmadan önce:

1. Geliştirme bağımlılıklarını `uv sync --extra dev --extra catalog-build` ile kurun.
2. Testleri `uv run pytest` ile çalıştırın.
3. Kaynak adapter’ı ekliyorsanız create, update ve delete davranışları için fixture ekleyin.
4. Fiyat varsayımlarını ve kaynaklarını belirtin; bulunamayan fiyatları boş bırakın.
5. Davranış değiştiğinde belgelenen kapsamı güncelleyin.

Üretilmiş Terragrunt plan fixture’ı sentetiktir; regresyon testi Terraform,
AWS kimlik bilgisi veya ağ erişimi olmadan çalışır.
[Katkı rehberi](./CONTRIBUTING.md), [roadmap](./ROADMAP.md) ve
[katalog şeması](./CATALOG_SCHEMA.md) için ilgili belgelere bakın.

Çevrimdışı statik taramayı `uv run python -m scripts.benchmark_terragrunt
--units 500` ile ölçün. Benchmark geçici sentetik bir dizin oluşturur, süre ve
kaynak sayısını bildirir; performans garantisi değildir.

## Proje durumu

OptimizeMyCosts erken geliştirme aşamasındadır. Bulguları karar desteği olarak
kullanın; altyapıyı değiştirmeden önce varsayımları ve AWS fiyatlarını doğrulayın.
Son değişiklikler için [changelog’a](./CHANGELOG.md) bakın.

## Lisans

[MIT](./LICENSE)
