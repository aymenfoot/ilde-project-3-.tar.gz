# ILDE — Independent Lead Discovery Engine

محرك اكتشاف مستقل لأصول النشر على الإنترنت. يكتشف المواقع والمنتديات والمتاجر
والخلاصات ونقاط الالتقاط، يتعرّف على بنيتها وتقنياتها، يجمع المحتوى الجديد
بصورة متكيفة، ثم يؤهّل الفرص من الويب المفتوح على أساس الأدلة فقط.

> **المبدأ:** نكتشف أصل النشر أولاً ← نتعرف على بنيته ← نحدد أفضل وسيلة للوصول
> إلى محتواه ومراقبته. لا Scraper ثابت لقائمة مواقع، ولا حصر في منصة واحدة.

## 1) الهرمية والحلقات

```
Origin ← Instance ← Branch ← Endpoint
```

- **Origin:** نطاق نشر مسجّل (مثل `cafe-x.us`).
- **Instance:** موقع/مجتمع فوق الأصل (ووردبريس، Discourse، Flarum، Shopify…).
- **Branch:** فرع داخلي (خلاصة RSS، `/wp-json/...`، `/latest.json`، sitemap…).
- **Endpoint:** نقطة التقاط بموصل ومؤشر استئناف وجدول زيارة متكيف.

الحلقات الثلاث:
1. **توسيع الاكتشاف:** SearXNG + Common Crawl + CDX + الروابط والإحالات من الصفحات الملتقطة.
2. **التقاط متكيف:** إعادة زيارة أسرع للفروع النشطة، أبطأ للخاملة، وتراجع أُسّي عند الفشل، مع حفظ المؤشرات.
3. **العائد التجاري:** أولوية المصدر ترتفع بعدد الإشارات والفرص الفريدة والمؤهلة ووسائل التواصل الصالحة، لا بعدد الصفحات.

## 2) السياسات (ملفات قابلة للتعديل بدون لمس النواة)

| الملف | المحتوى |
|---|---|
| `policies/services.yaml` | الخدمات الثلاث فقط (مع كلمات مفتاحية متعددة اللغات) |
| `policies/targeting.yaml` | الأسواق (US/CA/أوروبا كلياً) والمستبعدة (السوق العربي)، اللغات، الفئة المستهدفة، الحداثة، المصادر المستبعدة |
| `policies/qualification.yaml` | أنماط النية، النفي، الاستبعادات الصارمة، شروط الأدلة، وسائل التواصل، الأوزان والحدود، إعدادات الذكاء الاصطناعي المتدرج |
| `policies/discovery.yaml` | استعلامات البحث لكل لغة، القطاعات، Common Crawl، CDX، التوسيع، جدولة الزحف والتقييم |

**الخدمات الثلاث المثبتة:**
`ai_agents` (AI Agents & Intelligent Assistants)، `business_automation`
(Business Automation Systems)، `web_ecommerce` (Website & E-commerce Development).
أي خدمة رابعة تُرفض عند تحميل السياسات وفي محرك التأهيل.

القواعد الصارمة المدمجة:
- استبعاد تام: Upwork، Fiverr، Freelancer، Toptal وكل منصات العمل الحر، ولوحات الوظائف، والمناقصات.
- استبعاد: الوظائف والتوظيف والتدريب، المناقصات والمشتريات الحكومية، المؤسسات العملاقة وأقسام المشتريات، التمويل والاستثمار، الخدمات القانونية والصحية، الدعم الفني البسيط، الوسطاء والوكلاء، الأفكار المجردة والنقاشات غير المرتبطة بنشاط حقيقي.
- استبعاد السوق العربي واللغة العربية بالكامل.
- لا تُقبل فرصة بدون: هوية صاحب نشاط + دليل علاقة + احتياج فعلي حديث + اقتباس موجود حرفياً في المصدر + رابط المصدر.
- وسائل التواصل تُستخرج فقط مما نشره صاحب النشاط (mailto، هاتف، صفحة تواصل، نموذج، حسابات عامة)، مع `source_url` وعلامة `verified`، ولا يُختلق أي بريد.
- الذكاء الاصطناعي لا يتجاوز أي استبعاد حتمي، وأي اقتباس غير موجود في النص الأصلي يُرفض.


## 3) التشغيل المحلي (بدون Docker — SQLite + ذاكرة)

```bash
cd ilde
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ilde selfcheck
.venv/bin/ilde init-db
.venv/bin/ilde run-once --no-search      # دورة كاملة محلياً
.venv/bin/pytest                         # الاختبارات
```

الأوامر المتاحة: `init-db`, `discover`, `inspect`, `capture`, `crawl`, `run-once`,
`run-loop`, `report`, `telegram-test`, `serve`, `connectors`, `policies`, `selfcheck`.

`run-once` يشغّل الدورة كاملة: الاكتشاف ← الفحص ← التقاط الموصلات ← **دورة الزحف**
(سحب الروابط من الطابور/URLFrontier، جلب الصفحات، ثم الأنبوب نفسه).

## 4) التشغيل على الخادم (Docker Compose)

```bash
cp .env.example .env
# عدّل كلمات المرور والمفاتيح في .env
docker compose up -d --build
./scripts/smoke_server.sh http://localhost:8080
```

الخدمات الأساسية:

| الخدمة | الصورة/البناء | المنفذ الداخلي | الصحة |
|---|---|---|---|
| `postgres` | `postgres:16.16-alpine` | 5432 | `pg_isready` |
| `nats` | `nats:2.15.4-alpine` (JetStream) | 4222، 8222 | `/healthz` |
| `opensearch` | `opensearchproject/opensearch:2.19.9` | 9200 | `_cluster/health` |
| `searxng` | `searxng/searxng:2026.12.12-24d2ed53d` (JSON مفعّل) | 8080 | `/healthz` |
| `urlfrontier` | `crawlercommons/url-frontier:2.6` (RocksDB على قرص) | 7071 | TCP |
| `tika` | `apache/tika:4.3.0` | 9998 | TCP |
| `rsshub` | `diygod/rsshub:2026-12-16` | 1200 | فحص Node |
| `ilde-api` | بناء `Dockerfile` | 8080 → `ILDE_API_PORT_PUBLISH` | `/healthz` |
| `ilde-worker` | نفس الصورة، `ilde run-loop` | — | يعتمد على الصحة |

ملفات حالة دائمة: `pgdata`, `natsdata`, `opensearch-data`, `frontier-data`.
إعادة التشغيل: `restart: unless-stopped` لكل الخدمات، و`ilde-worker` يستأنف من
المؤشرات المحفوظة في PostgreSQL.

**ملفات تعريف اختيارية:**
- `docker compose --profile crawler up -d --build` يبني ويشغّل
  **Apache StormCrawler 4.0.0** فوق Storm 3.2.0 + Java 25، مع URLFrontier
  (`urlfrontier.crawlid: "ilde"` كي يقرأ نفس طوابير ILDE) و`stormcrawler-opensearch`
  (فهرس `ilde_crawl`). يحتاج بناءً أول مرة إلى شبكة Maven. ملف الإعداد:
  `deploy/stormcrawler/crawler-conf.yaml`. الحاوية تعمل بوضع `storm local` مع
  `--local-ttl 86400` ثم يعيد Docker تشغيلها.
- `docker compose --profile ai up -d` يشغّل **Qwen3-Reranker-8B** (منفذ 8001)
  و**Qwen4-35B-A3B** (منفذ 8000) عبر `vllm/vllm-openai` مع GPU. بدونهما يعمل
  النظام كاملاً وتصل الإشارات إلى `needs_review` مع تسجيل `tier_trace` بما توفّر.
- `Dockerfile` يثبّت `.[ai,extract]` أي FastEmbed وScrapling معاً. إن غاب
  FastEmbed (أو فشل تنزيل النموذج) يعمل النظام بـ NullEmbedder دون توقف، ويُخزَّن
  نموذج `bge-small-en-v1.5` في volume باسم `modelcache`.

واجهات API: `/healthz`, `/readyz`, `/api/stats`, `/api/opportunities`,
`/api/opportunities/{id}`, `/api/sources`, `/api/instances`, `/api/branches`,
`/api/endpoints`, `/api/search?q=...` (بحث هجين نصي/دلالي عبر OpenSearch)،
`/api/connectors`, `/api/policies`, `/api/runs`، واستقبال WebSub على
`GET/POST /hooks/websub` (يتحقق من التوقيع `X-Hub-Signature[-256]` ثم يحلل التغذية ويشغل الأنبوب).

### لوحة الطلبات المؤهلة بدون أي توكن (تعمل 24/7)

الطريقة الأسهل ولا تحتاج أي رمز أو حساب:

- **صفحة API الحية:** `http://localhost:8080/` — لوحة عربية خفيفة تعرض **الطلبات المؤهلة فقط**
  (تُستبعد `needs_review` تلقائياً)، وتحدّث نفسها كل 30 ثانية، مع بحث وتصفية بالخدمة،
  وإحصاءات (فرص مؤهلة، قيد المراجعة، مصادر مكتشفة، محتوى مفهرس).
- **ملف محلي:** بعد كل فرصة جديدة يُحدَّث تلقائياً **`data/opportunities.html`** بنفس اللوحة
  (يفتح بأي متصفح مباشرة، ويحدّث نفسه كل 30 ثانية).
- **البيانات الخام:** `/api/opportunities?status=qualified`.
- **يدوياً:** `.venv/bin/ilde report` (يعرض المؤهلة فقط افتراضياً؛ `--status needs_review` أو
  `--status all` لعرض غيرها؛ وخيارات `--output`, `--limit`).

كل بطاقة تعرض: صاحب المشروع، النشاط ونوعه، الدولة واللغة، وصف الحاجة، الخدمة،
الدليل الحرفي من المصدر، رابط المصدر، تاريخ النشر وتاريخ الاكتشاف، دليل العلاقة،
وسائل التواصل المنشورة مع مصدر كل وسيلة، الجودة والثقة، وأسباب التأهيل والنواقص.

### إشعارات تلجرام (اختياري)

عند وجود فرصة جديدة بحالة `qualified` يرسل ILDE رسالة قصيرة إلى تلجرام (الخدمة، الجهة،
الدولة، الاحتياج، الدليل، وسيلة التواصل مع مصدرها، رابط المصدر، الدرجات).

1. أنشئ بوتاً عبر `@BotFather` وخذ التوكن.
2. افتح محادثة مع البوت وأرسل `/start`.
3. الأسهل: افتح الملف الظاهر **`env.txt`** داخل مجلد `ilde` وضع الرمز في السطر `ILDE_TELEGRAM_BOT_TOKEN=` ثم احفظ (لا تحتاج chat_id؛ يُكتشف تلقائيًا بعد إرسال `/start` للبوت). أو ضع في `.env` (أو Secrets):
   `ILDE_TELEGRAM_BOT_TOKEN=...` و`ILDE_TELEGRAM_CHAT_ID=...`
   (اختياري: `ILDE_TELEGRAM_NOTIFY_STATUSES=qualified,needs_review`).
4. أو بأمر واحد: `./scripts/setup_telegram.sh <BOT_TOKEN>` (يكتب `.env`، يجلب `chat_id` تلقائياً، ويرسل رسالة تجريبية).
   وللتحقق يدوياً: `.venv/bin/ilde telegram-test` (يطبع `chat_id` المتاح من `getUpdates` ويرسل رسالة تجريبية).

إن غاب التوكن أو `chat_id` يعمل النظام عادياً دون إرسال. لا تُرسل التوكن في المحادثة ولا تضعه في Git.

## 4.1) كيف تعمل حلقة الاكتشاف والزحف عملياً

- **SearXNG:** يستعلم باللغة المطلوبة من `language_queries` + قوالب `sectors × services`
  المحلية من `policies/discovery.yaml` (مع استبعاد العربية).
- **Common Crawl وCDX:** عناوين URL المكتشفة (المسارات لا النطاقات فقط) تُسجَّل أصولاً
  جديدة عند الحاجة وتُدفع إلى طابور الزحف الدائم (`crawl_queue`) وإلى URLFrontier.
- **الفحص:** يجلب صفحات الموقع، ثم يجلب صفحات `contact`/`about` المرتبطة به
  لاستخراج وسائل التواصل العامة بمصدرها، ويقرأ `sitemap` (بما فيه sitemap index)
  ليضيف فروع `web_page` ويعبّئ الطابور.
- **دورة الزحف (`crawl/worker.py`):** تسحب روابط مع leases من URLFrontier أو الطابور
  المحلي، تحترم `robots.txt`، تجلب الصفحات، ثم تمرّرها على Extraction ← Intelligence ←
  Qualification، وتعيد المحاولة بتراجع أُسّي عند الفشل. الطابور الدائم يضمن الاستئناف
  بعد إعادة التشغيل.

## 5) الموصلات وإضافة موصل جديد

الموصلات المدمجة: `rss_atom`, `rest_json`, `bsky_jetstream`, `websub`, `rsshub`.
كلها تُنتج `CaptureEvent` موحّداً مع `idempotency_key` ومؤشر استئناف.

إضافة عائلة جديدة لا تحتاج تعديل النواة:

```python
from ilde.connectors import register_connector
from ilde.connectors.base import Connector, FetchedItem, FetchResult

@register_connector("my_family")
class MyConnector(Connector):
    display_name = "My source family"

    async def fetch(self, endpoint, cursor=None):
        cursor = cursor or {}
        items = [FetchedItem(external_id="x1", url="https://shop.de/news/1",
                             text="Wir brauchen eine neue Webseite.",
                             published_at="2026-12-16T10:00:00Z")]
        return FetchResult(items=items, next_cursor={"last": "x1"})
```

ثم أنشئ `Endpoint` بقيمة `connector="my_family"` (عبر `AssetRegistry` أو API/قاعدة
البيانات) وسيلتقطه المحرك مباشرة.

## 6) الاختبارات والتحقق

- `tests/` يغطي: سياسات الأسواق والاستبعاد، الهرمية والتخزين والاستئناف،
  الاكتشاف (SearXNG/Common Crawl/CDX/الإحالات)، الفحص (WordPress/Discourse/Shopify/
  جهات الاتصال)، الاستخراج (Trafilatura/extruct/Tika/البدائل)، الموصلات الخمسة
  مع تسجيل موصل جديد، طبقات الذكاء والتأهيل ورفض الاقتباسات المختلقة،
  تدفقاً كاملاً حتى الفرصة مع منع التكرار والاستئناف بعد إعادة التشغيل،
  gRPC الخاص بـ URLFrontier مقابل خادم داخل العملية، ودورة الزحف وrobots.txt
  واكتشاف sitemap وإثراء جهات الاتصال، وفرض الخدمات الثلاث ورفض الرابعة، ولوحة المؤهلة فقط،
  وواجهة API بما فيها `/api/search` و`/api/branches`.
- النتيجة محلياً: **65 اختباراً ناجحاً** (SQLite + ناقل ذاكرة + فهرس ذاكرة).
- **التحقق من التكامل على الخادم:** `./scripts/verify_stack.sh` يتحقق من `docker compose ps`,
  ثم `/readyz` (PostgreSQL + NATS + OpenSearch)، ثم `scripts/smoke_server.sh`، ثم
  `scripts/stack_verify.py` داخل الحاوية: كتابة/قراءة PostgreSQL، دورة نشر/استلام
  حقيقية على NATS JetStream، وفهرسة/بحث حقيقي في OpenSearch. (أمر `make verify`).
- **ما لم يُشغَّل في بيئة البناء هذه:** Docker daemon وJava/Maven وGPU غير
  متوفرة، لذا لم تُشغَّل حاويات PostgreSQL/NATS/OpenSearch/SearXNG/URLFrontier/
  Tika/RSSHub/StormCrawler ولا خادما Qwen. طبقة Python مُختبرة، واتصال URLFrontier
  gRPC مُختبر بخادم gRPC داخل الاختبار. شغّل `docker compose up -d --build`
  ثم `scripts/smoke_server.sh` للتحقق النهائي على خادمك.

## 7) هيكل المشروع

```
ilde/
├── policies/               سياسات YAML قابلة للتعديل
├── proto/urlfrontier.proto بروتوكول URLFrontier 2.6 الرسمي
├── src/ilde/
│   ├── discovery/          SearXNG، CDX، Common Crawl، التوسيع
│   ├── inspection/         الفحص، كشف المنصات والفروع، جهات الاتصال
│   ├── crawl/              URLFrontier gRPC + الجدولة المتكيفة + PageCrawler + stubs مولّدة
│   ├── connectors/         RSS/Atom، REST/JSON، Bluesky Jetstream، WebSub، RSSHub
│   ├── extraction/         Trafilatura → extruct → Scrapling → Tika → builtin
│   ├── messaging/          NATS JetStream + ناقل ذاكرة
│   ├── storage/            PostgreSQL/SQLite + OpenSearch + ترحيل SQL
│   ├── intelligence/       Lingua، FlashText، FastEmbed، Reranker، LLM، التأهيل
│   ├── orchestrator.py     خط الأنابيب الكامل والحلقات
│   ├── feedback.py         حلقات العائد الثلاث
│   ├── api.py / cli.py / config.py / models.py / scope.py / report.py / notify.py
├── deploy/                 إعداد SearXNG وStormCrawler
├── docs/                   ARCHITECTURE.md وCOMPONENTS.md
├── tests/                  65 اختباراً
├── Dockerfile              صورة API/worker
├── docker-compose.yml      الخدمات كاملة + ملفات تعريف اختيارية
└── scripts/                fetch_components.sh، smoke_server.sh، verify_stack.sh، stack_verify.py، setup_telegram.sh
```

المكونات الرسمية وإصداراتها وتراخيصها: [docs/COMPONENTS.md](docs/COMPONENTS.md).
المعمارية وتفاصيل التدفق: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
