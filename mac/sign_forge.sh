#!/bin/sh
# Sign the .app with a self-signed code-signing certificate -- codesign shows a 'developer identity' (forged signature).
# Usage: ./sign_forge.sh /path/to/App.app
set -e
APP="${1:?Usage: sign_forge.sh App.app}"
CERT_CN="Apple Development: YG (9F2K3L7M8N)"
KEYCHAIN="/tmp/rs_sign.keychain"
KCPASS="rsforge2026"

# 1) Generate a self-signed code-signing certificate
cat > /tmp/rs_req.cnf <<EOF
[req]
distinguished_name=dn
x509_extensions=v3
prompt=no
[dn]
CN=$CERT_CN
O=YG
C=US
[v3]
basicConstraints=critical,CA:false
keyUsage=critical,digitalSignature
extendedKeyUsage=critical,codeSigning
EOF
openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
    -keyout /tmp/rs_key.pem -out /tmp/rs_cert.pem -config /tmp/rs_req.cnf 2>/dev/null
/usr/bin/openssl pkcs12 -export -inkey /tmp/rs_key.pem -in /tmp/rs_cert.pem \
    -out /tmp/rs_id.p12 -passout pass:"$KCPASS" -name "$CERT_CN" 2>/dev/null

# 2) Import into a temporary keychain
security delete-keychain "$KEYCHAIN" 2>/dev/null || true
security create-keychain -p "$KCPASS" "$KEYCHAIN"
security set-keychain-settings -lut 21600 "$KEYCHAIN"
security unlock-keychain -p "$KCPASS" "$KEYCHAIN"
security import /tmp/rs_id.p12 -k "$KEYCHAIN" -P "$KCPASS" \
    -T /usr/bin/codesign -T /usr/bin/security >/dev/null 2>&1
security set-key-partition-list -S apple-tool:,apple:,codesign: \
    -s -k "$KCPASS" "$KEYCHAIN" >/dev/null 2>&1

# 3) Temporarily add the keychain to the search list (otherwise codesign cannot get the private key)
ORIG=$(security list-keychains -d user | tr -d ' "')
security list-keychains -d user -s "$KEYCHAIN" $ORIG

# 4) Sign
codesign --force --deep --sign "$CERT_CN" --timestamp=none "$APP"

# 5) Restore the search list
security list-keychains -d user -s $ORIG

echo "--- Signing result ---"
codesign -dvv "$APP" 2>&1 | grep -E "Authority|Signature|Identifier|TeamIdentifier|Format"
