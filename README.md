# CloudArchive-IT332 — Distributed Cloud File Archive

**IT332 · Distributed Systems & Cloud Computing · Final Project**

نظام أرشفة وثائق موزّع: خدمة رفع ملفات مبنية على Flask تُخزّن الملفات في Amazon S3،
وتعمل كنسختين مستقلتين (حاويتين) على نفس خادم EC2، وتتفقان على قائد واحد عبر
خوارزمية Bully مع مراقبة Heartbeat وتجاوز فشل تلقائي (Fault Tolerance)، وأمامهما
Nginx لتوزيع الأحمال (بند البونص).

---

## 1. اسم المشروع (Project name)

`CloudArchive-IT332` — Cloud-Native File Sharing Service with distributed leader election.

## 2. وصف المشروع (Description)

CloudArchive خدمة مشاركة ملفات Cloud-Native:

- المستخدم يرفع ملفاً عبر `POST /upload` فيُخزَّن الملف في **Amazon S3** (وليس على قرص
  الحاوية)، ويُعاد له **رابط وصول موقّع (presigned URL)** صالح لمدة محدودة.
- بيانات الملف الوصفية (الاسم، الحجم، التصنيف، المفتاح داخل الـ Bucket) تُخزَّن أيضاً
  ككائن JSON داخل نفس الـ Bucket تحت `meta/`، لذلك أي عقدة تستطيع عرض/تنزيل أي ملف
  رُفع عبر العقدة الأخرى — الحالة المشتركة هي S3 وليست ذاكرة العملية.
- تُشغَّل **نسختان** من التطبيق (Node 1 و Node 2) كحاويتين منفصلتين. كل عقدة تعرف
  أولويات الأخرى، وتتبادل رسائل `ELECTION` / `OK` / `COORDINATOR` / `HEARTBEAT`
  عبر HTTP حقيقي.
- عند توقف القائد، يكتشف ذلك عبر Heartbeat بعد `FAILURE_TIMEOUT_SECONDS`، فيبدأ
  انتخاب جديد وينتقل القائد للعقدة الأخرى، ويستمر النظام في خدمة الطلبات.
- Nginx (اختياري) يوزّع الطلبات على العقدتين بـ `least_conn`، ويعيد المحاولة على
  العقدة الأخرى عند فشل إحداهما.

## 3. أهداف المشروع (Objectives)

1. بناء خدمة رفع ملفات حقيقية تصل إلى S3 عبر `boto3` وترجع الرابط للمستخدم.
2. الوصول إلى AWS بدون أي مفتاح مكتوب في الكود (IAM Role على EC2).
3. تغليف التطبيق في صورة Docker قابلة للنشر، مع فهم Port Mapping.
4. تطبيق مفهوم موزّع حقيقي: Leader Election + Heartbeat + Fault Tolerance بين عمليتين.
5. معالجة الطلبات المتزامنة (Multithreading) مع تحقق صحيح من الملفات وأكواد HTTP.
6. توثيق كامل + عرض حي + إجابات مناقشة شفهية.
7. (بونص) توزيع أحمال عبر Nginx يعمل بالتكامل مع انتخاب القائد دون الخلط بينهما.

## 4. المتطلبات الرسمية العشرة (Official requirements)

| # | المتطلب الرسمي | كيف نُفِّذ |
|---|---|---|
| 1 | Flask + `POST /upload` + boto3 → S3 + إرجاع الرابط | `app/routes/upload.py` — مسار `/upload` (والحفاظ على `/api/upload` للواجهة) |
| 2 | S3 Bucket + IAM Role على EC2 بدون Access Keys | `app/services/s3_service.py` (default provider chain) + `iam/` |
| 3 | Dockerfile + فهم `-p 8000:5000` | `Dockerfile` + `docker-compose.yml` |
| 4 | النشر على EC2 Ubuntu + Security Groups | `docs/DEPLOYMENT.md` |
| 5 | نسختان + Bully + Heartbeat + Fault Tolerance | `app/distributed/` (bully, heartbeat, node, leader_manager) |
| 6 | Multithreading + تحقق + أكواد الحالة | Gunicorn 1 worker × 16 threads + `app/utils/validators.py` |
| 7 | README + توزيع أدوار الطلاب الثلاثة | هذا الملف (§20 Team Roles) |
| 8 | لا شرائح عرض — عرض حي + مناقشة شفهية | `DEMO_GUIDE.md` + `ORAL_QA.md` |
| 9 | التسليم + التنظيف بعد المناقشة | `CLEANUP.md` + `scripts/cleanup.sh` |
| 10 | (بونص) Load Balancing بـ Nginx | `nginx/nginx.conf` + `docker compose --profile bonus up -d` |

## 5. التقنيات المستخدمة (Technology stack)

| الطبقة | التقنية |
|---|---|
| Web framework | Python 3.12 · Flask 3.0.3 |
| WSGI server | Gunicorn 22 (worker واحد + threads) |
| Storage | Amazon S3 عبر boto3 1.34 (SSE AES256) |
| HTTP بين العقد | requests 2.32 |
| الحاويات | Docker · Docker Compose |
| Load balancer | Nginx 1.27 (least_conn) |
| السحابة | AWS EC2 (Ubuntu) · IAM Role · Security Groups |
| الاختبارات | pytest 8.3 (+ خادم S3 محلي للتحقق من طرف إلى طرف) |
| الواجهة | Flask templates + HTML/CSS/JS (بدون mock data) |

## 6. Software Architecture

```
                     ┌──────────────────────────┐
   المتصفح / curl →   │  Nginx  (اختياري، بونص)   │  least_conn + retry
                     └───────────┬──────────────┘
                    ┌────────────┴─────────────┐
                    ▼                          ▼
          ┌───────────────────┐      ┌───────────────────┐
          │  Node 1 (:5000)   │◄────►│  Node 2 (:5000)   │
          │  Flask + Gunicorn │ HTTP │  Flask + Gunicorn │
          │  Bully + Heartbeat│      │  Bully + Heartbeat│
          └─────────┬─────────┘      └─────────┬─────────┘
                    │                          │
                    └──────────┬───────────────┘
                               ▼
                ┌──────────────────────────────┐
                │   Amazon S3 Bucket           │
                │   documents/<id>/<file>      │
                │   meta/<id>.json             │
                └──────────────────────────────┘
```

- **البيانات المشتركة** بين العقدتين هي S3 فقط؛ لا ذاكرة مشتركة ولا قاعدة بيانات محلية.
- **حالة الانتخاب** (node id, term, leader, heartbeat clock) تعيش داخل عملية كل عقدة
  ومحميّة بقفل `threading.RLock`.
- **القيادة والموازنة مفهومان مختلفان**: Nginx يوزّع *الطلبات*، وBully يختار *القائد*.
  كل عقدة تخدم أي طلب حتى لو لم تكن القائد.

## 7. Project Structure

```
CloudArchive-IT332-Final/
├── app/
│   ├── __init__.py              # application factory + error handlers
│   ├── config.py                # env-based config + startup validation
│   ├── distributed/
│   │   ├── node.py              # node identity + cluster state (thread-safe)
│   │   ├── bully.py             # Bully algorithm over HTTP
│   │   ├── heartbeat.py         # liveness supervision + auto re-election
│   │   └── leader_manager.py    # composed cluster/storage view
│   ├── routes/
│   │   ├── upload.py            # POST /upload  +  POST /api/upload
│   │   ├── documents.py         # list / detail / link / delete / stats
│   │   └── monitoring.py        # health, cluster status, /internal/* frames
│   ├── services/
│   │   ├── s3_service.py        # boto3 client, keys, presigned URLs, health
│   │   └── document_service.py  # validation → store → verify → metadata
│   ├── utils/                   # validators, internal-only decorator, logging
│   ├── templates/               # dashboard, documents, detail, monitoring
│   └── static/                  # CSS + JS (real API calls, no mocks)
├── docs/                        # API, architecture, deployment, audit, compliance
├── iam/                         # least-privilege policy + renderer
├── nginx/nginx.conf             # bonus load balancer
├── scripts/                     # start, verify_cluster, verify_upload_s3,
│                                # verify_nginx, validate_deployment, cleanup
├── tests/                       # pytest suite (no AWS calls)
├── Dockerfile
├── docker-compose.yml
├── requirements.txt / requirements-dev.txt
├── .env.example
├── README.md  DEMO_GUIDE.md  ORAL_QA.md  CLEANUP.md  FINAL_AUDIT_REPORT.md
└── run.py
```

## 8. Flask API Documentation

الواجهة الأساسية (كل الردود JSON):

| Method | Path | الغرض |
|---|---|---|
| POST | `/upload` | **المسار الرسمي**: رفع ملف → S3 → إرجاع الرابط (200 / 400) |
| POST | `/api/upload` | نفس الخدمة لواجهة الويب (201 / 400 / 413 / 415) |
| GET | `/api/documents` | قائمة/بحث (`q`, `category`, `from`, `to`) |
| GET | `/api/documents/<id>` | تفاصيل + رابط عرض + رابط تنزيل |
| GET | `/api/documents/<id>/link` | رابط موقّع جديد (`disposition=inline\|attachment`) |
| DELETE | `/api/documents/<id>` | حذف الوثيقة |
| GET | `/api/stats` | إحصاءات لوحة التحكم |
| GET | `/api/health` | فحص حياة (Docker healthcheck) |
| GET | `/api/ready` | جهوزية + فحص S3 حقيقي |
| GET | `/api/node/status` | حالة هذه العقدة (يُستخدم بين العقد) |
| GET | `/api/cluster/status` | صورة كاملة للعنقود (فحص حي للأقران) |
| GET | `/api/leader` | القائد الحالي + term |
| GET | `/api/monitoring` | كل بيانات صفحة المراقبة في طلب واحد |
| POST | `/api/election/start` | تشغيل انتخاب يدوي للعرض |
| GET | `/api/messages` | سجل رسائل التنسيق |
| POST | `/internal/heartbeat` | إطار heartbeat (محمي بـ token + مصدر خاص) |
| POST | `/internal/election` | إطار ELECTION |
| POST | `/internal/coordinator` | إعلان COORDINATOR |

كل رد يحمل `X-Served-By` (رقم العقدة) و`X-Node-Priority` — يُستخدمان لإثبات توزيع
الأحمال ولإثبات أي عقدة عالجت الطلب.

## 9. شرح Upload Endpoint

```
POST /upload
Content-Type: multipart/form-data
field: file  (إلزامي)
field: name, description, category  (اختيارية)
```

خطوات المعالجة بالترتيب:

1. التحقق من **وجود** الحقل `file` → وإلا `400 missing_file`.
2. قياس الحجم من الـ stream نفسه (لا نثق في `Content-Length`).
3. تنقية اسم الملف (يمنع `../` و`\` والأحرف الخطرة) — `secure_filename`.
4. التحقق من **الامتداد** ضمن قائمة مسموحة → وإلا `400 unsupported_file_type` على `/upload`.
5. رفض الملف **الفارغ** (0 بايت) → `400`.
6. رفض الملف **الأكبر** من `MAX_UPLOAD_MB` (افتراضي 25MB) → `400 file_too_large` على `/upload`.
7. رفع البايتات إلى S3 بـ `upload_fileobj` مع `ContentType` و`ServerSideEncryption=AES256`.
8. **إثبات التخزين**: `head_object` وقراءة `Content-Length` ومقارنته بالحجم المُرسل؛
   عند الاختلاف يُحذف الكائن ويُعاد خطأ (لا نُبقي ملفاً مبتوراً).
9. كتابة سجل JSON في `meta/<id>.json` (بعد نجاح الخطوة 8 فقط). لو فشلت الكتابة يُحذف
   الكائن (rollback) فلا تبقى وثيقة بلا سجل.
10. توليد رابط موقّع (best-effort): فشله لا يُفشل الرفع، بل يعيد `url_available: false`.
11. إرجاع `200` (على `/upload`) أو `201` (على `/api/upload`).

**لماذا مساران؟** المتطلب الرسمي يسمّي `/upload` ويطلب `200/400`. الواجهة الحالية
والاختبارات تستخدم `/api/upload` بدلالات REST (201, 413, 415). أُضيف المسار الرسمي
دون حذف القديم، وكلاهما يستدعي نفس دالة التخزين `_store()` — لا كود مكرر ولا
اختلاف في مكان التخزين:

```bash
curl -F "file=@report.pdf" -F "name=Q1 Report" -F "category=Reports" \
     http://localhost:8000/upload
```

## 10. شرح AWS S3

- الـ Bucket خاص (Private). لا وصول عام للملفات.
- بنية المفاتيح (Keys):

| Key | المحتوى |
|---|---|
| `documents/<doc_id>/<safe-name>` | بايتات الملف الأصلي |
| `meta/<doc_id>.json` | السجل الوصفي الكامل |

- التشفير: `ServerSideEncryption=AES256` على كل كائن (بايتات + metadata).
- الوصول للمستخدم عبر **Presigned URL** صالح 900 ثانية، ويُولَّد عند الطلب فقط
  (`/api/documents/<id>/link`) — لا نخزّن روابط دائمة.
- القراءة للقائمة تستخدم `list_objects_v2` مع **pagination** حتى لا تُقتطع القائمة
  عند تجاوز 1000 مفتاح.
- تصنيف الأخطاء: `connectivity` / `no_credentials` / `bucket_missing` /
  `access_denied` / `not_found` — كل سبب له رسالة مختلفة، لأن «S3 معطّل» و«الصلاحية
  مرفوضة» يحتاجان إجراءً مختلفاً.

## 11. شرح IAM Role

- **لا** مفاتيح داخل الكود، ولا في `.env`، ولا في الصورة، ولا في Git. `boto3`
  يستخدم **AWS Default Credential Provider Chain**.
- على EC2 تأتي الصلاحيات تلقائياً من **Instance Profile** عبر IMDSv2.
- الملف `iam/ec2-s3-least-privilege.json` يمنح فقط:
  `s3:ListBucket`, `s3:GetBucketLocation` على الـ bucket،
  و`PutObject/GetObject/DeleteObject/AbortMultipartUpload/ListMultipartUploadParts`
  على `documents/*` و`meta/*` فقط، مع **Deny** لأي طلب غير HTTPS.
- توليد السياسة لبكتتك:

```bash
./iam/render-policy.sh my-bucket-name > my-policy.json
```

- التحقق أن التطبيق فعلاً يأخذ الصلاحية من الدور:
  `GET /api/ready` → `"credential_source": "instance-role"`، أو من الحاوية:

```bash
docker compose exec node1 curl -s http://127.0.0.1:5000/api/ready
```

## 12. شرح Docker

- صورة أساس `python:3.12-slim`.
- `pip install -r requirements.txt` قبل نسخ الكود (استفادة من طبقات الكاش).
- مستخدم غير جذري `cloudarchive` (UID 10001).
- `HEALTHCHECK` على `/api/health`.
- **عامل Gunicorn واحد** + 16 threads. السبب: حالة الانتخاب في ذاكرة العملية؛ لو
  شغّلنا أكثر من worker لأصبح للحاوية الواحدة رأيان متناقضان عن القائد. التزامن
  يأتي من الـ threads، والتكرار (replication) يأتي من الحاويتين.

```bash
docker build -t cloudarchive-node:latest .
docker run --rm -p 8000:5000 --env-file .env cloudarchive-node:latest
```

## 13. شرح Port Mapping

`-p 8000:5000` تعني **`hostPort:containerPort`**:

- داخل الحاوية يستمع Gunicorn على `0.0.0.0:5000` (لا `127.0.0.1`، وإلا تعذّر الوصول
  من خارج الحاوية).
- على الخادم يُفتح المنفذ `8000`.
- Node 1 → `8000:5000`، Node 2 → `8001:5000`، Nginx → `80:80`.

## 14. شرح AWS EC2 Deployment

الدليل الكامل خطوة بخطوة في `docs/DEPLOYMENT.md`، وملخّصه:

1. إنشاء Bucket (خاص) + تفعيل الحجب العام.
2. إنشاء IAM Role بسياسة `iam/ec2-s3-least-privilege.json` + Instance Profile.
3. إطلاق EC2 Ubuntu مع تفعيل IMDSv2 و`HttpPutResponseHopLimit=2` (لأن Docker طبقة
   إضافية؛ بالقيمة الافتراضية 1 يفشل boto3 بـ `NoCredentialsError`).
4. Security Group: `22` من IPك فقط، `80` (و`8000` للعرض المباشر) — لا `0.0.0.0/0` على
   منافذ الإدارة.
5. تثبيت Docker + Compose plugin.
6. `git clone` ثم `.env` (bucket + token) ثم `docker compose up -d --build`.
7. التحقق: `/api/health`، `/api/ready` (يجب `instance-role`)، ثم رفع ملف حقيقي وظهوره
   في الـ Bucket.

## 15. شرح Bully Algorithm

الرسائل (كلها HTTP حقيقي بين العمليتين):

| الرسالة | المعنى |
|---|---|
| `ELECTION` | «أعتقد أن القائد سقط، وأنا أتنافس» (يحمل priority المرسل) |
| `OK` | «أنا أعلى أولوية، سأتنافس أنا» |
| `COORDINATOR` | «أنا القائد الجديد لهذا term» |
| `HEARTBEAT` | «ما زلت حياً وأنا القائد» |

الخطوات:

1. العقدة التي تشك في القائد ترسل `ELECTION` لكل قرين **أعلى أولوية** منها.
2. من يستقبلها وهو أعلى يرد `OK` ويبدأ انتخاباً خاصاً به (تصعيد للأعلى).
3. من استلم `OK` **لا** ينادِي نفسه قائداً، بل ينتظر `COORDINATOR`.
4. العقدة الأعلى بين الأحياء لا تتلقى `OK` → تنادي نفسها قائداً وترسل `COORDINATOR`
   للجميع مع `term` جديد.

الحرّاس (Guards) التي تمنع الحالات الشاذة:

- **term**: كل إعلان يحمل `term`؛ الحاكم يرفض أي `term` أقدم.
- **إعادة تأكيد القائد الحيّ**: لو وصل `ELECTION` قديم لقائد حيّ، يعيد إعلان نفسه
  بـ term أعلى بدل التنازل — فلا «يسرق» restart القيادة.
- **كسر التعادل**: عند تساوي الأولوية يفوز `(priority, node_id)` الأكبر.
- **مهلة الانتخاب**: انتخاب لم يتقارب خلال `ELECTION_TIMEOUT_SECONDS` يُعاد تشغيله.

الأولوية هنا هي معرّف ثابت لكل عقدة (`NODE_PRIORITY`): Node 1 = 10، Node 2 = 20،
لذلك القائد الطبيعي هو Node 2، وعند سقوطه يصبح Node 1 قائداً، وعند عودة Node 2
يستعيد القيادة عبر term جديد.

## 16. شرح Heartbeat

حلقتان في الخلفية داخل كل عملية:

- **القائد** يرسل `POST /internal/heartbeat` لكل قرين كل `HEARTBEAT_INTERVAL_SECONDS` (2s).
- **كل عقدة** تراقب `heartbeat_age()`؛ إذا تجاوزت `FAILURE_TIMEOUT_SECONDS` (6s) وكان
  القائد ليس هي، **تسأل القرين مرة واحدة** (`/api/node/status`) قبل إعلان الوفاة —
  حتى لا تُسبب حزمة ضائعة انتخاباً كاذباً.

ملاحظة مهمة: المهلة (6s) = 3 أضعاف الفاصل (2s) لتفادي الاهتزاز.

## 17. شرح Fault Tolerance

السيناريو المُثبت آلياً (`scripts/verify_cluster.py`، عمليتان حقيقيتان):

| الخطوة | النتيجة المرصودة |
|---|---|
| تشغيل العقدتين | 2/2 نشطة |
| تحديد القائد | Node 2 (priority 20) |
| `SIGKILL` على القائد | توقف فوري بلا تنظيف |
| اكتشاف السقوط | عبر Heartbeat timeout |
| انتخاب جديد | Node 1 قائد، term أعلى |
| استمرار الخدمة | الرفع والقائمة يعملان |
| إعادة تشغيل Node 2 | يعود للعنقود |
| استعادة القيادة | عبر term جديد يقبله القائد المؤقت |

**Partial Failure**: شبكة تقطع رسالة واحدة لا تعني موت العقدة؛ لذلك نتحقق بالاستعلام
المباشر قبل الانتخاب. **Split-brain** محدود لا مُلغى: مع عقدتين بلا quorum توجد نافذة
زمنية قصيرة؛ يغلقها حارس الـ term وقاعدة إعادة التأكيد، والقيود موثّقة صريحة في
`docs/ARCHITECTURE.md`.

## 18. شرح Multithreading

- Flask يُشغَّل عبر Gunicorn: `--workers 1 --threads 16`.
- العمليات المتزامنة تشارك نفس `node_state` المحمي بـ `RLock`، لذلك عدّادات الطلبات
  والرفعات لا تُفقد.
- كل طلب رفع مستقل: فشل طلب (ملف غير صالح أو خطأ S3) لا يؤثر على الطلبات الأخرى.
- الاختبارات: `tests/test_concurrency.py` + `tests/test_upload_official.py` ترسل عدة
  رفعـات بالتوازي وتتحقق من: عدد الوثائق، تفرّد المعرّفات، سلامة البايتات، وعدم
  وجود سجلات معلّقة.
- لماذا لا نستخدم عمليات (workers) متعددة؟ لأن حالة الانتخاب في الذاكرة؛ التزامن من
  الـ threads والتكرار من الحاويتين — وهذا موثّق في `Dockerfile` و`docs/ARCHITECTURE.md`.

## 19. شرح Nginx

`nginx/nginx.conf`:

- `upstream cloudarchive_nodes` يضم `node1:5000` و`node2:5000`.
- `least_conn` لتوزيع الطلبات على الأقل اتصالات (مناسب للرفع الكبير).
- `max_fails=3 fail_timeout=10s` + `proxy_next_upstream` لإعادة المحاولة على العقدة
  الأخرى عند الخطأ.
- `client_max_body_size 26m` أعلى من حد التطبيق (25MB) حتى يُعيد Flask رد JSON مفهوماً
  بدل صفحة HTML من Nginx.
- `location /internal/ { return 403; }` أول قاعدة — منع وصول الإنترنت لمسارات التنسيق.
- لا يعيد إضافة `X-Served-By` (كان ينتج `"1, 1"` مكرراً) — الرأس يمر كما هو من Flask.

## 20. شرح Load Balancing

- Nginx يوزّع **الطلبات**، وليس القيادة. العقدتان تخدمان دائماً؛ أي عقدة تستطيع الرد.
- النتيجة المُثبتة (`scripts/verify_nginx.py`، Nginx حقيقي + عمليتان):
  12 طلباً → 6 على Node 1 و6 على Node 2.
- عند `SIGKILL` للقائد: 20/20 طلباً نجحت عبر الـ proxy من العقدة الباقية.
- بعد إعادة تشغيل العقدة، تعود للتوزيع بعد نافذة `fail_timeout` (سلوك صحيح لـ Nginx).
- تشغيله:

```bash
docker compose --profile bonus up -d
```

## 21. خطوات التشغيل المحلي (بدون Docker)

```bash
cd CloudArchive-IT332-Final
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env          # املأ S3_BUCKET و INTERNAL_TOKEN (+ ADMIN_TOKEN اختياري)
./scripts/start.sh            # Node1 :8000 و Node2 :8001
```

للتحقق من المنطق الموزّع دون أي حساب AWS:

```bash
python scripts/verify_cluster.py     # عمليتان حقيقيتان + SIGKILL
python scripts/verify_upload_s3.py   # رفع حقيقي إلى S3 API محلي
python scripts/verify_nginx.py       # Nginx حقيقي + عقدتان
```

## 22. خطوات تشغيل Docker

```bash
cp .env.example .env
# .env: S3_BUCKET=...  INTERNAL_TOKEN=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))")
docker compose config         # التحقق من الصياغة
docker compose up -d --build  # العقدتان
docker compose ps             # كلتاهما healthy
docker compose --profile bonus up -d   # Nginx (بونص)
```

للإيقاف: `docker compose down`.

## 23. خطوات النشر على EC2

راجع §14 و`docs/DEPLOYMENT.md` (خطوات Ubuntu، Docker، Security Groups،
`HttpPutResponseHopLimit=2`، التحقق من S3 ومن الدور). أوامر التحقق بعد النشر:

```bash
curl -s http://<EC2-IP>/api/ready | python3 -m json.tool
curl -s http://<EC2-IP>/api/cluster/status | python3 -m json.tool
docker compose logs --tail=40 node1
```

## 24. خطوات الاختبار

```bash
# 1) الاختبارات (لا تتصل بـ AWS)
pytest -q

# 2) منطق موزّع حقيقي
python scripts/verify_cluster.py

# 3) تكامل boto3 ↔ S3 (خادم S3 محلي)
python scripts/verify_upload_s3.py

# 4) Load Balancing (Nginx حقيقي)
python scripts/verify_nginx.py

# 5) فحص ملفات النشر (Dockerfile/Compose/Nginx/IAM)
python scripts/validate_deployment.py

# الكل بأمر واحد
./scripts/test_cluster.sh
```

الاختبارات الآلية لا تثبت عمل AWS الحقيقي؛ راجع §29 و`FINAL_AUDIT_REPORT.md` لتمييز
ما تم التحقق منه فعلياً عمّا يحتاج EC2 وحساب AWS.

## 25. أمثلة على API Requests

```bash
# رفع (المسار الرسمي)
curl -F "file=@invoice.pdf" -F "category=Invoices" http://localhost:8000/upload

# رفع (مسار الواجهة)
curl -F "file=@invoice.pdf" http://localhost:8000/api/upload

# قائمة وبحث
curl "http://localhost:8000/api/documents?q=invoice&category=Invoices"

# رابط تنزيل موقّع
curl "http://localhost:8000/api/documents/doc_9f3c1a77b204/link?disposition=attachment"

# حالة العنقود والقائد
curl http://localhost:8000/api/cluster/status
curl http://localhost:8000/api/leader

# انتخابات يدوية (للعرض)
curl -X POST http://localhost:8000/api/election/start
```

## 26. أمثلة على Responses

نجاح `POST /upload` (200):

```json
{
  "success": true,
  "message": "Document uploaded successfully",
  "url": "https://bucket.s3.amazonaws.com/documents/doc_9f3c1a77b204/invoice.pdf?X-Amz-Signature=...",
  "url_available": true,
  "document": {
    "id": "doc_9f3c1a77b204",
    "filename": "invoice.pdf",
    "name": "invoice.pdf",
    "category": "Invoices",
    "size_bytes": 284133,
    "storage": "AWS S3",
    "bucket": "cloudarchive-it332-xxxx",
    "object_key": "documents/doc_9f3c1a77b204/invoice.pdf",
    "etag": "9b2cf5a1e0...",
    "encryption": "AES256",
    "uploaded_by_node": "1",
    "served_by": "1"
  },
  "verification": "head_object metadata matched the uploaded byte count",
  "elapsed_ms": 812
}
```

فشل `POST /upload` (400):

```json
{"success": false, "error": "validation_failed", "code": "unsupported_file_type",
 "message": "Unsupported file type '.exe'. Allowed: .csv, .doc, ..."}
```

فشل S3 (503):

```json
{"success": false, "error": "storage_unavailable", "reason": "access_denied",
 "message": "The instance role is not allowed to use this bucket; check the IAM policy."}
```

`GET /api/leader`:

```json
{"leader_id": "2", "leader_priority": 20, "term": 7,
 "is_local_node": false, "election_state": "stable", "node_id": "1", "priority": 10}
```

## 27. كيفية إيقاف وتشغيل العقد

```bash
# إيقاف عقدة واحدة: أوقف القائد فقط وأثبت Fault Tolerance
docker compose stop node2
docker compose logs -f node1        # ELECTION / COORDINATOR
curl http://localhost:8000/api/leader

# إعادتها
docker compose start node2
curl http://localhost:8001/api/leader

# إيقاف كل شيء
docker compose down
```

بدون Docker: `./scripts/start.sh` ثم `pkill -f "python3 run.py"`.

## 28. كيفية التحقق من S3

```bash
# 1) الحاوية ترى الـ bucket والدور
docker compose exec node1 curl -s http://127.0.0.1:5000/api/ready

# 2) رفع ملف ثم إثبات مستقل بمعرّف الوثيقة
DOC_ID=$(curl -s -F "file=@report.pdf" http://localhost:8000/upload \
         | python3 -c "import sys,json;print(json.load(sys.stdin)['document']['id'])")
curl -s -H "X-Admin-Token: $ADMIN_TOKEN" \
  "http://localhost:8000/api/admin/check/$DOC_ID"

# 3) من خارج التطبيق تماماً
aws s3 ls s3://$S3_BUCKET/documents/ --recursive --human-readable
aws s3api head-object --bucket $S3_BUCKET --key "documents/$DOC_ID/report.pdf"
```

يجب أن يعيد `/api/admin/check` الحقل `size_matches: true`، وأن يظهر الكائن في
`aws s3 ls` — هذا إثبات مستقل عن رد التطبيق نفسه.

## 29. كيفية تنظيف موارد AWS

بعد المناقشة فقط (لتجنّب الرسوم): `CLEANUP.md` يشرح الخطوات، والسكربت
`scripts/cleanup.sh` ينفّذها بحمايات (تحقق من الهوية، من صيغة `i-...`، من وسم
`Name=cloudarchive`، إعادة كتابة اسم البكت يدوياً، وطلب كلمة `yes`).
**لا يُنفَّذ أي حذف تلقائياً، ولا بدونه موافقة صريحة.**

```bash
./scripts/cleanup.sh --dry-run   # ماذا سيحدث فقط
./scripts/cleanup.sh             # تفاعلي بحمايات
```

---

## 30. حماية المسارات الإدارية (Operator Token)

هناك ثلاثة مسارات تُغيّر حالة النظام ولا يجوز أن تكون مفتوحة للعامة:

| المسار | الخطر |
|---|---|
| `POST /api/admin/seed` | يكتب كائنات تجريبية داخل الأرشيف |
| `GET /api/admin/check/<doc_id>` | يكشف بنية الـ Bucket ومفاتيح الكائنات |
| `POST /api/election/start` | يفرض انتخاباً على عنقود سليم (إرباك متعمّد) |

**الطبقة الأولى — داخل التطبيق:** تُمرَّر `X-Admin-Token` (أو الحقل `admin_token`
في طلب `POST`). المقارنة بـ `hmac.compare_digest`، وأي طلب بلا رمز أو برمز خاطئ
يعيد `403` **دون** تنفيذ أي عمل ودون كشف أي معلومة داخلية. إذا لم يُضبط أي رمز
فالمسار مغلق لا مفتوح.

**الطبقة الثانية — عند الوكيل:** Nginx يعيد `403` لكل بادئة `/api/admin/`
ولمسار `/api/election/start`، و`403` لكل `/internal/`. لا تعتمد الحماية على
Nginx وحده، لأن منفذ العقدة يمكن الاتصال به مباشرة (وهو مطلوب للعرض الحي).

**لماذا رَمزان مختلفان؟** `INTERNAL_TOKEN` سرّ بين الحاويات، و`ADMIN_TOKEN` سرّ
المشغّل. فصلهما يعني أن تسريب أحدهما لا يمنح الآخر: حاوية تستطيع إرسال Heartbeat
لا تستطيع تلقائياً بذر الأرشيف أو فرض انتخاب. إن ترك `ADMIN_TOKEN` فارغاً يعود
التطبيق إلى `INTERNAL_TOKEN` (سرّ واحد يكفي للتشغيل الصغير).

```bash
# توليد رمز مشغّل منفصل وحفظه في .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"

# استخدامه في العرض الحي
curl -s -X POST -H "X-Admin-Token: $ADMIN_TOKEN" \
     http://localhost:8000/api/admin/seed
curl -s -H "X-Admin-Token: $ADMIN_TOKEN" \
     http://localhost:8000/api/admin/check/$DOC_ID
curl -s -X POST -H "X-Admin-Token: $ADMIN_TOKEN" \
     http://localhost:8000/api/election/start
```

في صفحة **Monitoring** يوجد حقل «Operator token»؛ يُخزَّن في `sessionStorage`
فقط (لا في `localStorage` ولا في الصفحة) ويُرسَل مع زر «Trigger election».

**الاختبارات:** `tests/test_admin_security.py` يثبت الرفض بلا رمز، والرفض برمز
خاطئ، وأن رمز العنقود لا يعمل كرمز مشغّل، وأن المسارات العامة بقيت تعمل، وأن
الرمز لا يُطبع داخل HTML.

## 20. Team Roles and Responsibilities

توزيع عادل بين ثلاثة طلاب، وكل طالب قادر على شرح الجزء الذي بيده:

| الطالب | المسؤولية الأساسية | الملفات | ما يجب أن يشرحه |
|---|---|---|---|
| **Student 1** — Flask / Upload / S3 | خدمة الرفع، التحقق من الملفات، تكامل boto3، سياسة IAM | `app/routes/upload.py`, `app/services/s3_service.py`, `app/services/document_service.py`, `app/utils/validators.py`, `iam/*` | مسار `/upload` خطوة بخطوة، لماذا `head_object` بعد الرفع، معنى Presigned URL، لماذا لا نكتب مفاتيح، Least Privilege |
| **Student 2** — Docker / EC2 / Nginx | الحاوية، النشر على Ubuntu، Security Groups، توزيع الأحمال | `Dockerfile`, `docker-compose.yml`, `nginx/nginx.conf`, `scripts/start.sh`, `docs/DEPLOYMENT.md` | لماذا `-p 8000:5000`، لماذا `0.0.0.0`، لماذا worker واحد، `least_conn` و`fail_timeout`، `HttpPutResponseHopLimit=2` |
| **Student 3** — Bully / Heartbeat / Testing | الانتخاب، مراقبة الحياة، تجاوز الفشل، الاختبارات | `app/distributed/*`, `tests/*`, `scripts/verify_cluster.py`, `scripts/verify_nginx.py` | رسائل Bully والـ term، لماذا نسأل القرين قبل إعلان الوفاة، Split-brain، سيناريو `SIGKILL` |

مشاركة جماعية: كتابة `DEMO_GUIDE.md` و`ORAL_QA.md` والتدريب على العرض يقوم بها الثلاثة،
وكل طالب يشغّل السيناريو الخاص به في العرض الحي.

---

## Quick reference

| الأمر | الغرض |
|---|---|
| `pytest -q` | حزمة الاختبارات |
| `python scripts/verify_cluster.py` | انتخابات + Heartbeat + فشل حقيقي |
| `python scripts/verify_upload_s3.py` | رفع حقيقي إلى S3 API |
| `python scripts/verify_nginx.py` | توزيع أحمال بـ Nginx حقيقي |
| `python scripts/validate_deployment.py` | فحص Dockerfile/Compose/Nginx/IAM |
| `./scripts/test_cluster.sh` | كل ما سبق |
| `docker compose up -d --build` | تشغيل العقدتين |
| `docker compose --profile bonus up -d` | إضافة Nginx |