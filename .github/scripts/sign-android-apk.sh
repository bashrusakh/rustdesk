#!/usr/bin/env bash
# Sign a built APK with the configured release identity, then verify before publishing.
set -euo pipefail
export LC_ALL=C
umask 077

input="${1:?input APK required}"
output="${2:?output APK required}"
test -f "$input"
test ! -e "$output"
: "${ANDROID_SIGNING_KEYSTORE_B64:?Android release keystore required}"
: "${ANDROID_SIGNING_STORE_PASSWORD:?Android release store password required}"
: "${ANDROID_SIGNING_KEY_ALIAS:?Android release key alias required}"
: "${ANDROID_SIGNING_KEY_PASSWORD:?Android release key password required}"

apksigner=$(find "${ANDROID_HOME:?}/build-tools" -type f -name apksigner | sort -V | tail -n 1)
test -x "$apksigner"
signing_dir=$(mktemp -d)
trap 'rm -rf -- "$signing_dir"' EXIT
keystore="$signing_dir/release.keystore"
printf '%s' "$ANDROID_SIGNING_KEYSTORE_B64" | base64 --decode > "$keystore"
test -s "$keystore"
unset ANDROID_SIGNING_KEYSTORE_B64

expected=$(keytool -exportcert -keystore "$keystore" \
  -alias "$ANDROID_SIGNING_KEY_ALIAS" -storepass:env ANDROID_SIGNING_STORE_PASSWORD \
  | sha256sum | cut -d' ' -f1)
[[ "$expected" =~ ^[0-9a-f]{64}$ ]]
"$apksigner" sign --ks "$keystore" --ks-key-alias "$ANDROID_SIGNING_KEY_ALIAS" \
  --ks-pass env:ANDROID_SIGNING_STORE_PASSWORD --key-pass env:ANDROID_SIGNING_KEY_PASSWORD \
  --out "$signing_dir/release.apk" "$input"
"$apksigner" verify --print-certs "$signing_dir/release.apk" > "$signing_dir/certificate.txt"
actual=$(awk '/certificate SHA-256 digest:/ {print tolower($NF)}' "$signing_dir/certificate.txt" | sort -u)
# Build-tools output differs across versions and may repeat the signer by scheme.
# Require one unique expected digest across every reported certificate.
[[ "$actual" == "$expected" ]] || {
  echo "::error::APK signing certificate mismatch (expected $expected)"
  cat "$signing_dir/certificate.txt"
  exit 1
}
unset ANDROID_SIGNING_STORE_PASSWORD ANDROID_SIGNING_KEY_ALIAS ANDROID_SIGNING_KEY_PASSWORD
mv -- "$signing_dir/release.apk" "$output"
echo "Verified release APK signer SHA-256: $actual"
