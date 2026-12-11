#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BUILD_DIR="$SCRIPT_DIR/build"
APP_NAME="远窗"
APP_BUNDLE="$BUILD_DIR/${APP_NAME}.app"
INSTALL_PATH="/Applications/${APP_NAME}.app"
BUNDLE_ID="local.anzhuo.desktop"
VERSION="1.0.0"

INSTALL=1
LAUNCH=0
for arg in "$@"; do
  case "$arg" in
    --no-install) INSTALL=0 ;;
    --launch) LAUNCH=1 ;;
  esac
done

echo "==> 准备构建目录: $BUILD_DIR"
rm -rf "$BUILD_DIR"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"

echo "==> 编译原生 Swift 主程序 (arm64)..."
swiftc \
  -O \
  -target arm64-apple-macos13.0 \
  -framework AppKit \
  -framework WebKit \
  -framework Carbon \
  -framework UserNotifications \
  -framework UniformTypeIdentifiers \
  "$SCRIPT_DIR/Sources/AppConfig.swift" \
  "$SCRIPT_DIR/Sources/HotKeyManager.swift" \
  "$SCRIPT_DIR/Sources/NotificationManager.swift" \
  "$SCRIPT_DIR/Sources/WebBridge.swift" \
  "$SCRIPT_DIR/Sources/StatusBarController.swift" \
  "$SCRIPT_DIR/Sources/MainWindowController.swift" \
  "$SCRIPT_DIR/Sources/AppDelegate.swift" \
  "$SCRIPT_DIR/Sources/main.swift" \
  -o "$APP_BUNDLE/Contents/MacOS/RemoteWindow"

# 生成 macOS 标准 Squircle 应用图标 (.icns)
ICON_SRC=""
for candidate in \
  "$REPO_DIR/src/anzhuo/static/icon-512.png" \
  "$REPO_DIR/src/anzhuo/static/icon-512.png"; do
  if [[ -f "$candidate" ]]; then
    ICON_SRC="$candidate"
    break
  fi
done

if [[ -n "$ICON_SRC" ]]; then
  echo "==> 生成 macOS 应用图标 (AppIcon.icns)..."
  ICON_1024="$BUILD_DIR/icon-1024.png"
  ICONSET="$BUILD_DIR/AppIcon.iconset"
  mkdir -p "$ICONSET"
  swift "$SCRIPT_DIR/make_icon.swift" "$ICON_SRC" "$ICON_1024"
  for sz in 16 32 128 256 512; do
    sips -z "$sz" "$sz" "$ICON_1024" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null
    sz2=$((sz * 2))
    sips -z "$sz2" "$sz2" "$ICON_1024" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET" -o "$APP_BUNDLE/Contents/Resources/AppIcon.icns"
fi

echo "==> 写入 Info.plist..."
cat > "$APP_BUNDLE/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>zh_CN</string>
  <key>CFBundleDisplayName</key>
  <string>${APP_NAME}</string>
  <key>CFBundleExecutable</key>
  <string>RemoteWindow</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>${BUNDLE_ID}</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>${APP_NAME}</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>${VERSION}</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSMicrophoneUsageDescription</key>
  <string>远窗需要访问麦克风以支持语音输入。</string>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
</dict>
</plist>
EOF

echo "==> 执行本机 Ad-hoc 签名（无 7 天限制）..."
codesign --force --deep --sign - --identifier "$BUNDLE_ID" "$APP_BUNDLE"

if [[ "$INSTALL" -eq 1 ]]; then
  echo "==> 安装到 $INSTALL_PATH ..."
  # 若旧实例正在运行，优雅退出后再替换
  if pgrep -x "RemoteWindow" >/dev/null 2>&1; then
    osascript -e 'tell application "远窗" to quit' >/dev/null 2>&1 || true
    sleep 0.6
  fi
  rm -rf "$INSTALL_PATH"
  ditto "$APP_BUNDLE" "$INSTALL_PATH"
  codesign --verify --deep --strict "$INSTALL_PATH"
  echo "==> 安装完成: $INSTALL_PATH"
fi

if [[ "$LAUNCH" -eq 1 ]]; then
  TARGET="$APP_BUNDLE"
  [[ "$INSTALL" -eq 1 ]] && TARGET="$INSTALL_PATH"
  echo "==> 启动远窗..."
  open "$TARGET"
fi
