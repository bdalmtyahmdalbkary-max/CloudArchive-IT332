# CloudArchive — AWS Deployment Guide

> **Status of this document.** This procedure was written from the code and the
> AWS documentation, but it was **not executed** in this environment: no AWS
> account or credentials were available, and Docker was not installed. Treat the
> commands as the plan, and mark the outcome of each step yourself when you run
> them. Do not report these steps as verified until you have.

---

## 0. Prerequisites

| Item | Requirement |
|---|---|
| AWS CLI | v2, configured (`aws sts get-caller-identity` must work) |
| Permissions | Create S3 bucket, IAM role/policy, EC2 instance, security group |
| Region | Pick one and use it consistently (examples use `us-east-1`) |
| Local tools | `git`, optional Docker for building the image on the instance |

Set once:

```bash
export AWS_REGION=us-east-1
export BUCKET=cloudarchive-it332-$(date +%s)   # globally unique
echo "$BUCKET"
```

---

## 1. Create the bucket

```bash
aws s3api create-bucket --bucket "$BUCKET" --region "$AWS_REGION"
```

In `us-east-1` no `LocationConstraint` is needed. For other regions add
`--create-bucket-configuration LocationConstraint="$AWS_REGION"`.

Block all public access (this is the default for new buckets, but be explicit):

```bash
aws s3api put-public-access-block --bucket "$BUCKET" \
  --public-access-block-configuration \
  "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"
```

Enable default encryption:

```bash
aws s3api put-bucket-encryption --bucket "$BUCKET" \
  --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
```

**Verify**: `aws s3api head-bucket --bucket "$BUCKET"` returns nothing and exits 0.

---

## 2. Create the IAM role

### 2.1 Trust policy for EC2

Save as `iam/ec2-trust-policy.json` (do not commit it if your course forbids it):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {"Service": "ec2.amazonaws.com"},
      "Action": "sts:AssumeRole"
    }
  ]
}
```

```bash
aws iam create-role \
  --role-name CloudArchiveEC2Role \
  --assume-role-policy-document file://iam/ec2-trust-policy.json
```

### 2.2 Least-privilege S3 policy

```bash
./iam/render-policy.sh "$BUCKET"      # writes iam/rendered-policy.json

aws iam put-role-policy \
  --role-name CloudArchiveEC2Role \
  --policy-name CloudArchiveS3LeastPrivilege \
  --policy-document file://iam/rendered-policy.json
```

The policy grants only:

* `s3:ListBucket`, `s3:GetBucketLocation` on `arn:aws:s3:::<bucket>`;
* `s3:PutObject`, `s3:GetObject`, `s3:DeleteObject`,
  `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts` on
  `arn:aws:s3:::<bucket>/documents/*` and `arn:aws:s3:::<bucket>/meta/*`;
* explicit denial of any `s3:*` over non-TLS connections.

It grants nothing on any other bucket and contains no `s3:*` allow.

### 2.3 Instance profile

An EC2 instance cannot take a role directly; it needs a profile.

```bash
aws iam create-instance-profile --instance-profile-name CloudArchiveInstanceProfile
aws iam add-role-to-instance-profile \
  --instance-profile-name CloudArchiveInstanceProfile \
  --role-name CloudArchiveEC2Role
```

**Prove there are no static keys**: the project code never passes credentials to
boto3. Check with

```bash
grep -rn "aws_access_key_id\|aws_secret_access_key" app/ || echo "no static keys in app/"
```

---

## 3. Launch the instance

### 3.1 Security group

```bash
SG=$(aws ec2 create-security-group \
  --group-name cloudarchive-sg \
  --description "CloudArchive web + node ports" \
  --query 'GroupId' --output text)

# Replace with YOUR public address, never 0.0.0.0/0 for the node ports.
MY_IP=$(curl -s https://checkip.amazonaws.com)/32

aws ec2 authorize-security-group-ingress --group-id "$SG" \
  --ip-permissions \
  "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$MY_IP}]" \
  "IpProtocol=tcp,FromPort=80,ToPort=80,IpRanges=[{CidrIp=$MY_IP}]" \
  "IpProtocol=tcp,FromPort=8000,ToPort=8001,IpRanges=[{CidrIp=$MY_IP}]"
```

`/internal/*` is protected by the token and by Nginx, but exposing only 80 to the
internet and reaching 8000/8001 through an SSH tunnel is safer.

### 3.2 Instance

```bash
aws ec2 run-instances \
  --image-id ami-0abcdef1234567890 \
  --instance-type t3.small \
  --iam-instance-profile Name=CloudArchiveInstanceProfile \
  --security-group-ids "$SG" \
  --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=cloudarchive-node}]' \
  --block-device-mappings 'DeviceName=/dev/xvda,Ebs={VolumeSize=20,VolumeType=gp3}' \
  --query 'Instances[0].InstanceId' --output text
```

`t3.small` (2 vCPU, 2 GB) is enough for two Flask containers plus Nginx. The
`Name` tag containing `cloudarchive` is required by `scripts/cleanup.sh`, which
refuses to terminate an instance without it.

**Verify**:

```bash
aws ec2 describe-instances --instance-ids <id> \
  --query 'Reservations[0].Instances[0].{State:State.Name,IAM:NetworkInterfaces[0].Association.PublicIp}' \
  --output table
```

---

## 4. Install Docker on the instance

```bash
ssh -i <key>.pem ec2-user@<public-ip>

sudo dnf install -y docker git    # Amazon Linux 2023
sudo systemctl enable --now docker
sudo usermod -aG docker ec2-user

# Compose plugin
sudo mkdir -p /usr/libexec/docker/cli-plugins
sudo curl -SL https://github.com/docker/compose/releases/latest/download/docker-compose-linux-x86_64 \
  -o /usr/libexec/docker/cli-plugins/docker-compose
sudo chmod +x /usr/libexec/docker/cli-plugins/docker-compose

docker version && docker compose version
```

Log out and back in for the group change to apply.

---

## 5. Deploy

```bash
git clone <your-repo> CloudArchive && cd CloudArchive

cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # copy the output
nano .env
```

`.env` on the instance:

```dotenv
ENVIRONMENT=production
AWS_REGION=us-east-1
S3_BUCKET=cloudarchive-it332-1234567890
INTERNAL_TOKEN=<the 64-character value you just generated>
```

**Do not add AWS keys.** The instance profile supplies them. If you add
`AWS_ACCESS_KEY_ID` here you have defeated the entire point of the exercise.

```bash
docker compose up -d --build
docker compose ps
docker compose logs --tail=40 node1
```

**Verify the role is really being used**:

```bash
curl -s localhost:8000/api/ready | python3 -m json.tool
```

Expected:

```json
{"status": "ready", "storage": {"connected": true, "credential_source": "instance-role"}}
```

`credential_source: instance-role` is the proof that boto3 obtained temporary
credentials from the instance profile through IMDSv2 rather than from a key file.

Then check consensus:

```bash
curl -s localhost:8000/api/leader | python3 -m json.tool
curl -s localhost:8001/api/leader | python3 -m json.tool
```

Both must report the same `leader_id`. Node 2 (priority 20) should be the leader.

---

## 6. Enable the load balancer (bonus)

```bash
docker compose --profile bonus up -d
for i in 1 2 3 4 5 6; do
  curl -sI http://localhost/api/health | grep -i x-served-by
done
```

Expected: alternating `X-Served-By: 1` and `X-Served-By: 2`.

Prove `/internal/` is unreachable through the proxy:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://localhost/internal/heartbeat
# must print 403
```

---

## 7. Prove S3 storage end to end

```bash
# 1. Upload — official route (200 on success, 400 on rejection)
curl -s -o /dev/null -w "%{http_code}\n" -F "file=@README.md" \
  http://localhost:8000/upload
# must print 200; the JSON body carries file_id, s3_key and a presigned url

# 1b. The application route, which keeps the richer metadata and 201
DOC=$(curl -s -F "file=@README.md" -F "name=Deployment proof" \
  -F "category=Reports" http://localhost:8000/api/upload)
echo "$DOC" | python3 -m json.tool

# 2. Take the id and ask the OTHER node for it
ID=$(echo "$DOC" | python3 -c "import sys,json; print(json.load(sys.stdin)['document']['id'])")
curl -s http://localhost:8001/api/documents/$ID | python3 -m json.tool
# must return the same document: the archive is shared through S3, not memory

# 3. Independent existence proof
curl -s -H "X-Admin-Token: $ADMIN_TOKEN" \
  http://localhost:8001/api/admin/check/$ID | python3 -m json.tool
# must show size_matches: true

# 4. Confirm it exists in the bucket, outside the application
aws s3 ls "s3://$BUCKET/documents/$ID/"
```

Step 2 is the single most convincing demonstration in this project: a document
uploaded through node 1 is immediately readable through node 2.

---

## 8. Prove failover on EC2

```bash
# Kill the leader's container (assume node2 leads)
docker kill cloudarchive-node2

# Watch node1 take over
watch -n1 'curl -s localhost:8000/api/leader | python3 -m json.tool'

# Bring it back
docker compose up -d node2
```

Expect: `is_local_node: true` on node 1 within roughly
`FAILURE_TIMEOUT + one election`, the `term` incremented, and after restart node 2
resuming leadership at a **higher** term (because it has the higher priority).

---

## 9. Operational checks

| Check | Command | Expected |
|---|---|---|
| Container health | `docker compose ps` | both `healthy` |
| Liveness | `curl -s localhost:8000/api/health` | `status: ok` |
| Readiness | `curl -s localhost:8000/api/ready` | `connected: true` |
| Consensus | compare `/api/leader` on both ports | same `leader_id` |
| Log volume | `docker compose logs --tail=100 node1` | no repeated heartbeat failures |
| Disk | `df -h` | room for the Docker layer |

---

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Container exits immediately, log says `Refusing to start in production` | Placeholder `INTERNAL_TOKEN`, bad bucket name, or missing peer priority | Fix `.env`; the message names the exact field |
| `/api/ready` → `no_credentials` | Instance profile not attached, or IMDS blocked | Attach the profile; confirm `curl -H "X-aws-ec2-metadata-token: ..." http://169.254.169.254/latest/meta-data/iam/security-credentials/` |
| `/api/ready` → `access_denied` | Policy not attached, or bucket name mismatch | Re-run `iam/render-policy.sh` and `put-role-policy` |
| `/api/ready` → `bucket_missing` | Bucket in another region, or typo | Check `S3_BUCKET` and `AWS_REGION` |
| Upload 503 `connectivity` | No NAT/route to S3 | Use a private-endpoint or a public subnet with an IGW |
| Both nodes claim to be leader indefinitely | `PEER_PRIORITIES` missing | Set it; the app logs a config warning and refuses to start in production |
| OCR of `X-Served-By` always the same | Nginx not started, or only one node healthy | `docker compose --profile bonus up -d`, check `docker compose ps` |
| 413 from Nginx instead of JSON | `client_max_body_size` too small | It is already `26m`; do not lower it below the app's limit |

---

## 11. Multi-node extension (optional, fixes split-brain)

Two nodes cannot form a quorum. To eliminate the split-brain window described in
`docs/ARCHITECTURE.md`, add a third node:

```yaml
  node3:
    build: .
    environment:
      NODE_ID: "3"
      NODE_PRIORITY: "30"
      PEERS: "http://node1:5000,http://node2:5000"
      PEER_PRIORITIES: "http://node1:5000=10,http://node2:5000=20"
```

and extend `PEERS`/`PEER_PRIORITIES` on nodes 1 and 2 with `http://node3:5000=30`.
The Bully implementation already iterates an arbitrary peer list; the comparison
and announcement logic does not assume exactly two nodes.

A full majority-quorum protocol (Raft) would replace `bully.py` and is outside
this assignment's scope.

---

## 12. Teardown

```bash
./scripts/cleanup.sh --dry-run   # review first
./scripts/cleanup.sh
```

It prints the active AWS identity, refuses unknown instances, requires the bucket
name to be re-typed, purges object versions (otherwise the bucket cannot be
deleted), and demands the literal word `yes` before each destructive action.

---

## 13. What remains unverified

Record these honestly in your report:

- [ ] `docker build` completed on the instance
- [ ] `docker compose up` started both nodes healthy
- [ ] `/api/ready` reported `credential_source: instance-role`
- [ ] An upload succeeded against the real bucket
- [ ] The document was readable through the other node
- [ ] Nginx alternated between nodes
- [ ] `docker kill` produced a real failover on EC2