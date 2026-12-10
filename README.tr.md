<p align="center">
  <img src="https://raw.githubusercontent.com/kaanthealien/optimizemycosts/main/assets/logo.svg" alt="OptimizeMyCosts Logo" width="400">
</p>

<p align="center"><a href="./README.md">English</a> · <strong>Türkçe</strong></p>

<p align="center">
  <a href="https://pypi.org/project/optimizemycosts/"><img src="https://img.shields.io/pypi/v/optimizemycosts?logo=pypi&logoColor=white" alt="PyPI"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/releases"><img src="https://img.shields.io/github/v/release/kaanthealien/optimizemycosts?logo=github&label=release" alt="Release"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/pkgs/container/optimizemycosts"><img src="https://img.shields.io/badge/docker-ghcr.io-2496ED?logo=docker&logoColor=white" alt="Docker"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml"><img src="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white" alt="Python"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="License"></a>
  <a href="./SECURITY.md"><img src="https://img.shields.io/badge/runs-100%25%20offline-blueviolet.svg" alt="Runs offline"></a>
</p>

<h3 align="center">Terraform değişikliğinin AWS maliyetini merge etmeden önce görün — makinenizden çıkmadan.</h3>

<p align="center">
  OptimizeMyCosts, Terraform / Terragrunt kodunu veya plan JSON'unu okur ve AWS kaynaklarını pakete gömülü, kanıtla doğrulanmış bir AWS fiyat kataloğuyla fiyatlar.<br>
  <b>AWS kimlik bilgisi yok. API anahtarı yok. SaaS yok. Ağ bağlantısı gerekmez.</b> Fiyatlayamadığı her şeyi <code>unknown</code> olarak gösterir — asla sahte <code>$0</code> olarak değil.
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/kaanthealien/optimizemycosts/main/assets/demo.gif" alt="OptimizeMyCosts Terminal Demo" width="900">
</p>

---

## 30 saniyede deneyin

Herhangi bir Terraform veya Terragrunt dizininde çalıştırın — **varsayılan olarak sıfır ağ, AWS hesabı gerekmez**:

```bash
# uvx ile anında çalıştırın (kurulumsuz)
uvx optimizemycosts estimate .

# Veya Homebrew ile kurun
brew install kaanthealien/tap/optimizemycosts
optimizemycosts estimate .
```

Tamamen ağsız, salt-okunur konteyner mı tercih edersiniz?

```bash
docker run --rm --network none -v "$PWD:/workspace:ro" \
  ghcr.io/kaanthealien/optimizemycosts:latest estimate /workspace --offline
```

<details>
<summary><b>Örnek çıktı</b> (kısaltılmış, <a href="./examples/demo.tf"><code>examples/demo.tf</code></a> üzerinden)</summary>

```text
 Resource                          USD/month   Status            What it tells you
 aws_instance.web_server              $35.04   partial           t4g.medium (Graviton) would save $7.01/mo
 aws_db_instance.app_database         $61.32   partial           db.t4g.medium would save $7.30/mo
 aws_ebs_volume.data                  $23.80   partial           gp3 instead of gp2 would save $4.76/mo
 aws_nat_gateway.public               $37.96   partial           hourly charge; data processing is usage-based
 aws_elasticache_cluster.sessions     $27.74   partial           2 × cache.t3.micro node-hours
 aws_dynamodb_table.orders             $8.10   partial           provisioned RCU/WCU hours
 aws_cloudwatch_log_group.app    usage-based   usage-based       no retention set → storage grows every month
 aws_iam_role.app_role                 $0.00   no-direct-charge  AWS pricing documentation linked

Known subtotal (modeled components only): $193.96/month · priced 6 · no direct charge 1 · unknown 1 (1 usage-based)
Recommendations: 4 · price-based savings up to $19.07/month · 1 usage-dependent
```

`partial`, yalnızca listelenen bileşenlerin fiyatlandığı anlamına gelir (ör. EC2 işlem ücreti var, veri transferi yok); her satır neyin hariç tutulduğunu açıkça söyler.

</details>

---

## Her pull request'e maliyet farkını ekleyin

Resmi GitHub Action'ı ekleyerek her push'ta güncellenen **tek bir sticky PR yorumu** ve isteğe bağlı maliyet kapısı açın — varsayılan olarak salt-okunur, ağsız konteynerde çalışır. [`examples/github-actions-usage.yml`](./examples/github-actions-usage.yml) dosyasını kopyalayın veya `terraform show -json tfplan > plan.json` adımından sonra şunu ekleyin:

```yaml
- name: Cost impact
  uses: kaanthealien/optimizemycosts@v1
  with:
    plan: plan.json            # veya plan olmadan statik HCL için `path: ./terraform`
    fail-on-cost-increase: 100 # isteğe bağlı CI kapısı (USD/ay)
```

*(Sticky PR yorumu için job'a `pull-requests: write` izni verin. Monorepo/matrix kullanıyorsanız her klasör için ayrı `comment-tag` verebilirsiniz.)*

Ortaya çıkan PR yorumu şöyle görünür (kısaltılmış, [`examples/terraform-plan.json`](./examples/terraform-plan.json) üzerinden):

> | Resource | Current USD/mo | Proposed USD/mo | Change USD/mo |
> |---|---:|---:|---:|
> | aws_instance.vpn | $7.88 | $15.77 | $+7.89 |
> | aws_nat_gateway.public | $0.00 | $37.96 | $+37.96 |
> | aws_elasticache_replication_group.app | $27.74 | $55.48 | $+27.74 |
> | aws_wafv2_web_acl.example | $0.00 | — | — |
> | *… (tam raporda +4 kaynak daha)* | | | |
>
> **Known monthly change (modeled components only): $+74.78** · priced 4, no direct charge 2, unknown **2** · complete: **no**

`--fail-on-cost-increase`, **bilinen** aylık artış eşiği aşınca işi başarısız kılar. Bilinmeyen kaynaklar listelenir ama toplama katılmaz; yani geçen bir kapı harcama garantisi değildir.

---

## Neden OptimizeMyCosts?

| | |
|---|---|
| 🔒 **Tamamen yerel** | AWS fiyat kataloğu paketin içinde gelir. HCL, plan JSON ve kaynak öznitelikleriniz makineden çıkmaz; hesap, API anahtarı veya fiyat sunucusu gerekmez. |
| 🧾 **Dürüst toplamlar** | Her kaynağın bir durumu vardır: fiyatlı, `partial`, `usage-based`, `no-direct-charge` veya nedeniyle birlikte `unknown`. Bilinmeyen maliyet asla `$0` olarak toplanmaz; her rapor toplamın neyi *içermediğini* gösterir. |
| ✅ **Bağımsız doğrulanan fiyatlar** | Model fiyatları, tahmin motoruyla hiç kod paylaşmayan ayrı bir betik tarafından ham AWS Price List offer dosyalarıyla karşılaştırılır. Bu kontrol geçmeden hiçbir model `verified` sayılmaz. |
| 🌲 **Terragrunt-yerli, Terraform çalıştırmadan** | `estimate`; modülleri, `count` / `for_each`, `locals`, `.tfvars`, Terragrunt `include` / `inputs` / `generate` ve iç içe birim ağaçlarını statik olarak çözer (100 birim ~0,23 sn). HCL ayrıştırılır, asla çalıştırılmaz. |
| 💡 **Uygulanabilir tasarruflar** | Somut alternatifler (Graviton, güncel nesil EC2, `gp2 → gp3`, Fargate ARM64, non-prod için Single-AZ / tek NAT) aynı katalogla yeniden fiyatlanır ve yalnızca gerçekten daha ucuzsa gösterilir. |
| ⚙️ **CI için tasarlandı** | Terminal, JSON, Markdown, CSV ve SARIF çıktısı; maliyet kapısı; root olmayan, salt-okunur, ağsız Docker imajı. Hassas plan değerleri asla yazdırılmaz. |

---

## Neleri kapsıyor?

Kodunuzdaki veya planınızdaki her AWS kaynağı tam olarak bir gruba düşer:

| Grup | Sayı | Ne elde edersiniz |
|---|---:|---|
| **Doğrulanmış sabit / provisioned modeller** | 26 | Listelenen bileşenler için aylık fiyat (instance saati, depolama GB, node saati…) |
| **Kullanım bazlı modeller** | 15 | Miktarları verdiğinizde (`--usage-file`) veya örnek bir `--usage-profile` seçtiğinizde fiyatlanır; ayrı gösterilir, sabit ara toplama asla eklenmez |
| **Doğrudan ücreti olmayan** | 223 | Yalnızca yapılandırma türleri (VPC, subnet, security group, IAM rolleri, …) bunu belirten AWS sayfasının bağlantısıyla `$0` raporlanır |
| **Diğer her şey** | — | Kaynak adresi ve nedeniyle `unknown`; `cost_completeness` altında kırılımıyla gösterilir |

> [!NOTE]
> **"Doğrulanmış" ne demek:** modelin listelenen fiyat bileşenleri (ör. EC2 On-Demand Linux işlem saati) AWS'nin kendi Price List verisiyle eşleşir ve provider şemasındaki her öznitelik incelenmiştir. Bu, sayının o kaynağın **tam AWS faturasına eşit olduğu anlamına gelmez** — veri transferi, snapshot, lisans gibi hariç tutulan bileşenler her raporda adıyla belirtilir.

<details>
<summary><b>26 doğrulanmış sabit ve provisioned model (+ 2 plan/senaryo)</b></summary>

26 doğrulanmış modelin her biri dört otomatik kapıdan geçer (`catalog resource-coverage`): kaynak gösterilmiş AWS belgesi, `hashicorp/aws v6.74.0` şemasındaki tüm özniteliklerin incelenmesi, ham offer dosyalarından bağımsız fiyat/SKU doğrulaması ve hariç bileşenlerin açık raporlanması.

| Aile | Terraform kaynakları |
|---|---|
| **İşlem ve konteyner** | `aws_instance`, `aws_autoscaling_group` *(`aws_launch_template` üzerinden)*, `aws_ecs_service` *(Fargate, yalnızca plan)*, `aws_eks_cluster` *(statik senaryo)* |
| **Veritabanı ve önbellek** | `aws_db_instance` *(MySQL/PostgreSQL/MariaDB)*, `aws_rds_cluster_instance` *(Aurora)*, `aws_dynamodb_table` *(PROVISIONED)*, `aws_elasticache_replication_group`, `aws_elasticache_cluster`, `aws_redshift_cluster`, `aws_opensearch_domain` |
| **Ağ ve DNS** | `aws_nat_gateway`, `aws_lb` *(ALB/NLB)*, `aws_eip`, `aws_vpc_endpoint` *(Interface/Gateway)*, `aws_vpn_connection`, `aws_ec2_transit_gateway_vpc_attachment`, `aws_route53_zone`, `aws_route53_health_check`, `aws_route53profiles_profile` |
| **Mesajlaşma, güvenlik ve gözlemlenebilirlik** | `aws_mq_broker`, `aws_wafv2_web_acl`, `aws_kms_key`, `aws_secretsmanager_secret`, `aws_cloudwatch_metric_alarm`, `aws_cloudwatch_composite_alarm`, `aws_cloudwatch_dashboard` |
| **Depolama** | `aws_ebs_volume` *(gp2/gp3 + provisioned IOPS/throughput)* ve EC2 içi blok cihazları |

*(`model_validation.MODELS` içinde 26 doğrulanmış model; buna ek olarak Fargate planları için `aws_ecs_service` ve statik senaryo olarak `aws_eks_cluster`.)*

</details>

<details>
<summary><b>15 kullanım bazlı model</b></summary>

`aws_s3_bucket`, `aws_lambda_function`, `aws_cloudwatch_log_group`, `aws_flow_log`, `aws_ecr_repository`, `aws_apigatewayv2_api`, `aws_sqs_queue`, `aws_sns_topic`, `aws_dynamodb_table` *(PAY_PER_REQUEST)*, `aws_athena_workgroup`, `aws_kinesis_stream`, `aws_secretsmanager_secret` *(API çağrıları)*, `aws_kms_key` *(istekler)*, `aws_nat_gateway` *(işlenen veri)*, `aws_lb` *(LCU)*.

Bazı kaynaklar iki listede de yer alır: sabit kısım (ör. NAT Gateway saati) doğrulanmıştır; kullanım kısmı (işlenen GB) miktar ister.

</details>

Free Tier, Savings Plans, Reserved Instance ve hesap geneli indirimler asla varsayılmaz. Paketli katalog `us-east-1`, `us-west-2`, `eu-west-1`, `eu-central-1`, `ap-southeast-1` ve `ap-northeast-1` bölgelerini kapsar; [diğer bölgeler](#fiyat-kaynakları) `--fetch` ile isteğe bağlı indirilir (ilk indirmeden sonra yerel önbellekte kalır).

---

## Kurulum

| Yöntem | Komut |
|---|---|
| Homebrew | `brew install kaanthealien/tap/optimizemycosts` |
| uvx (kurulumsuz) | `uvx optimizemycosts estimate . --offline` |
| pipx | `pipx install optimizemycosts` |
| pip | `pip install optimizemycosts` |
| Docker | `docker pull ghcr.io/kaanthealien/optimizemycosts:latest` |
| Kaynaktan | `git clone https://github.com/kaanthealien/optimizemycosts.git && cd optimizemycosts && uv sync && uv run optimizemycosts --help` |

Docker dışı kurulumlar Python 3.11+ gerektirir.

---

## Kullanım

Tüm komutlar **varsayılan olarak sıfır ağla** çalışır (paket içi 6 bölgeli katalog ve yerel önbellek). Eksik bölge/servisleri herkese açık OCI kataloğundan indirmek için `--fetch`, CI'da kesinlikle soru sormayan tam kapalı mod için `--offline` ekleyin.

### Statik tahmin — plan yok, Terraform yok (`estimate`)

```bash
# Varsayılan (sıfır ağ, paket içi katalog + yerel önbellek)
optimizemycosts estimate ./live

# Yedek bölge verin veya paket dışı bir bölgeyi --fetch ile indirin
optimizemycosts estimate ./live --region eu-north-1 --fetch

# Aynı kaynakları bölgeler arasında karşılaştırın
optimizemycosts estimate ./terraform --compare-region us-east-1 --compare-region us-west-2

# Kullanım bazlı servisleri (S3, Lambda, CloudWatch Logs…) kendi miktarlarınızla fiyatlayın
optimizemycosts estimate ./terraform --usage-file usage.json --fetch
```

<details>
<summary>Örnek <code>usage.json</code></summary>

```json
{
  "aws_s3_bucket.data": {"standard_storage_gb_month": 60000},
  "aws_lambda_function.worker": {"monthly_requests": 1000000, "monthly_duration_gb_seconds": 400000},
  "aws_cloudwatch_log_group.logs": {"standard_custom_ingested_gb": 100, "stored_gb_month": 200},
  "aws_dynamodb_table.data": {"monthly_read_request_units": 1000000, "monthly_write_request_units": 500000, "stored_gb_month": 50},
  "aws_sqs_queue.jobs": {"monthly_standard_request_units": 1000000}
}
```

Kaba rakamlar yeterli mi? `--usage-profile small|medium|large` örnek senaryolar ekler; bunlar bilinen ara toplamdan ayrı gösterilir.

</details>

Uzak modüller: önce `terraform init` / `terragrunt init` çalıştırın veya `--module-source-map map.json` verin.

### Plan incelemesi (`scan-plan`)

```bash
terraform plan -out=tfplan && terraform show -json tfplan > plan.json
optimizemycosts scan-plan plan.json

# Terragrunt plan dizini, Markdown çıktı, katı offline CI kapısı
optimizemycosts scan-plan ./plans/ --offline --format markdown --fail-on-cost-increase 100
```

Formatlar: terminal (varsayılan), `--json`, `--format markdown | csv | sarif`.

### Öneriler

| Tür | Davranış | Örnekler |
|---|---|---|
| `price` | Aynı model ve katalogla yeniden fiyatlanır; yalnızca daha ucuzsa gösterilir | EC2/RDS/ElastiCache/OpenSearch için Graviton; `t2/m4/c4/r4` → güncel nesil; `gp2 → gp3`; Fargate ARM64 |
| `conditional` | Fiyatlanır ama yalnızca belirtilen koşulda geçerlidir | `dev`/`staging`/`qa` için Single-AZ RDS ve tek NAT; Gateway ve Interface VPC endpoint karşılaştırması |
| `configuration` | Dolar uydurmadan maliyet örüntüsünü işaretler | Retention'sız log grupları; `x86_64` Lambda; `io1` diskler |

---

## Fiyat kaynakları

Varsayılan, paketli katalogla `--offline` çalışmaktır ve çoğu kullanım için yeterlidir. İki isteğe bağlı kaynak **yalnızca herkese açık fiyat verisini** indirir — kodunuz hiçbir yere gönderilmez:

| `--pricing-source` | Nasıl çalışır | Ne zaman |
|---|---|---|
| `public` *(varsayılan)* | Varsayılan olarak sıfır ağ — paket içi 6 bölgeli kataloğu ve yerel OCI önbelleğini kullanır. Eksik bir bölge veya servis varsa interaktif terminalde onay ister (`[y/N/a]`) veya `--fetch` verildiğinde otomatik çeker | Varsayılan yerel ve CI çalıştırmaları |
| `distributed` | Yalnızca gereken SHA-256 doğrulamalı SQLite parçalarını varsayılan GHCR OCI kataloğundan veya kendi iç HTTP(S)/OCI sunucunuzdan çeker (`--catalog-url`) | Ekip / CI ortak katalogları, kullanım bazlı modeller |
| `aws-regional` | Yalnızca gereken herkese açık AWS Price List dosyalarını doğrudan AWS'den servis/bölge bazında yerel önbelleğe akıtır | OCI registry olmadan doğrudan AWS'den çekim |

**Fiyat güncelliği:** Tüm AWS bölgelerinin fiyat verileri resmi AWS Price List API'lerinden **haftalık** olarak otomatik yenilenir ve ham AWS teklif dosyalarıyla doğrulanır. Paketle birlikte gelen katalog her sürümle güncellenir; `--fetch` ve `--pricing-source distributed` en güncel haftalık yayından çeker (24 saatlik yerel manifest önbelleğiyle), `--pricing-source aws-regional` ise doğrudan AWS'den alır. Her rapor fiyatların kontrol tarihini içerir.

<details>
<summary><b>Arka planda: katalog ve kanıt hattı</b></summary>

- **İçerik adresli SQLite parçaları:** `catalog preload`, ham AWS offer'larını servis/bölge bazlı SQLite veritabanlarına indeksler. `catalog export` ve `catalog prepare-oci` bunları HTTP(S) veya OCI düzenleri olarak paketler (servis başına bir artifact, bölge başına bir blob).
- **Seçici, doğrulanabilir çekim:** İstemciler kök manifesti 24 saat önbellekler, yalnızca taramanın ihtiyaç duyduğu parçaları çeker, digest ve metadata'yı doğrular ve önbellekten sonra `--offline` çalışır. Eksik veya bozuk parça `unknown` kalır — sessiz geri dönüş yoktur.
- **Bağımsız kanıt:** `scripts/verify_price_evidence.py`, ham AWS offer dosyalarını kendi seçim koduyla okuyup `price-evidence.json` üretir; kayıtlı herhangi bir model bununla uyuşmazsa test paketi başarısız olur.

```bash
optimizemycosts catalog preload --service AmazonEC2 --service AmazonS3 --region eu-central-1
optimizemycosts catalog prepare-oci "$HOME/omc-catalog-oci" --service AmazonEC2 --region eu-central-1
optimizemycosts scan-plan plan.json --pricing-source distributed --catalog-url oci+https://ghcr.io/<owner>/<catalog>:latest

# Provider şemanızdaki her kaynak türünü sınıflandırın
optimizemycosts catalog resource-coverage schema.json --provider-version 6.74.0
```

Format için [CATALOG_SCHEMA.md](./CATALOG_SCHEMA.md) dosyasına bakın.

</details>

---

## CLI referansı

| Komut | Amaç |
|---|---|
| `estimate PATH` | Terraform/Terragrunt HCL'den statik maliyet ve öneriler |
| `scan-plan PATH` | `terraform show -json` planlarının maliyet farkı; maliyet kapısı ve JSON/Markdown/CSV/SARIF |
| `scan PATH` | Statik Terraform ve Docker maliyet/risk bulguları |
| `catalog …` | AWS fiyat kataloglarını inceleme (`services`, `regions`, `prices`, `estimate`, `batch-estimate`), denetleme (`resource-coverage`, `schema-candidates`, `inventory`, `audit-models`, `compare-model-audits`) ve dağıtma (`preload`, `export`, `export-oci`, `prepare-oci`) |

### Sık kullanılan flag'ler

| Flag | Ne yapar |
|---|---|
| `--region <aws-bölgesi>` | Terraform provider/kaynakta bölge yoksa kullanılacak yedek AWS bölgesi |
| `--fetch` | Eksik `(servis, bölge)` fiyat parçalarını herkese açık GHCR OCI kataloğundan otomatik indirip önbelleğe alır |
| `--offline` | Katı air-gapped mod — soru sormaz ve ağa hiç çıkmaz |
| `--compare-region <bölge>` | Aynı Terraform dizinini bölgeler arasında karşılaştırır (tekrarlanabilir) |
| `--usage-file <dosya.json>` | Kullanım bazlı servisler (S3, Lambda, SQS…) için aylık miktar verir |
| `--usage-profile small\|medium\|large` | Örnek kullanım senaryoları ekler (bilinen ara toplamdan ayrı gösterilir) |
| `--json` / `--format markdown\|csv\|sarif` | Betikler, PR yorumları, tablolar veya güvenlik araçları için çıktı formatı |
| `--fail-on-cost-increase <usd>` | Bilinen aylık artış `<usd>` eşiğini aşarsa CI'da hata koduyla çıkar (`scan-plan`) |
| `--assume-os linux\|none` | İşletim sistemi belirsiz EC2'ların Linux sayılması (`linux`) veya `unknown` kalması (`none`) |

Tüm seçenekler için `optimizemycosts <komut> --help` çalıştırın.

## Gizlilik ve güvenlik

- **Salt-okunur:** Asla `terraform apply`, `destroy` veya state komutları çalıştırmaz; HCL ayrıştırılır, değerlendirilmez.
- **Zero-trust tasarım — varsayılan olarak sıfır ağ, kodunuz makinenizden asla çıkmaz:** Terraform HCL, plan JSON, değişkenler, kaynak sayıları ve AWS kimlik bilgileri hiçbir yere gönderilmez.
  - **Varsayılan mod (local-first):** `--offline` verilmese bile **hiç ağ isteği atmaz**; yalnızca paket içi 6 bölgeli kataloğu ve önceden yerel önbelleğe alınmış parçaları kullanır. Eksik bir bölge veya servis denk gelirse interaktif terminalde açık onay ister (`[y/N/a]`) ve yalnızca onayladığınız herkese açık, SHA-256 doğrulamalı `(servis, bölge)` fiyat parçasını GHCR’den çeker (yalnızca istenen servis/bölge adı HTTP metadata’sı olarak görülür, kodunuz asla paylaşılmaz). CI / non-TTY ortamlarda soru sormaz; indirme için `--fetch` gerekir.
  - **Tam kapalı / air-gapped (`--offline` veya `docker --network none`):** Ne soru sorar ne ağa çıkar — sıfır ağ, sıfır metadata.
  - **Kendi mirror'ınız (`--catalog-url`):** Katı dış ağ politikası olan ekipler kendi iç HTTP(S) veya OCI katalog mirror'ını kullanıp GHCR'ye veya AWS'ye hiç çıkmadan çalışabilir.
- **Sıkılaştırılmış konteyner:** Root olmayan kullanıcıyla (UID 1001) çalışır ve `--network none --read-only` ile uyumludur.
- **Hassas değerler gizli kalır:** `before_sensitive` / `after_sensitive` plan değerleri tüm çıktı formatlarından çıkarılır.
- Güvenlik açıklarını [SECURITY.md](./SECURITY.md) üzerinden bildirin.

## Katkı

En hızlı katkı yolu yeni bir kaynak modeli veya kullanım boyutu eklemektir — [good first issue](https://github.com/kaanthealien/optimizemycosts/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) listesine, [ROADMAP](./ROADMAP.md) dosyasına ve modellerin nasıl doğrulandığını anlatan [CONTRIBUTING.md](./CONTRIBUTING.md) dosyasına bakın.

```bash
uv sync --extra dev --extra catalog-build
uv run pytest
```

OptimizeMyCosts sizi AWS faturasında bir sürprizden kurtardıysa, bir ⭐ başkalarının da bulmasına yardım eder.

[MIT](./LICENSE) lisanslıdır · [CHANGELOG](./CHANGELOG.md)
