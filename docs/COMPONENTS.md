# ILDE — المكونات المفتوحة المصدر: المستودع الرسمي، الإصدار، الترخيص، وطريقة الدمج

هذا السجل يوثّق كل مشروع مفتوح المصدر مستخدم في التوليفة المعتمدة.
الإصدارات مثبّتة في `pyproject.toml` أو في وسوم الصور في `docker-compose.yml`.

## 1) التوليفة المعتمدة

| المجال | الأداة | المستودع الرسمي | الإصدار المثبّت | الترخيص | مسؤوليتها في ILDE | طريقة الدمج |
|---|---|---|---|---|---|---|
| الاكتشاف | SearXNG | https://github.com/searxng/searxng | صورة `searxng/searxng:2026.12.12-24d2ed53d` | AGPL-3.0 | بحث حي متعدد المحركات | خدمة مستقلة في Compose + عميل JSON في `src/ilde/discovery/searxng.py` (تمكين `json` في `deploy/searxng/settings.yml`) |
| الاكتشاف | cdx_toolkit | https://github.com/commoncrawl/cdx_toolkit | `0.9.39` | Apache-2.0 | استعلام فهارس CDX | حزمة Python مثبّتة؛ backend اختياري داخل `src/ilde/discovery/cdx.py` مع بديل HTTP مباشر |
| الاكتشاف | Common Crawl | https://commoncrawl.org / https://index.commoncrawl.org | مجموعات حية عبر `collinfo.json` (تُقرأ وقت التشغيل) | بيانات Common Crawl (شروط الاستخدام على الموقع) | اكتشاف تاريخي/واسع للنطاقات والمسارات | عميل `src/ilde/discovery/commoncrawl.py` عبر CDX API الرسمية |
| الفحص | ProjectDiscovery httpx | https://github.com/projectdiscovery/httpx | `v1.13.1` (ثنائي خارجي) | MIT | فحص النطاقات، الحالة، العنوان، بصمات التقنيات | ثنائي خارجي اختياري عند `ILDE_USE_HTTPX_CLI=true` في `src/ilde/inspection/httpx_probe.py`، مع بديل Python `httpx` |
| الفحص والاستخراج | Scrapling | https://github.com/D4Vinci/Scrapling | `0.5.4` | BSD-3-Clause | استخراج تكيفي للصفحات التي تفشل معها الأدوات العامة | حزمة اختيارية ضمن `pip install ".[extract]"` في `src/ilde/extraction/pipeline.py` |
| الزحف المستمر | Apache StormCrawler | https://github.com/apache/stormcrawler | `stormcrawler-4.0.0` | Apache-2.0 | دورة زحف HTML مستمرة (spout/status/parse/index) | `deploy/stormcrawler/Dockerfile` يبني المشروع من الـ archetype الرسمي `stormcrawler-archetype:4.0.0` فوق Storm 3.2.0 + Java 25؛ الـ archetype يستخدم `urlfrontier.Spout` و`urlfrontier.StatusUpdaterBolt`، والـ crawl ID مضبوط على `ilde`، والفهرس عبر `stormcrawler-opensearch` في `ilde_crawl` |
| الزحف المستمر | URLFrontier | https://github.com/crawler-commons/url-frontier | `2.6` | Apache-2.0 | طابور الروابط، الجدولة، معدلات الزيارة، حالة الروابط | صورة `crawlercommons/url-frontier:2.6` (RocksDB على قرص دائم) + stubs gRPC مولّدة من `proto/urlfrontier.proto` الرسمي في `src/ilde/crawl/` |
| الاستخراج | Trafilatura | https://github.com/adbar/trafilatura | `2.4.0` | Apache-2.0 | النص الرئيسي والعنوان والمؤلف والتاريخ | حزمة Python في `src/ilde/extraction/pipeline.py` |
| الاستخراج | extruct | https://github.com/scrapinghub/extruct | `0.18.0` | BSD-3-Clause | استخراج JSON-LD/Microdata/OpenGraph | حزمة Python في `src/ilde/extraction/pipeline.py` |
| الاستخراج | Apache Tika | https://github.com/apache/tika | صورة `apache/tika:4.3.0` | Apache-2.0 | الملفات والمرفقات والصفحات الصعبة | خدمة Compose + `PUT /tika` في `src/ilde/extraction/pipeline.py` |
| الرسائل | NATS JetStream (nats-server) | https://github.com/nats-io/nats-server | صورة `nats:2.15.4-alpine` | Apache-2.0 | ناقل أحداث دائم وإعادة تسليم | خدمة Compose + `nats-py 2.17.0` في `src/ilde/messaging/bus.py` (Stream `ILDE`، `Nats-Msg-Id`، ack صريح) |
| التخزين | PostgreSQL | https://www.postgresql.org | صورة `postgres:16.16-alpine` | PostgreSQL License | الحالة، الهرمية، مؤشرات الاستئناف، الطابور، الفرص | خدمة Compose + SQLAlchemy 2.1.10 / asyncpg 0.32.0 (`src/ilde/storage/`) |
| البحث | OpenSearch | https://github.com/opensearch-project/OpenSearch | صورة `opensearchproject/opensearch:2.19.9` | Apache-2.0 | فهرسة المحتوى، BM25 + kNN (هجين) | خدمة Compose + `opensearch-py 3.2.0` في `src/ilde/storage/opensearch_store.py` |
| الذكاء | Lingua (lingua-py) | https://github.com/pemistahl/lingua-py | `2.2.0` | Apache-2.0 | كشف اللغة | حزمة Python في `src/ilde/intelligence/language.py` |
| الذكاء | FlashText | https://github.com/vi3k6i5/flashtext | `2.7` | MIT | غربلة أولية سريعة للكلمات المفتاحية | حزمة Python في `src/ilde/intelligence/keyword_filter.py` |
| الذكاء | FastEmbed | https://github.com/qdrant/fastembed | `0.10.0` | Apache-2.0 | تمثيلات دلالية محلية | حزمة اختيارية ضمن `pip install ".[ai]"` في `src/ilde/intelligence/embeddings.py` |
| الذكاء | Qwen3-Reranker-8B | https://huggingface.co/Qwen/Qwen3-Reranker-8B | معرّف النموذج `Qwen/Qwen3-Reranker-8B` | Apache-2.0 | إعادة ترتيب حسب الصلة | خادم محلي متوافق OpenAI (`vllm/vllm-openai`, profile `ai`) واستدعاء `/v1/rerank` في `src/ilde/intelligence/reranker.py` |
| الذكاء | Qwen4-35B-A3B | https://huggingface.co/Qwen/Qwen4-35B-A3B / https://github.com/QwenLM/Qwen4 | معرّف النموذج `Qwen/Qwen4-35B-A3B` | Apache-2.0 | طبقة التحليل النهائي المحلية | خادم محلي متوافق OpenAI (profile `ai`) واستدعاء `/v1/chat/completions` في `src/ilde/intelligence/llm.py` |
| الخلاصات | RSSHub | https://github.com/DIYgod/RSSHub | صورة `diygod/rsshub:2026-12-16` | AGPL-3.0 | خلاصات لمنصات لا توفر RSS أصلي | خدمة Compose + `src/ilde/connectors/rsshub.py` |
| تشغيل الزحف | Apache Storm | https://github.com/apache/storm | `3.2.0` | Apache-2.0 | بيئة تشغيل StormCrawler 4.0.0 | صورة `storm:3.2.0` في `deploy/stormcrawler/` |

### حزم Python مساندة
`feedparser 6.0.14` (BSD-2-Clause)، `httpx 0.29.0` (BSD-3-Clause)، `websockets 17.4` (BSD-3-Clause)، `grpcio 1.86.1` (Apache-2.0)، `protobuf` (BSD-3-Clause)، `fastapi 0.168.1` (MIT)، `uvicorn 0.57.0` (BSD-3-Clause)، `pydantic 2.14.4` (MIT)، `PyYAML 6.0.5` (MIT)، `aiosqlite 0.21.0` (MIT).

## 2) أدوات مستبعدة من النواة (حسب المطلوب)
- NVIDIA API: غير مستخدمة، ولا يوجد أي استدعاء لها.
- Crawl4AI: غير مستخدمة.
- Harken: غير مستخدمة كنواة.
- Valkey: غير مستخدمة كناقل أحداث؛ الناقل هو NATS JetStream.

## 3) التراخيص وكيف نتعامل معها
- **AGPL-3.0 (SearXNG، RSSHub):** تعملان كخدمتين مستقلتين في Compose، ولا يُنسخ كودهما داخل حزمة `ilde`. أي تعديل على كودهما يبقى داخل صورتهما.
- **Apache-2.0 / MIT / BSD:** تُستخدم كمكتبات أو خدمات مع حفظ الإشعارات. ملفات الترخيص الأصلية تبقى في مصادر كل مشروع.
- **سكربت الجلب الاختياري:** `scripts/fetch_components.sh` يستنسخ المستودعات الرسمية بالإصدارات المثبّتة إلى `vendor/` (غير مرفقة) لأغراض التدقيق وإعادة البناء. التشغيل اليومي لا يحتاج `vendor/`.
