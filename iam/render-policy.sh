#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Render the least-privilege S3 policy for a concrete bucket name.
#
#   ./iam/render-policy.sh my-unique-bucket-name
#
# Produces ./iam/rendered-policy.json (git-ignored) and prints the AWS CLI
# command that attaches it to an EC2 instance role.
# ---------------------------------------------------------------------------
set -euo pipefail

BUCKET="${1:-}"
TEMPLATE="$(dirname "$0")/ec2-s3-least-privilege.json"
OUTPUT="$(dirname "$0")/rendered-policy.json"

if [[ -z "$BUCKET" ]]; then
  echo "usage: $0 <bucket-name>" >&2
  exit 2
fi

if [[ ! "$BUCKET" =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]]; then
  echo "error: '$BUCKET' is not a valid S3 bucket name" >&2
  exit 2
fi

if [[ ! -f "$TEMPLATE" ]]; then
  echo "error: template not found: $TEMPLATE" >&2
  exit 2
fi

# Replace every occurrence of the placeholder in one pass.
sed "s/BUCKET_NAME_PLACEHOLDER/${BUCKET}/g" "$TEMPLATE" > "$OUTPUT"

REMAINING=$(grep -c "BUCKET_NAME_PLACEHOLDER" "$OUTPUT" 2>/dev/null || true)
if [[ "${REMAINING:-0}" != "0" ]]; then
  echo "error: placeholder left in output ($REMAINING occurrences)" >&2
  exit 1
fi

echo "Wrote $OUTPUT"
echo
echo "Next steps (run from a machine with AWS CLI credentials):"
echo "  1. Create the bucket (block public access is the default):"
echo "       aws s3api create-bucket --bucket ${BUCKET} --region us-east-1"
echo "  2. Apply the policy to the instance role:"
echo "       aws iam put-role-policy \\"
echo "         --role-name CloudArchiveEC2Role \\"
echo "         --policy-name CloudArchiveS3LeastPrivilege \\"
echo "         --policy-document file://${OUTPUT}"
echo "  3. Attach the role to the instance at launch (no access keys anywhere)."
echo
echo "This script does NOT create or modify any AWS resource."