<p align="center">
  <img src="assets/logo.svg" alt="OptimizeMyCosts Logo" width="400">
</p>

<hr>

<p align="center"><a href="./README.md">English</a> · <strong>Türkçe</strong></p>

<p align="center">
  <a href="https://github.com/kaanthealien/optimizemycosts/releases"><img src="https://img.shields.io/github/v/release/kaanthealien/optimizemycosts?logo=github&label=release" alt="Release"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/pkgs/container/optimizemycosts"><img src="https://ghcr-badge.egpl.dev/kaanthealien/optimizemycosts/latest_tag?color=%2344cc11&ignore=latest&label=docker&trim=" alt="Docker"></a>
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
| `aws_elasticache_replication_group` | Redis, Memcached ve Valkey node saatlik ücretleri |
| `aws_ecs_service` | Linux Fargate CPU ve bellek × planlanan istenen görev sayısı |
| `aws_ecs_task_definition` | Doğrudan ücret yok; görev CPU/belleği bağlı servis tahmininde kullanılır |
| `aws_ebs_volume` ve EC2 inline volume’leri | gp2/gp3 depolama |
| `aws_nat_gateway` | Sabit saatlik bileşen; veri işleme ücreti tahmin edilmez |
| `aws_eip` | AWS’e ait public IPv4 saatlik ücreti; BYOIP/özel pool fiyatı varsayılmaz |
| `aws_cloudwatch_log_group` | Kullanıma bağlıdır; log hacmi yoksa bilinmiyor olarak işaretlenir |
| VPC, subnet, route, security group, internet gateway, ECS cluster, IAM ve seçili yardımcı kaynaklar | Kaynağın doğrudan ücreti yoktur; ilişkili servis ve kullanım maliyetleri ayrıdır |

Bu tablo kısmi bir kapsam listesidir; tüm AWS kaynaklarının veya maliyet
bileşenlerinin desteklendiği anlamına gelmez. Desteklenmeyen kaynaklar ayrıca
bildirilir.

## Fiyat kaynakları ve tahmin sınırları

- `--pricing-source public`, paketli kataloğu kullanır; gerektiğinde public
  kataloğu HTTPS üzerinden yeniler ve yerelde 24 saat önbelleğe alır. AWS hesap
  kimlik bilgisi gerekmez.
- `--pricing-source api`, kimlik doğrulamalı AWS Price List API’sini sorgular.
- `--pricing-source none`, fiyat kullanmadan yapısal tarama yapar.

Saatlik yinelenen ücretlerde, uygun olduğu yerde **ayda 730 saat** varsayılır.
Raporlar mevcut fiyat kaynağı bilgilerini (SKU ve katalog tarihi gibi) içerir.
Tahminler gerçek AWS harcaması değildir; indirimler, Savings Plans, Reserved
Instances, vergiler, veri aktarımı, istek hacmi, depolama büyümesi, autoscaling,
backup ve diğer kullanıma bağlı ücretler hariç olabilir. Tahminin olmaması
ücretsiz olduğu anlamına gelmez.

## Gizlilik ve güvenlik

Yerel taramalar kaynak kodunu veya plan JSON’unu OptimizeMyCosts’a yüklemez.
Public fiyat modu AWS’nin public fiyat kataloğunu ister; API modu, ayarlı AWS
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

## Proje durumu

OptimizeMyCosts erken geliştirme aşamasındadır. Bulguları karar desteği olarak
kullanın; altyapıyı değiştirmeden önce varsayımları ve AWS fiyatlarını doğrulayın.
Son değişiklikler için [changelog’a](./CHANGELOG.md) bakın.

## Lisans

[MIT](./LICENSE)
