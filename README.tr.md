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
  <a href="./SECURITY.md"><img src="https://img.shields.io/badge/security-local--first%20%2F%20zero--trust-blueviolet.svg" alt="Zero-Trust"></a>
  <a href="https://astral.sh/"><img src="https://img.shields.io/badge/managed%20by-uv-DE5FE9.svg?logo=astral&logoColor=white" alt="uv"></a>
  <a href="./CONTRIBUTING.md"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg" alt="PRs Welcome"></a>
</p>

<p align="center">
  <strong>Terraform ve Terragrunt için kanıtlı AWS maliyet analizi — yerel analiz, sıfır-güven ve bilinmeyenler konusunda dürüst.</strong><br>
  Paketli katalogla çevrimdışı çalışır (isteğe bağlı <code>aws-regional</code> / <code>distributed</code> kaynakları yalnızca fiyat verisi indirir) — AWS kimlik bilgisi, API anahtarı veya sahte <code>$0</code> toplamları yok.
</p>

<p align="center">
  <img src="assets/demo.gif" alt="OptimizeMyCosts Terminal Demo" width="900">
</p>

---

## Neden OptimizeMyCosts?

- **Sıfır-güven ve yerel-öncelikli:** Paketli AWS fiyat kataloğuyla tamamen çevrimdışı çalışır. Asla `terraform apply` çalıştırmaz, AWS kimlik bilgisi istemez ve HCL veya plan JSON dosyalarınızı dış bir servise göndermez.
- **Kanıtlı modeller, sahte `$0` yok:** **26 doğrulanmış AWS kaynak modelinin** tamamı ham AWS Price List offer dosyalarından bağımsız olarak türetilen `price-evidence.json` ve SKU kaynağıyla doğrulanır. Modellenmeyen, dinamik veya kullanıma bağlı maliyetler asla sıfır sayılmaz; nedenleri ve `cost_completeness` kırılımıyla açıkça `unknown` raporlanır.
- **Hızlı statik + kesin plan analizi:** `estimate`, Terraform çalıştırmadan Terraform modüllerini ve iç içe Terragrunt birimlerini tarar (100 birim ~0,23 sn); `scan-plan`, pull request'lerde `terraform show -json` plan farklarını `--fail-on-cost-increase` eşiğiyle denetler.
- **Doğrulanmış tasarruf önerileri:** Somut alternatifleri (Graviton, güncel nesil EC2, `gp2 → gp3`, Fargate ARM64, non-prod Single-AZ/NAT) aynı katalogla yeniden fiyatlar; Terminal, JSON, Markdown, CSV ve SARIF raporları üretir.

---

## Hızlı başlangıç

### Seçenek 1: Docker (CI/CD ve kurulumsuz)

```bash
docker pull ghcr.io/kaanthealien/optimizemycosts:latest

# Terraform plan JSON inceleme (salt-okunur, non-root, çevrimdışı)
docker run --rm --network none --read-only \
  -v "$(pwd):/workspace:ro" \
  ghcr.io/kaanthealien/optimizemycosts:latest \
  scan-plan /workspace/plan.json --offline
```

### Seçenek 2: Python + uv

Python 3.11+ ve [uv](https://docs.astral.sh/uv/) gerekir.

```bash
git clone https://github.com/kaanthealien/optimizemycosts.git
cd optimizemycosts
uv sync --extra dev --extra catalog-build

# Örnek planı çevrimdışı tara
uv run optimizemycosts scan-plan examples/terraform-plan.json --offline

# Veya Terraform çalıştırmadan HCL/Terragrunt kaynaklarını doğrudan tahminle
uv run optimizemycosts estimate examples/ --offline
```

---

## Temel kullanım akışları

### 1. Terraform ve Terragrunt planlarını inceleme (`scan-plan`)

Normal iş akışınızla plan JSON üretin (`terraform plan -out=tfplan && terraform show -json tfplan > plan.json`), ardından maliyet farkını yerelde veya CI'da inceleyin:

```bash
# Terminal özeti
uv run optimizemycosts scan-plan plan.json --offline

# Çoklu Terragrunt planları + CI maliyet kapısı + Markdown çıktı
uv run optimizemycosts scan-plan ./plans/ --offline \
  --format markdown \
  --fail-on-cost-increase 100
```

Desteklenen çıktı biçimleri: terminal tablosu (varsayılan), `--json`, `--format markdown`, `--format csv` ve `--format sarif`. Hassas plan alanları (`before_sensitive` / `after_sensitive`) hiçbir çıktıya sızdırılmaz.

> **Maliyet kapısı sınırı:** `--fail-on-cost-increase` **yalnızca bilinen, modellenmiş artışları** değerlendirir. `unknown` kaynaklar, hariç tutulan bileşenler ve manuel senaryolar hesaba katılmaz; dolayısıyla kapının geçmesi toplam maliyetin eşik altında kalacağını garanti etmez.

### 2. Terraform çalıştırmadan statik maliyet tahmini (`estimate`)

`estimate`, yerel Terraform modüllerini ve Terragrunt ağaçlarını (`terragrunt.hcl`, `include`, `locals`, `generate`, `.tfvars`, `for_each`, `.terraform/modules`, `.terragrunt-cache`, `--module-source-map`) Terraform çalıştırmadan çözümler:

```bash
# Paketli 6 bölgeli katalogla çevrimdışı statik tahmin
uv run optimizemycosts estimate ./live --offline --region eu-central-1

# Fiyatlanan bileşenleri farklı bölgelerle karşılaştır
uv run optimizemycosts estimate ./terraform --offline \
  --compare-region us-east-1 --compare-region us-west-2

# Kullanıma bağlı servisler için örnek kullanım profili ekle (small | medium | large)
uv run optimizemycosts estimate ./terraform \
  --pricing-source aws-regional --usage-profile small

# Veya kaynak bazında kesin kullanım miktarları ver
uv run optimizemycosts estimate ./terraform \
  --pricing-source aws-regional --usage-file usage.json --json
```

Örnek `usage.json`:

```json
{
  "aws_s3_bucket.data": {"standard_storage_gb_month": 60000},
  "aws_lambda_function.worker": {"monthly_requests": 1000000, "monthly_duration_gb_seconds": 400000},
  "aws_cloudwatch_log_group.logs": {"standard_custom_ingested_gb": 100, "stored_gb_month": 200},
  "aws_flow_log.vpc": {"monthly_cloudwatch_ingested_gb": 50},
  "aws_dynamodb_table.data": {"monthly_read_request_units": 1000000, "monthly_write_request_units": 500000, "stored_gb_month": 50},
  "aws_sqs_queue.jobs": {"monthly_standard_request_units": 1000000}
}
```

> **Not:** Kullanım profilleri (`--usage-profile`) örnek senaryolardır; `usage_profile` alanında ayrı gösterilir ve bilinen sabit maliyet alt toplamına eklenmez. Statik taramada uzak modülleri çözümlemek için `terraform init` / `terragrunt init` çalıştırabilir veya `--module-source-map map.json` verebilirsiniz.

### 3. Maliyet optimizasyonu önerileri

`estimate`, taban tahmini değiştirmeden kaynaklara kanıtlı tasarruf önerileri ekler:

| Tür | Davranış | Örnekler |
|---|---|---|
| `price` | Aynı model ve katalogla yeniden fiyatlanır; yalnızca daha ucuzsa gösterilir | EC2, RDS, ElastiCache ve OpenSearch Graviton; güncel nesil EC2 (`t2/m4/c4/r4`); `gp2 → gp3`; Fargate ARM64 |
| `conditional` | Non-production veya mimari koşul sağlandığında aynı şekilde fiyatlanır | `dev`/`staging`/`qa` birimlerinde Single-AZ RDS ve tek NAT Gateway; S3/DynamoDB için Interface yerine Gateway VPC endpoint |
| `configuration` | Tutarı uydurmadan kullanıma bağlı maliyet kalıplarını işaretler | Retention tanımlı olmayan CloudWatch Log Group'ları; `x86_64` Lambda fonksiyonları; `io1` diskler |

### 4. Katalog mimarisi ve fiyat kaynakları

OptimizeMyCosts asla kimlik doğrulamalı AWS Pricing API'sine çıkmaz veya IaC kodunuzu üçüncü parti bir fiyat sunucusuna göndermez. Fiyatlandırma motoru üç katmanlı bir mimari üzerine kuruludur:

| Kaynak (`--pricing-source`) | Nasıl çalışır | En uygun kullanım |
|---|---|---|
| `public` *(varsayılan)* | Paketli, SHA-256 doğrulamalı 6 bölgeli katalog (`us-east-1`, `us-west-2`, `eu-west-1`, `eu-central-1`, `ap-southeast-1`, `ap-northeast-1`) | Anında çevrimdışı CI ve yerel çalıştırma |
| `aws-regional` | Yalnızca gereken servis/bölge için herkese açık AWS Price List JSON'unu kimlik bilgisiz akışla okur ve yerel SQLite olarak indeksler | Tüm AWS bölgeleri ve kullanıma dayalı modeller |
| `distributed` | HTTP(S) dizininden veya OCI registry'den yalnızca gereken SHA-256 doğrulamalı SQLite parçalarını indirir (`--catalog-url` / `OPTIMIZEMYCOSTS_CATALOG_URL`) | AWS'ye doğrudan çıkmadan hızlı, paylaşımlı ekip/CI kataloğu |

**Katalog ve kanıt hattı nasıl çalışır?**
- **İçerik adresli SQLite parçaları:** `catalog preload`, ham AWS offer dosyalarını servis/bölge bazlı SQLite veritabanlarına indeksler (değişmeyen sürümleri tekrar indirmez). `catalog export` ve `catalog prepare-oci`, bunları içerik adresli HTTP(S) veya OCI image layout olarak paketler (servis başına bir artifact manifesti, bölge başına bir SQLite blob'u).
- **Seçmeli ve doğrulanabilir indirme:** İstemci kök manifesti 24 saat önbellekler, yalnızca taranan kaynakların ihtiyaç duyduğu SQLite parçalarını indirir, SHA-256 digest ve SQLite metaverisini doğrular; önbelleğe alındıktan sonra tamamen `--offline` çalışır. Eksik veya bozuk parçalar sessizce AWS'ye düşmez, `unknown` kalır.
- **Bağımsız 4 kapılı `verified` kanıtı:** Kayıtlı her model, tahmin motoruyla kod paylaşmayan `scripts/verify_price_evidence.py` tarafından ham AWS offer dosyalarından türetilen `price-evidence.json` / `price-evidence-tables.json.gz` ve tam `hashicorp/aws v6.74.0` şema öznitelik incelemesiyle doğrulanır.

```bash
# Seçili servis/bölgeleri yerel SQLite önbelleğine indir (AWS kimlik bilgisi gerekmez)
uv run optimizemycosts catalog preload --service AmazonEC2 --service AmazonS3 --region eu-central-1

# Önbellekteki SQLite parçalarını HTTP(S) veya OCI dağıtımı için dışa aktar
uv run optimizemycosts catalog export "$HOME/omc-catalog-export"
uv run optimizemycosts catalog prepare-oci "$HOME/omc-catalog-oci" --service AmazonEC2 --region eu-central-1

# Dağıtık HTTP(S) veya OCI kataloğunu kullan (private GHCR için OPTIMIZEMYCOSTS_GHCR_USERNAME ve OPTIMIZEMYCOSTS_GHCR_TOKEN)
uv run optimizemycosts scan-plan plan.json --pricing-source distributed \
  --catalog-url oci+https://ghcr.io/<sahip>/<katalog>:latest --json

# Terraform provider şemasındaki tüm kaynakları çevrimdışı denetle
uv run optimizemycosts catalog resource-coverage schema.json --provider-version 6.74.0
```

---

## CLI komut referansı

### Ana komutlar

| Komut | Amaç |
|---|---|
| `optimizemycosts estimate PATH` | Yerel Terraform/Terragrunt HCL üzerinden statik maliyet ve öneri tahmini (Terraform çalıştırmaz) |
| `optimizemycosts scan-plan PATH` | `terraform show -json` plan dosyalarında maliyet farkı incelemesi (`--fail-on-cost-increase`, JSON/Markdown/CSV/SARIF) |
| `optimizemycosts scan PATH` | Statik Terraform ve Docker maliyet/risk taraması |
| `optimizemycosts catalog ...` | AWS Price List kataloglarını keşfetme, inceleme, doğrulama, ön indirme ve dağıtma |

### `catalog` alt komutları

| Grup | Alt komutlar | Amaç |
|---|---|---|
| **Keşif ve Sorgu** | `services`, `regions`, `prices`, `estimate`, `batch-estimate` | AWS teklif kodlarını/bölgelerini listeleme, ham SKU/katman inceleme ve çok bölgeli bileşen senaryoları çalıştırma |
| **Doğrulama ve Denetim** | `resource-coverage`, `schema-candidates`, `inventory`, `audit-models`, `compare-model-audits` | Terraform provider şemasındaki tüm kaynakları 4 `verified` kapısına göre çevrimdışı denetleme ve kullanım modeli uyumluluğunu kontrol etme |
| **Ön İndirme ve Dağıtım** | `preload`, `export`, `export-oci`, `prepare-oci` | Yerel SQLite önbelleği ve içerik adresli HTTP(S) veya OCI registry katalog paketleri oluşturma |

---

## AWS fiyatlandırma kapsamı

### 26 doğrulanmış sabit ve provisioned model

Aşağıdaki her model dört otomatik doğrulama kapısından (`catalog resource-coverage`) geçer: alıntılanmış AWS dokümantasyonu, tam provider şema öznitelik incelemesi (`hashicorp/aws v6.74.0`), ham AWS offer dosyalarından bağımsız fiyat/SKU doğrulaması ve hariç tutulan bileşenlerin açık bildirimi.

| Aile | Desteklenen Terraform kaynakları |
|---|---|
| **Hesaplama ve Konteyner** | `aws_instance`, `aws_autoscaling_group` *(statik, `aws_launch_template` üzerinden)*, `aws_ecs_service` *(Fargate)*, `aws_eks_cluster` *(senaryo)* |
| **Veritabanı ve Önbellek** | `aws_db_instance` *(MySQL/PostgreSQL/MariaDB)*, `aws_rds_cluster_instance` *(Aurora)*, `aws_dynamodb_table` *(PROVISIONED RCU/WCU)*, `aws_elasticache_replication_group`, `aws_elasticache_cluster`, `aws_redshift_cluster`, `aws_opensearch_domain` |
| **Ağ ve DNS** | `aws_nat_gateway`, `aws_lb` *(ALB/NLB)*, `aws_eip`, `aws_vpc_endpoint` *(Interface/Gateway)*, `aws_vpn_connection`, `aws_ec2_transit_gateway_vpc_attachment`, `aws_route53_zone`, `aws_route53_health_check` *(Calculated/CloudWatch)*, `aws_route53profiles_profile` |
| **Mesajlaşma, Güvenlik ve Gözlemlenebilirlik** | `aws_mq_broker` *(ActiveMQ/RabbitMQ)*, `aws_wafv2_web_acl` *(REGIONAL/CLOUDFRONT)*, `aws_kms_key`, `aws_secretsmanager_secret`, `aws_cloudwatch_metric_alarm`, `aws_cloudwatch_composite_alarm`, `aws_cloudwatch_dashboard` |
| **Depolama** | `aws_ebs_volume` *(gp2/gp3 + provisioned IOPS/throughput)* ve EC2 inline blok diskler |

### 15 kullanıma dayalı model (`--usage-file` / `--usage-profile`)

`aws_s3_bucket`, `aws_lambda_function`, `aws_cloudwatch_log_group`, `aws_flow_log`, `aws_ecr_repository`, `aws_apigatewayv2_api`, `aws_sqs_queue`, `aws_sns_topic`, `aws_dynamodb_table` *(PAY_PER_REQUEST)*, `aws_athena_workgroup`, `aws_kinesis_stream`, `aws_secretsmanager_secret` *(API çağrıları)*, `aws_kms_key` *(istekler)*, `aws_nat_gateway` *(işlenen veri)*, `aws_lb` *(LCU)*.

- **Doğrudan ücreti olmayan kaynaklar:** Belgelenmiş yapılandırma kaynakları (VPC, subnet, security group, route table, IAM rol/politikaları, ECS cluster vb.) AWS SSS bağlantısıyla `no-direct-charge` olarak raporlanır.
- **Dürüst bilinmeyenler:** Modellenmemiş kaynaklar, çözümlenemeyen ifadeler ve fiyatlanmamış kullanım boyutları `unknown` kalır ve `cost_completeness.unknown_breakdown` içinde (`usage_based`, `remote_modules`, `unresolved`, `unsupported`) kırılır. Free Tier ve hesap geneli indirimler sessizce varsayılmaz.

---

## Gizlilik ve güvenlik

- **Salt-okunur ve mutasyonsuz:** Asla `terraform apply`, `destroy` veya state komutu çalıştırmaz.
- **Veri sızıntısı yok:** Kaynak dosyalar ve plan JSON'ları hiçbir yere yüklenmez. Docker imajı non-root (`UID 1001`) olarak `--network none --read-only` ile çalışır.
- **Hassas alan koruması:** `before_sensitive` ve `after_sensitive` plan değerleri tüm terminal, JSON, Markdown, CSV ve SARIF çıktılarından ayıklanır.
- Güvenlik açığı bildirimi için [SECURITY.md](./SECURITY.md) dosyasına bakın.

## Katkıda bulunma ve Lisans

Katkılarınızı bekliyoruz! Geliştirme bağımlılıklarını `uv sync --extra dev --extra catalog-build` ile kurup `uv run pytest` ile testleri çalıştırabilirsiniz. Ayrıntılar için [CONTRIBUTING.md](./CONTRIBUTING.md), [CATALOG_SCHEMA.md](./CATALOG_SCHEMA.md) ve [CHANGELOG.md](./CHANGELOG.md) dosyalarına bakın.

[MIT](./LICENSE) lisansı ile lisanslanmıştır.
