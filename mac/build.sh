#!/bin/sh
# Build RootSSH.app (compile SwiftUI + bundle scripts/dependencies + ad-hoc signing)
set -e
cd "$(dirname "$0")"
APP="app/RootSSH.app"
BIN="app/RootSSH/main.swift app/RootSSH/DiskWriter.swift"
SCRIPTS="$APP/Contents/Resources/scripts"

echo "[1/5] Compiling SwiftUI ..."
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
# Target macOS 13.0: the deployment target must not follow the local SDK (Xcode 26 in 2026 defaults to
# output with minos 26.0, and macOS 15 refuses to launch it outright). Also build arm64 + x86_64 as universal.
DEPLOY=13.0
SDK="$(xcrun --show-sdk-path)"
BIN_ARM="$(mktemp -u).arm64"
BIN_X86="$(mktemp -u).x86_64"
swiftc -swift-version 5 -parse-as-library -O \
    -target arm64-apple-macosx$DEPLOY -sdk "$SDK" \
    -framework SwiftUI -framework AppKit $BIN -o "$BIN_ARM"
swiftc -swift-version 5 -parse-as-library -O \
    -target x86_64-apple-macosx$DEPLOY -sdk "$SDK" \
    -framework SwiftUI -framework AppKit $BIN -o "$BIN_X86"
lipo -create "$BIN_ARM" "$BIN_X86" -output "$APP/Contents/MacOS/RootSSH"
rm -f "$BIN_ARM" "$BIN_X86"

echo "[2/5] Copying backend scripts ..."
mkdir -p "$SCRIPTS"
cp agent_server.py rev_ssh_server.py fixip.template.sh a.sh \
   usbdisk.py netinfo.py make_fixip.py make_usb.py car_config.py catalog.tsv \
   mcu_mod.py qtcarserver.py car_patch.py tesla_groups.py \
   sr_enhance.py lane_smooth_data.py eap_mod.py restore.py trs_state.py usb_mode_switch.py \
   lvm_usb.py sshkey.py atom30012_eap_rollback.sh "$SCRIPTS/"
cp -R lvm "$SCRIPTS/"

echo "[3/5] Installing runtime dependencies into _vendor ..."
if [ ! -x ".venv/bin/pip" ]; then
    echo "  · .venv not found, creating it with python3 -m venv ..."
    python3 -m venv .venv
fi
.venv/bin/pip install -q --target "$SCRIPTS/_vendor" asyncssh==2.21.1 capstone pyelftools
find "$SCRIPTS/_vendor" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true

echo "[4/5] Info.plist + icon ..."
cp app/RootSSH/Info.plist "$APP/Contents/Info.plist"
cp ../assets/mac-AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"

echo "[5/5] Signing (persistent certificate, so the TCC grant stays valid across versions)..."
if [ -f "./sign.sh" ]; then
    sh "./sign.sh" "$APP"
else
    echo "  ⚠️ sign.sh not found, falling back to ad-hoc signing (every rebuild invalidates the 'Full Disk Access' grant)"
    codesign --force --deep --sign - "$APP"
fi
codesign --verify --verbose=2 "$APP" 2>&1 | tail -2
echo "  · designated requirement:"
codesign -d -r- "$APP" 2>&1 | tail -1

echo "[✓] Build complete: $APP"
du -sh "$APP"
