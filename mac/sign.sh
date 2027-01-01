#!/bin/sh
# Sign the .app with a 'persistent' self-signed certificate.
#
# Why ad-hoc (-sign -) does not work:
# ad-hoc signature's designated requirement is cdhash H"...", which changes on every rebuild.
# macOS TCC (Full Disk Access) matches grants by DR, so every update invalidates the user's grant,
# showing up as 'RootSSH is clearly checked in Privacy settings, yet it still reports Operation not permitted'.
# With certificate signing, the DR becomes identifier "com.yg.teslarootssh" and certificate root = H"...", 
# and as long as the certificate does not change, updates across versions reuse the same grant.
#
# The certificate private key is persisted in ~/Library/Application Support/TeslaRootSSH/signing/, 
# generated only once, then reused.
#
# Usage: ./sign.sh /path/to/App.app
set -e
APP="${1:?Usage: sign.sh App.app}"

CERT_CN="Tesla RootSSH Local Signing"
SIGN_DIR="$HOME/Library/Application Support/TeslaRootSSH/signing"
KEYCHAIN="$SIGN_DIR/sign.keychain"
KCPASS="tesla-rootssh-signing"
P12="$SIGN_DIR/sign.p12"

mkdir -p "$SIGN_DIR"

# 1) Generate the certificate only on first run (private key and certificate stay in SIGN_DIR, never rebuilt)
if [ ! -f "$P12" ]; then
    echo "  · Generating the signing certificate for the first time (only once)..."
    cat > "$SIGN_DIR/req.cnf" <<EOF
[req]
distinguished_name=dn
x509_extensions=v3
prompt=no
[dn]
CN=$CERT_CN
O=Tesla RootSSH
C=US
[v3]
basicConstraints=critical,CA:false
keyUsage=critical,digitalSignature
extendedKeyUsage=critical,codeSigning
EOF
    openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
        -keyout "$SIGN_DIR/key.pem" -out "$SIGN_DIR/cert.pem" \
        -config "$SIGN_DIR/req.cnf" 2>/dev/null
    /usr/bin/openssl pkcs12 -export -inkey "$SIGN_DIR/key.pem" -in "$SIGN_DIR/cert.pem" \
        -out "$P12" -passout pass:"$KCPASS" -name "$CERT_CN" 2>/dev/null
    chmod 600 "$SIGN_DIR/key.pem" "$P12"
else
    echo "  · Reusing the existing signing certificate"
fi

# 2) Temporary keychain (rebuilt each time, but importing the same certificate)
security delete-keychain "$KEYCHAIN" 2>/dev/null || true
security create-keychain -p "$KCPASS" "$KEYCHAIN"
security set-keychain-settings -lut 21600 "$KEYCHAIN"
security unlock-keychain -p "$KCPASS" "$KEYCHAIN"
security import "$P12" -k "$KEYCHAIN" -P "$KCPASS" \
    -T /usr/bin/codesign -T /usr/bin/security >/dev/null 2>&1
security set-key-partition-list -S apple-tool:,apple:,codesign: \
    -s -k "$KCPASS" "$KEYCHAIN" >/dev/null 2>&1

# 3) codesign must be able to find the private key in the search list
ORIG=$(security list-keychains -d user | tr -d ' "')
security list-keychains -d user -s "$KEYCHAIN" $ORIG

# 4) Sign (--deep also signs nested content)
codesign --force --deep --sign "$CERT_CN" --timestamp=none "$APP"

# 5) Restore the search list
security list-keychains -d user -s $ORIG
