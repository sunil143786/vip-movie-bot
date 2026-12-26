#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
: "${SDK:?Android SDK missing}"
TOOLS="$SDK/build-tools/35.0.0"
PLATFORM="$SDK/platforms/android-35/android.jar"
test -x "$TOOLS/aapt2"
test -f "$PLATFORM"
BUILD="$(mktemp -d)"
trap 'rm -rf "$BUILD"' EXIT
mkdir -p "$BUILD/res/drawable" "$BUILD/classes" "$BUILD/dex"
cp jk_icon_192.png "$BUILD/res/drawable/jk_logo.png"
"$TOOLS/aapt2" compile --dir "$BUILD/res" -o "$BUILD/resources.zip"
"$TOOLS/aapt2" link -I "$PLATFORM" --manifest android_app/AndroidManifest.xml -o "$BUILD/base.apk" "$BUILD/resources.zip"
javac -source 8 -target 8 -encoding UTF-8 -bootclasspath "$PLATFORM" -d "$BUILD/classes" android_app/MainActivity.java
jar cf "$BUILD/classes.jar" -C "$BUILD/classes" .
"$TOOLS/d8" --lib "$PLATFORM" --min-api 23 --output "$BUILD/dex" "$BUILD/classes.jar"
cp "$BUILD/base.apk" "$BUILD/unsigned.apk"
(cd "$BUILD/dex" && zip -q "$BUILD/unsigned.apk" classes.dex)
"$TOOLS/zipalign" -f 4 "$BUILD/unsigned.apk" "$BUILD/aligned.apk"
# Optional reusable user-provided release key. Otherwise this is a one-time signing key.
if [[ -n "${JK_SIGNING_KEY_B64:-}" && -n "${JK_SIGNING_PASSWORD:-}" ]]; then
  printf '%s' "$JK_SIGNING_KEY_B64" | base64 --decode > "$BUILD/release.p12"
else
  export JK_SIGNING_PASSWORD="$(openssl rand -hex 24)"
  keytool -genkeypair -noprompt -storetype PKCS12 -keystore "$BUILD/release.p12" -alias jkcinema \
    -storepass "$JK_SIGNING_PASSWORD" -keypass "$JK_SIGNING_PASSWORD" \
    -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=JK Cinema Club"
fi
"$TOOLS/apksigner" sign --ks "$BUILD/release.p12" --ks-key-alias jkcinema \
  --ks-pass env:JK_SIGNING_PASSWORD --key-pass env:JK_SIGNING_PASSWORD \
  --out "$BUILD/signed.apk" "$BUILD/aligned.apk"
"$TOOLS/apksigner" verify --verbose "$BUILD/signed.apk"
"$TOOLS/aapt2" dump badging "$BUILD/signed.apk"
"$TOOLS/zipalign" -c 4 "$BUILD/signed.apk"
cp "$BUILD/signed.apk" android_app/JK-Cinema.apk
sha256sum android_app/JK-Cinema.apk
