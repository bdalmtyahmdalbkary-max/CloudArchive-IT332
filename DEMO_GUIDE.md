# DEMO_GUIDE.md — سيناريو العرض الحي أمام الدكتور

**المادة:** IT332 · الأنظمة الموزعة والحوسبة السحابية
**المشروع:** CloudArchive-IT332
**الزمن المتوقع:** 10–12 دقيقة
**ملاحظة رسمية:** لا تُطلب شرائح عرض (No presentation slides). التقييم يتم بالعرض الحي
والمناقشة الشفهية، لذا هذا الملف هو نصّ البروفة، و`ORAL_QA.md` هو التحضير للأسئلة.

---

## 0. قبل دخول القاعة (Checklist — 5 دقائق قبل الموعد)

نفّذ هذه الخطوات **مسبقاً**، ولا تعتمد على الإنترنت في القاعة:

```bash
# 1) نسخة المشروع
cd ~/CloudArchive-IT332-Final

# 2) التأكد من الإعدادات (بكت خاص + توكن قوي)
grep -E "^(S3_BUCKET|INTERNAL_TOKEN|ADMIN_TOKEN|AWS_REGION)=" .env
#    ADMIN_TOKEN اختياري: إن كان فارغاً يستخدم التطبيق INTERNAL_TOKEN نفسه
export ADMIN_TOKEN="$(grep -E '^ADMIN_TOKEN=' .env | cut -d= -f2-)"
export ADMIN_TOKEN="${ADMIN_TOKEN:-$(grep -E '^INTERNAL_TOKEN=' .env | cut -d= -f2-)}"

# 3) تشغيل العقدتين + الوكيل
docker compose up -d --build
docker compose --profile bonus up -d
docker compose ps          # node1 و node2 = healthy

# 4) فحص سريع قبل العرض
curl -s http://localhost:8000/api/ready | python3 -m json.tool
```

> **إن لم يتوفر حساب AWS في القاعة:** استخدم سيناريو البديل في §9. لا تعرض شيئاً
> لم تُشغّله فعلاً — التمييز بين ما جُرِّب وما لم يُجرَّب جزء من التقييم.

---

## 1. تشغيل المشروع (دقيقة 0:00)

**قل:** «المشروع خدمة مشاركة ملفات Cloud-Native: Flask + Amazon S3، تعمل كنسختين
مستقلتين، بينهما انتخاب قائد بـ Bully ومراقبة Heartbeat، وأمامهما Nginx لتوزيع الأحمال.»

**اعرض:**

```bash
docker compose ps
```

**اشرح:** عمود `STATUS` يُظهر `healthy` للعقدتين (اعتماداً على `/api/health`)،
وعمود `PORTS` يُظهر `0.0.0.0:8000->5000/tcp` و`0.0.0.0:8001->5000/tcp`.

---

## 2. عرض Docker Containers (دقيقة 1:00)

```bash
docker ps --format "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"
docker inspect --format '{{.Config.User}}' cloudarchive-node1
docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' cloudarchive-node1 | grep -E "NODE_ID|NODE_PRIORITY|PEERS"
```

**اشرح ثلاث نقاط فقط:**

1. صورة واحدة (`cloudarchive-node:latest`) تُشغَّل مرتين — التكرار من العدد لا من الكود.
2. المستخدم غير جذري (`cloudarchive` / UID 10001) — `docker inspect` يثبته.
3. لا مفاتيح AWS في البيئة: لا `AWS_ACCESS_KEY_ID` ولا `AWS_SECRET_ACCESS_KEY`.

---

## 3. عرض العقدتين (دقيقة 2:00)

```bash
curl -s http://localhost:8000/api/node/status | python3 -m json.tool
curl -s http://localhost:8001/api/node/status | python3 -m json.tool
curl -s http://localhost:8000/api/cluster/status | python3 -m json.tool
```

**اشرح:** كل عقدة لها `node_id` و`priority` مستقلان، وكل واحدة «ترى» الأخرى عبر
`/api/node/status` (طلب HTTP حقيقي، لا متغير مشترك). في `cluster/status` لاحظ
`active_nodes: 2` و`total_nodes: 2` و`watchdog_running: true`.

---

## 4. عرض القائد الحالي (دقيقة 3:00)

```bash
curl -s http://localhost:8000/api/leader | python3 -m json.tool
curl -s http://localhost:8001/api/leader | python3 -m json.tool
```

**اشرح:** كلاهما يعطي **نفس** `leader_id` ونفس `term`. القائد الطبيعي هو Node 2
لأن أولويته 20 > 10 (قاعدة Bully: الأعلى أولوية يفوز).

**أو من الواجهة:** افتح `http://<EC2-IP>/monitoring` — بطاقة Cluster تُظهر القائد
و`term` وحالة الانتخاب وسجل رسائل التنسيق (`ELECTION` / `OK` / `COORDINATOR`).

---

## 5. رفع ملف باستخدام `/upload` (دقيقة 4:00)

```bash
echo "Quarterly numbers for the demo" > /tmp/demo-report.txt
curl -s -F "file=@/tmp/demo-report.txt" \
     -F "name=Demo Report" -F "category=Reports" \
     http://localhost:8000/upload | tee /tmp/upload.json | python3 -m json.tool
```

**اشرح الرد:**

- `"success": true` ورمز HTTP **200** (شرط المتطلب الرسمي).
- `"url"` هو **Presigned URL** صالح مؤقتاً — وليس رابطاً دائماً.
- `"document.object_key"` = `documents/doc_xxx/demo-report.txt` داخل الـ Bucket.
- `"encryption": "AES256"` — التشفير على جانب الخادم.
- `"verification": "head_object ..."` — الإثبات أن البايتات وصلت فعلاً.

**أثبت أن الرابط يعمل:**

```bash
URL=$(python3 -c "import json;print(json.load(open('/tmp/upload.json'))['url'])")
curl -s "$URL"          # يجب أن يعيد نص الملف نفسه
```

**اختبر الرفض (400):**

```bash
printf 'MZ' > /tmp/bad.exe
curl -s -o /dev/null -w "%{http_code}\n" -F "file=@/tmp/bad.exe" http://localhost:8000/upload
# 400
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://localhost:8000/upload
# 400 (بدون ملف)
```

---

## 6. إثبات ظهور الملف داخل S3 Bucket (دقيقة 5:00)

**ثلاث طبقات إثبات، من الأقوى للأضعف — استخدم الأقوى:**

```bash
# (أ) من خارج التطبيق تماماً: AWS CLI
DOC_ID=$(python3 -c "import json;print(json.load(open('/tmp/upload.json'))['document']['id'])")
aws s3 ls "s3://$S3_BUCKET/documents/$DOC_ID/" --human-readable
aws s3api head-object --bucket "$S3_BUCKET" --key "documents/$DOC_ID/demo-report.txt"

# (ب) من الـ Console: S3 → الـ Bucket → documents/ → المجلد
#     يظهر الملف بحجمه وتاريخ رفعه

# (ج) فحص مستقل داخل التطبيق (يعيد قراءة الكائن وحده)
curl -s -H "X-Admin-Token: $ADMIN_TOKEN" \
  "http://localhost:8000/api/admin/check/$DOC_ID" | python3 -m json.tool
```

**اشرح:** الحقل `size_matches: true` يعني أن الحجم المخزَّن يطابق الحجم المرسل.
هذا استدعاء `head_object` منفصل، لا مجرد تصديق على رد الرفع.

**أثبت أن العقدة الأخرى ترى نفس الملف** (الحالة مشتركة عبر S3 وليست في الذاكرة):

```bash
curl -s http://localhost:8001/api/documents | python3 -m json.tool | head -20
```

---

## 7. إيقاف القائد وإثبات انتقال القيادة (دقيقة 6:30)

```bash
# من هو القائد الآن؟
LEADER=$(curl -s http://localhost:8000/api/leader | python3 -c "import sys,json;print(json.load(sys.stdin)['leader_id'])")
echo "leader = $LEADER"

# أوقف عقدة القائد (بلا إغلاق لطيف)
docker compose stop "node$LEADER"

# راقب سجل العقدة الباقية
docker compose logs -f --tail=30 "node$((3-LEADER))"
```

**انتظر ~6–10 ثوانٍ ثم اشرح ما ظهر في السجل بالترتيب:**

1. `HEARTBEAT_TIMEOUT` — «مرّ `FAILURE_TIMEOUT_SECONDS` بلا نبضة».
2. `ELECTION` — العقدة الباقية بدأت التنافس.
3. `COORDINATOR` — نادت نفسها قائدة بـ `term` أعلى.

```bash
curl -s http://localhost:$([ "$LEADER" = "1" ] && echo 8001 || echo 8000)/api/leader | python3 -m json.tool
```

**اشرح:** `leader_id` تغيّر، و`term` زاد — لذلك أي رسالة قديمة من القائد الميت تُرفض
لأن `term` أقدم. هذا هو حارس منع التعارض.

---

## 8. اختبار Fault Tolerance (دقيقة 8:00)

**أثبت أن الخدمة استمرت أثناء غياب القائد:**

```bash
# رفع من العقدة الباقية
curl -s -o /dev/null -w "upload after failover: %{http_code}\n" \
     -F "file=@/tmp/demo-report.txt" http://localhost:8000/upload

# عبر الوكيل أيضاً (البونص)
for i in $(seq 1 10); do
  curl -s -o /dev/null -w "%{http_code} " http://localhost/api/health
done; echo
```

**ثم أعد العقدة:**

```bash
docker compose start "node$LEADER"
sleep 8
curl -s http://localhost:8000/api/cluster/status | python3 -m json.tool | grep -E "leader_id|term|active_nodes"
```

**اشرح:** العقدة العائدة **لا تسرق** القيادة من قائد حيّ؛ تتبنّى الـ term الحالي،
ثم — لأن أولويتها أعلى — تستعيد القيادة عبر **term جديد** يعلنه القائد المؤقت نفسه
فيقبله. أي: انتقال سلس بلا قتال على نفس الـ term.

**لو سُئلت: أين Split-brain؟** الجواب في `ORAL_QA.md` §4: محدود لا مُلغى مع عقدتين
بلا quorum، ويُغلق بحارس الـ term خلال دورة ذهاب وعودة، والقيود موثّقة صريحة.

---

## 9. اختبار Multithreading (دقيقة 9:30)

**الطريقة 1 — سكربت جاهز (الأفضل للعرض):**

```bash
python scripts/verify_upload_s3.py     # يشمل رفعاً متوازياً على مسار /upload
pytest -q tests/test_concurrency.py tests/test_upload_official.py
```

**الطريقة 2 — من الطرفية بأوامر متوازية:**

```bash
for i in $(seq 1 8); do
  ( curl -s -o /dev/null -w "req$i=%{http_code}\n" \
      -F "file=@/tmp/demo-report.txt;filename=parallel-$i.txt" \
      http://localhost:8000/upload ) &
done; wait
```

**اشرح:** كل الطلبات عادت 200، وكل ملف حصل على `id` مختلف ومعرّف تخزين مختلف —
لا تصادم مفاتيح. السبب: Gunicorn بـ 16 threads، و`document_service.create` يولّد
`doc_id` فريداً عبر `uuid4`، والتشفير/الرفع لكل طلب مستقل.

**أثبت أن فشلاً لا يُسقط البقية:** أرسل ملفاً خاطئاً وسط الطلبات:

```bash
( curl -s -o /dev/null -w "bad=%{http_code}\n" -F "file=@/tmp/bad.exe" http://localhost:8000/upload ) &
( curl -s -o /dev/null -w "good=%{http_code}\n" -F "file=@/tmp/demo-report.txt" http://localhost:8000/upload ) &
wait
```

---

## 10. عرض Nginx Load Balancing (دقيقة 10:30)

```bash
# 1) الصياغة صحيحة
docker compose exec nginx nginx -t

# 2) التوزيع: 12 طلباً -> عدد الردود لكل عقدة
for i in $(seq 1 12); do
  curl -s -D - -o /dev/null http://localhost/api/health | grep -i "^X-Served-By"
done | sort | uniq -c

# 3) مسارات التنسيق الداخلية محجوبة من الإنترنت
curl -s -o /dev/null -w "internal via proxy: %{http_code}\n" \
     -X POST -H "Content-Type: application/json" \
     -d '{"term":1,"leader_id":"1","priority":10}' \
     http://localhost/internal/heartbeat
# 403

# 4) الخدمة تستمر عند توقف عقدة: أوقف إحداهما ثم كرر (2)
docker compose stop node2
for i in $(seq 1 6); do curl -s -o /dev/null -w "%{http_code} " http://localhost/api/health; done; echo
docker compose start node2
```

**اشرح الفرق الجوهري — هذه أهم نقطة في البونص:**

| | Load Balancing (Nginx) | Leader Election (Bully) |
|---|---|---|
| ماذا يوزّع/يختار | **الطلبات** بين العقد | **القيادة** (منسّق واحد) |
| من يقرر | Nginx | العقد نفسها عبر HTTP |
| عند فشل عقدة | يحوّل الطلب للعقدة الأخرى | ينتخب قائداً جديداً |
| هل يتوقف النظام؟ | لا | لا |

«العقدتان تخدمان دائماً؛ القيادة مسؤولية تنسيقية لا شرط لخدمة الطلب.»

---

## 11. شرح النتائج (دقيقة 11:30)

اعرض الأرقام التي حصلت عليها فعلاً في هذه الجلسة، لا أرقاماً محفوظة:

```bash
pytest -q                                   # عدد الاختبارات الناجحة
python scripts/verify_cluster.py            # 14/14
python scripts/verify_upload_s3.py          # 14/14
python scripts/verify_nginx.py              # 18/18
python scripts/validate_deployment.py       # 45/45
```

**الجملة الختامية:** «ثلاثة مستويات تحقق مختلفة: اختبارات وحدة لا تتصل بالشبكة،
وسكربتات تشغّل عمليات حقيقية (عمليتان، Nginx حقيقي، S3 API حقيقي)، ثم ما يحتاج
حساب AWS فعلي — وهذا مثبَّت في `FINAL_AUDIT_REPORT.md` بحالة `NOT TESTED` بدل
ادّعاء نجاح.»

---

## 12. البديل عند عدم توفر AWS في القاعة

بدل `aws s3 ls` استخدم سكربت التحقق الذي يشغّل خادم S3 متوافقاً محلياً:

```bash
python scripts/verify_upload_s3.py
```

**قل صراحة:** «الرفع الحقيقي إلى AWS مع IAM Role يحتاج EC2؛ ما أُثبته الآن أن مسار
boto3↔S3 يعمل فعلياً على بروتوكول S3، وأن الدور هو مصدر الصلاحية في الإنتاج — وهذا
الجزء مُعلَّم `NOT TESTED` في تقرير التدقيق لأن البيئة الحالية بلا حساب AWS.»

هذا الجواب يحمي درجتك: الصدق في التمييز بين ما جُرِّب وما لم يُجرَّب مطلوب صريحاً في
المتطلبات.

---

## 13. أخطاء شائعة في العرض وكيف تتجنبها

| الخطأ | التصرف الصحيح |
|---|---|
| «القيادة انتقلت» قبل انتهاء المهلة | اصمت 6–10 ثوانٍ حتى يظهر `HEARTBEAT_TIMEOUT` في السجل |
| إيقاف القائد بـ `docker compose stop` ثم استنتاج أنه «انهيار» | `stop` إغلاق لطيف؛ للانهيار الحقيقي استخدم `docker kill` أو `verify_cluster.py` (SIGKILL) |
| القول «Nginx ينتخب القائد» | خطأ فادح؛ Nginx يوزّع الطلبات فقط (§10) |
| عرض رابط Presigned ووصفه بأنه «رابط الملف الدائم» | هو مؤقت (900 ثانية) ويُعاد توليده عند الطلب |
| نسيان أن الـ 200 مطلوب لـ `/upload` | المسار الرسمي يعيد 200؛ `/api/upload` يعيد 201 |
| تشغيل العرض والـ `.env` فيه توكن `change-me` | التطبيق يرفض الإقلاع في `ENVIRONMENT=production` — وهذا مقصود |

---

## 14. خطة زمنية مضغوطة (5 دقائق)

إن ضاق الوقت، اعرض بالترتيب: `docker compose ps` → `api/leader` → `/upload` + `aws s3 ls`
→ `docker compose stop node2` + السجل → `curl /api/health` عبر Nginx. أربع نقاط تغطي
كل البنود الأساسية.