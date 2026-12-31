#!/bin/bash
# Creates the bucket, queue and KMS keys Wavefront needs. Safe to run again:
# LocalStack runs it on every start. The pod is ready once it has finished.
set -euo pipefail

aws() { awslocal --region "$AWS_DEFAULT_REGION" "$@"; }

aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1 ||
  aws s3api create-bucket --bucket "$BUCKET" >/dev/null

aws sqs create-queue --queue-name "$QUEUE" >/dev/null

ensure_key() {
  local id="$1"
  shift
  aws kms describe-key --key-id "$id" >/dev/null 2>&1 || aws kms create-key "$@" >/dev/null
}

for id in "$FLOWARE_SIGNING_KEY_ID" "$CONSOLE_SIGNING_KEY_ID"; do
  ensure_key "$id" --key-usage SIGN_VERIFY --key-spec RSA_2048 \
    --tags "TagKey=_custom_id_,TagValue=$id"
done

# Fixed key material, so data encrypted before a lost volume stays readable.
ensure_key "$ENCRYPTION_KEY_ID" --key-usage ENCRYPT_DECRYPT \
  --tags "TagKey=_custom_id_,TagValue=$ENCRYPTION_KEY_ID" \
  "TagKey=_custom_key_material_,TagValue=$ENCRYPTION_KEY_MATERIAL"

touch /tmp/wavefront-ready
echo "Wavefront resources are ready"
