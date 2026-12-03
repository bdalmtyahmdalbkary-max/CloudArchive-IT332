#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# CloudArchive teardown.
#
#   ./scripts/cleanup.sh            # interactive, every destructive step asked
#   ./scripts/cleanup.sh --dry-run  # print what would happen, change nothing
#
# This script DELETES AWS resources. It therefore:
#   * verifies which AWS identity is active and prints it before touching anything;
#   * only accepts instance ids in the i-xxxxxxxx format and requires the instance
#     to carry the Name tag "cloudarchive";
#   * requires the bucket name to be re-typed by hand;
#   * empties versioned objects (a plain "aws s3 rm" leaves delete markers);
#   * requires the literal word "yes" for the final confirmation.
#
# It never runs automatically, never targets a resource by wildcard, and refuses
# to continue when the identity cannot be determined.
# ---------------------------------------------------------------------------
set -euo pipefail

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

STACK_TAG="cloudarchive"

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

run() {
  if [[ "$DRY_RUN" == "1" ]]; then
    say "  [dry-run] would run: $*"
  else
    say "  running: $*"
    "$@"
  fi
}

say "CloudArchive cleanup"
say "===================="
say

command -v aws >/dev/null 2>&1 || die "AWS CLI is not installed; nothing was changed."

# --- 1. Identity -----------------------------------------------------------
say "1. Active AWS identity"
if ! IDENTITY_JSON="$(aws sts get-caller-identity --output json 2>/dev/null)"; then
  die "cannot determine the AWS identity (no credentials or no network); refusing to continue."
fi
ACCOUNT="$(printf '%s' "$IDENTITY_JSON" | sed -n 's/.*"Account": *"\([^"]*\)".*/\1/p')"
ARN="$(printf '%s' "$IDENTITY_JSON" | sed -n 's/.*"Arn": *"\([^"]*\)".*/\1/p')"
say "   account : ${ACCOUNT:-unknown}"
say "   identity: ${ARN:-unknown}"
say

if [[ "$DRY_RUN" == "1" ]]; then
  say "Dry run: no resource will be modified."
fi

# --- 2. Containers ---------------------------------------------------------
say "2. Local containers"
if command -v docker >/dev/null 2>&1; then
  run docker compose down --remove-orphans || true
else
  say "   docker not installed - skipped"
fi
say

# --- 3. EC2 instance -------------------------------------------------------
say "3. EC2 instance"
read -r -p "   Instance id to terminate (i-...), or empty to skip: " INSTANCE_ID
if [[ -n "$INSTANCE_ID" ]]; then
  [[ "$INSTANCE_ID" =~ ^i-[0-9a-f]{8,17}$ ]] || die "'$INSTANCE_ID' is not a valid instance id."

  NAME_TAG="$(aws ec2 describe-instances \
      --instance-ids "$INSTANCE_ID" \
      --query 'Reservations[0].Instances[0].Tags[?Key==`Name`].Value | [0]' \
      --output text 2>/dev/null || true)"

  if [[ "$NAME_TAG" != *"$STACK_TAG"* ]]; then
    die "instance $INSTANCE_ID has Name tag '${NAME_TAG:-none}'; refusing to terminate it (expected a tag containing '$STACK_TAG')."
  fi

  read -r -p "   Terminate $INSTANCE_ID ($NAME_TAG)? type 'yes': " CONFIRM
  if [[ "$CONFIRM" == "yes" ]]; then
    run aws ec2 terminate-instances --instance-ids "$INSTANCE_ID"
  else
    say "   skipped"
  fi
else
  say "   skipped"
fi
say

# --- 4. S3 bucket ----------------------------------------------------------
say "4. S3 bucket"
read -r -p "   Bucket name to empty and delete, or empty to skip: " BUCKET
if [[ -n "$BUCKET" ]]; then
  read -r -p "   Re-type the bucket name to confirm deletion: " BUCKET_AGAIN
  [[ "$BUCKET" == "$BUCKET_AGAIN" ]] || die "bucket names did not match; nothing was deleted."

  VERSIONED="$(aws s3api get-bucket-versioning --bucket "$BUCKET" \
      --query 'Status' --output text 2>/dev/null || true)"

  if [[ "$VERSIONED" == "Enabled" ]]; then
    say "   versioning enabled: removing object versions and delete markers"
    if [[ "$DRY_RUN" == "1" ]]; then
      say "   [dry-run] would purge all versions"
    else
      python3 - "$BUCKET" <<'PY'
import sys, boto3
bucket = sys.argv[1]
client = boto3.client("s3")
paginator = client.get_paginator("list_object_versions")
deleted = 0
for page in paginator.paginate(Bucket=bucket):
    batch = [{"Key": item["Key"], "VersionId": item["VersionId"]}
             for item in page.get("Versions", []) + page.get("DeleteMarkers", [])]
    if batch:
        client.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})
        deleted += len(batch)
print(f"   removed {deleted} object version(s)")
PY
    fi
  else
    run aws s3 rm "s3://${BUCKET}" --recursive || true
  fi

  read -r -p "   Delete bucket $BUCKET? type 'yes': " CONFIRM_BUCKET
  if [[ "$CONFIRM_BUCKET" == "yes" ]]; then
    run aws s3api delete-bucket --bucket "$BUCKET"
  else
    say "   bucket kept (contents were still removed if you confirmed above)"
  fi
else
  say "   skipped"
fi
say

# --- 5. IAM ----------------------------------------------------------------
say "5. IAM role policy"
read -r -p "   Remove the inline policy from the instance role? type 'yes': " CONFIRM_IAM
if [[ "$CONFIRM_IAM" == "yes" ]]; then
  run aws iam delete-role-policy \
    --role-name CloudArchiveEC2Role \
    --policy-name CloudArchiveS3LeastPrivilege || true
  say "   The role itself is kept: other resources may still assume it."
  say "   Delete it manually with: aws iam delete-role --role-name CloudArchiveEC2Role"
else
  say "   skipped"
fi
say

# --- 6. Local state --------------------------------------------------------
say "6. Local files"
run rm -rf .pytest_cache __pycache__ iam/rendered-policy.json || true
say "   .env is kept on purpose: it holds no AWS keys, and you may want the settings."
say
say "Done. Review the AWS console for any resource this project did not create."