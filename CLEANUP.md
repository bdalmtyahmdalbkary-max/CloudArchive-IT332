# CLEANUP.md — إنهاء الموارد بعد المناقشة

**الهدف:** منع استمرار رسوم AWS. المتطلب الرسمي ينص على إيقاف (Terminate) خادم EC2
وحذف (Delete) الـ S3 Bucket **فوراً** بعد المناقشة.

> **تحذير صريح:** الأوامر في هذا الملف **حذف نهائي**. لا تُنفِّذ أي منها قبل المناقشة،
> ولا تُنفِّذها على مورد لم تتأكد أنه لمشروعك. السكربت المرفق
> (`scripts/cleanup.sh`) يطبّق حمايات ويطلب كلمة `yes` صريحة، لكنه **لا** يُشغَّل
> تلقائياً ولا بدونه موافقتك.

---

## 0. قبل الحذف — خمس دقائق حفظ الأدلة

المناقشة قد تنتهي وتحتاج إثباتاً لاحقاً (تقرير، إعادة تصحيح):

```bash
# 1) حفظ لقطات الإثبات في مجلد محلي
mkdir -p ~/cloudarchive-evidence && cd ~/cloudarchive-evidence
docker compose ps                              > containers.txt
curl -s http://localhost:8000/api/cluster/status > cluster-status.json
curl -s http://localhost:8000/api/leader         > leader.json
pytest -q --junitxml=pytest-report.xml         > pytest.txt 2>&1

# 2) نسخة من الكود والوثائق (المصدر يُسلَّم أصلاً)
cp -r ~/CloudArchive-IT332-Final ./source-backup

# 3) صورة من S3 (اختياري، لو أردت الاحتفاظ بالملفات المرفوعة)
aws s3 sync "s3://$S3_BUCKET/documents" ./documents-copy

# 4) احتفظ برقم الحساب واسم الـ bucket للتقرير
aws sts get-caller-identity
echo "bucket=$S3_BUCKET region=$AWS_REGION instance=$EC2_INSTANCE_ID"
```

**لا تحذف قبل أن تنسخ كل ما تحتاجه** — الحذف لا رجعة فيه.

---

## 1. إيقاف الحاويات (محلياً وعلى EC2)

```bash
cd ~/CloudArchive-IT332-Final

# إيقاف وإزالة الحاويات والشبكة (لا يحذف الصور)
docker compose down --remove-orphans

# لو شغّلت الـ profile الاختياري
docker compose --profile bonus down --remove-orphans

# التحقق: لا شيء متبقٍّ
docker ps -a | grep cloudarchive    # يجب ألا يطبع شيئاً
```

اختياري — حذف الصورة والشبكة والمساحات:

```bash
docker image rm cloudarchive-node:latest
docker network rm cloudarchive_cloudarchive-net 2>/dev/null || true
docker system prune -f          # يحذف الحاويات الموقوفة والصور غير المستخدمة
```

> **لا** تحذف `.env` قبل حفظ اسم الـ bucket منه — تحتاجه في الخطوات التالية.

---

## 2. تفريغ وحذف S3 Bucket

**سبب التفريغ أولاً:** AWS يرفض حذف bucket غير فارغ (`BucketNotEmpty`). والنسخ
المُصدَّرة (versioning) تترك **delete markers** فلا يكفي `aws s3 rm` وحده.

### 2.1 التحقق من المحتوى أولاً

```bash
# كم كائناً؟ وكم الحجم؟
aws s3 ls "s3://$S3_BUCKET" --recursive --human-readable --summarize | tail -5

# هل النسخ (versioning) مفعّل؟
aws s3api get-bucket-versioning --bucket "$S3_BUCKET"
```

### 2.2 الحذف الكامل (يدعم النسخ)

```bash
# الطريقة الآمنة الشاملة: تفرّغ كل الإصدارات والـ delete markers
aws s3 rm "s3://$S3_BUCKET" --recursive

# إن كان versioning مفعّلاً، أزل الإصدارات المتبقية:
aws s3api list-object-versions --bucket "$S3_BUCKET" \
  --query 'Versions[].{Key:Key,VersionId:VersionId}' --output text \
  | while read -r key version; do
      aws s3api delete-object --bucket "$S3_BUCKET" --key "$key" --version-id "$version"
    done

aws s3api list-object-versions --bucket "$S3_BUCKET" \
  --query 'DeleteMarkers[].{Key:Key,VersionId:VersionId}' --output text \
  | while read -r key version; do
      aws s3api delete-object --bucket "$S3_BUCKET" --key "$key" --version-id "$version"
    done

# الآن يمكن الحذف
aws s3api delete-bucket --bucket "$S3_BUCKET" --region "$AWS_REGION"
```

### 2.3 التحقق

```bash
aws s3api head-bucket --bucket "$S3_BUCKET"    # يجب أن يعيد 404
```

> ملاحظة: **اسم الـ bucket محجوز عالمياً**. بعد الحذف قد يأخذه شخص آخر، فلا تعتمد
> على الاسم القديم في إعادة التشغيل — اختر اسماً جديداً.

---

## 3. إنهاء EC2 Instance

```bash
# 1) تأكد أنه الـ instance الصحيح قبل الإنهاء
aws ec2 describe-instances --instance-ids "$EC2_INSTANCE_ID" \
  --query 'Reservations[0].Instances[0].{State:State.Name,Type:InstanceType,Tags:Tags}'

# 2) الإنہاء (لا رجعة فيه — الـ EBS المرتبط بالمواليد يُحذف تلقائياً)
aws ec2 terminate-instances --instance-ids "$EC2_INSTANCE_ID"

# 3) انتظر الحالة terminated
aws ec2 wait instance-terminated --instance-ids "$EC2_INSTANCE_ID"
aws ec2 describe-instances --instance-ids "$EC2_INSTANCE_ID" \
  --query 'Reservations[0].Instances[0].State.Name'
```

> **لماذا Terminate وليس Stop؟** `stop` يوقف الحوسبة لكنه يُبقي الـ EBS والـ EIP
> والـ role association — أي **رسوم** مستمرة. `terminate` هو الإنهاء الفعلي.

---

## 4. حذف الموارد المتبقية

الأشياء التي تُنسى وتسبب فواتير صغيرة متكررة:

### 4.1 IAM Role وInstance Profile

```bash
# احذف الدور من الـ profile أولاً، ثم الـ profile، ثم الدور
aws iam remove-role-from-instance-profile \
  --instance-profile-name CloudArchiveEC2Profile \
  --role-name CloudArchiveEC2Role

aws iam delete-instance-profile --instance-profile-name CloudArchiveEC2Profile

# احذف السياسات المضمّنة (inline) قبل الدور
aws iam list-role-policies --role-name CloudArchiveEC2Role
aws iam delete-role-policy --role-name CloudArchiveEC2Role \
  --policy-name CloudArchiveS3Access

aws iam delete-role --role-name CloudArchiveEC2Role
```

> لو أعطيت النموذج `Role` تبعية لمجموعة أمان أو خدمة أخرى، افصلها أولاً.

### 4.2 Security Group

```bash
aws ec2 describe-security-groups --group-names CloudArchiveSG \
  --query 'SecurityGroups[0].GroupId' --output text
aws ec2 delete-security-group --group-name CloudArchiveSG
```

(لا يمكن حذف مجموعة أمنية مرتبطة بمورد آخر — أنهِ الـ instance أولاً كما في §3.)

### 4.3 عناوين IP المرنة (Elastic IP)

```bash
aws ec2 describe-addresses --query 'Addresses[].{IP:PublicIp,Alloc:AllocationId}'
aws ec2 release-address --allocation-id eipalloc-xxxxxxxxxxxxxxxxx
```

> **EIP غير مرتبط = رسوم ساعية.** هذا من أكثر أسباب الفواتير المفاجئة.

### 4.4 EBS Volumes المتبقية

```bash
aws ec2 describe-volumes --filters Name=status,Values=available \
  --query 'Volumes[].{Id:VolumeId,Size:Size,Created:CreateTime}'
# احذف فقط ما تعرف أنه لمشروعك
aws ec2 delete-volume --volume-id vol-xxxxxxxxxxxxxxxxx
```

### 4.5 السجلات (CloudWatch) — اختياري

```bash
aws logs describe-log-groups --query 'logGroups[].logGroupName'
aws logs delete-log-group --log-group-name /cloudarchive/nodes
```

---

## 5. الطريقة السريعة: السكربت المرفق

`scripts/cleanup.sh` ينفّذ §1–§4 بحمايات:

| الحماية | لماذا |
|---|---|
| يطبع هوية AWS الحالية أولاً | يمنع الحذف في حساب خاطئ |
| يقبل فقط `i-[0-9a-f]{8,17}` | يمنع تمرير اسم بدل معرّف |
| يتطلب وسم `Name` يحتوي `cloudarchive` | يمنع إنهاء instance لا يخصّك |
| يطلب إعادة كتابة اسم الـ bucket يدوياً | يمنع الحذف العرضي |
| يفرّغ الإصدارات و`delete markers` | يمنع `BucketNotEmpty` |
| يطلب كلمة `yes` حرفياً | بوابة أخيرة |

```bash
# 1) معاينة فقط — لا يغيّر شيئاً
./scripts/cleanup.sh --dry-run

# 2) التنفيذ (تفاعلي)
export AWS_REGION=us-east-1
export S3_BUCKET=cloudarchive-it332-xxxx
export EC2_INSTANCE_ID=i-0123456789abcdef0
./scripts/cleanup.sh
```

السكربت **لا** يُشغَّل من تلقاء نفسه ولا يحذف مورداً لم يُذكر صراحة.

---

## 6. التحقق النهائي: هل بقي شيء يكلّف؟

```bash
echo "--- EC2 (يجب ألا يظهر instance running) ---"
aws ec2 describe-instances \
  --filters "Name=instance-state-name,Values=running,stopped" \
  --query 'Reservations[].Instances[].{Id:InstanceId,State:State.Name,Name:Tags[?Key==`Name`]|[0].Value}' \
  --output table

echo "--- S3 (يجب أن تكون قائمتك فارغة) ---"
aws s3 ls

echo "--- EIPs غير مرتبطة ---"
aws ec2 describe-addresses --query 'Addresses[?AssociationId==null].[PublicIp,AllocationId]' --output table

echo "--- EBS غير مرتبطة ---"
aws ec2 describe-volumes --filters Name=status,Values=available \
  --query 'Volumes[].[VolumeId,Size,CreateTime]' --output table

echo "--- IAM roles ---"
aws iam list-roles --query 'Roles[?contains(RoleName,`CloudArchive`)].RoleName' --output table
```

كل الأقسام يجب أن تكون **فارغة**. أي سطر متبقٍّ = مورد يكلّف.

**الأفضل أيضاً:** افتح **AWS Billing → Cost Explorer** وتأكد أن التوقع لليوم التالي
صِفر. هذا هو الفحص الحقيقي لأنه يقيس الرسوم لا الموارد.

---

## 7. جدول المخاطر

| المورد | لو نُسي | التكلفة التقريبية |
|---|---|---|
| EC2 Instance يعمل | رسوم ساعية مستمرة | الأعلى |
| EBS Volume غير مرتبط | رسوم لكل GB/شهر | متوسطة |
| Elastic IP غير مرتبط | رسوم ساعية | متوسطة (مفاجئة) |
| S3 Bucket بملفات | رسوم تخزين شهرياً | منخفضة لكن دائمة |
| CloudWatch Logs | رسوم تخزين | منخفضة |
| IAM Role | لا تكلفة | صفر (لكن حذفه ترتيب) |
| Security Group | لا تكلفة | صفر |

---

## 8. بعد الحذف — ماذا تعيد إن أردت إعادة العرض؟

1. أنشئ bucket جديداً باسم **مختلف** (الاسم القديم قد يكون محجوزاً).
2. أنشئ IAM Role بسياسة `iam/render-policy.sh` للاسم الجديد.
3. أطلق instance جديداً مع `HttpPutResponseHopLimit=2`.
4. `.env` جديد (bucket + `INTERNAL_TOKEN` جديد)، ثم `docker compose up -d --build`.
5. تحقق: `curl -s http://<IP>/api/ready` → `credential_source: instance-role`.

كل الخطوات في `docs/DEPLOYMENT.md`.

---

## 9. سجل التنفيذ (املأه بعد المناقشة)

| الخطوة | التاريخ | نُفِّذت | ملاحظة |
|---|---|---|---|
| نسخ الأدلة | | ☐ | |
| `docker compose down` | | ☐ | |
| تفريغ S3 | | ☐ | |
| حذف S3 Bucket | | ☐ | |
| Terminate EC2 | | ☐ | |
| حذف IAM Role/Profile | | ☐ | |
| حذف Security Group | | ☐ | |
| تحرير EIP | | ☐ | |
| حذف EBS المتبقي | | ☐ | |
| تحقق Cost Explorer | | ☐ | |

الاحتفاظ بالكود والوثائق **لا يكلّف** — لا تحذف مجلد المشروع.