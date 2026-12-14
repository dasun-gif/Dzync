#!/bin/bash
# Builds dist/DZync-<version>-<arch>.dmg on a Mac. Used by GitHub Actions, also works locally.
set -euo pipefail
cd "$(dirname "$0")/.."
ARCH="${TARGET_ARCH:-$(uname -m)}"     # arm64 or x86_64 (can cross-build on an Intel Mac)
FF_ARCH=$([ "$ARCH" = "arm64" ] && echo arm64 || echo amd64)
echo "Building for $ARCH on $(uname -m)"
VERSION="$(python3 -c 'import re;print(re.search(r"\"(.+)\"",open("dzync/__init__.py").read()).group(1))')"

echo "== ffmpeg / ffprobe ($FF_ARCH)"
rm -rf build/ffbin && mkdir -p build/ffbin
for tool in ffmpeg; do
  curl -fsSL --retry 3 -o "build/$tool.zip" \
    "https://ffmpeg.martin-riedl.de/redirect/latest/macos/$FF_ARCH/release/$tool.zip"
  rm -rf "build/unz_$tool" && unzip -o -q "build/$tool.zip" -d "build/unz_$tool"
  find "build/unz_$tool" -name "$tool" -type f -exec mv {} build/ffbin/ \;
done
chmod +x build/ffbin/ffmpeg
lipo -archs build/ffbin/ffmpeg

echo "== icon"
ICONSET=build/DZync.iconset && rm -rf "$ICONSET" && mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) assets/icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o build/DZync.icns

echo "== app"
pyinstaller --noconfirm --clean --windowed --name DZync \
  --icon build/DZync.icns \
  --osx-bundle-identifier com.dasunprabhashwara.dzync \
  --target-arch "$ARCH" \
  --add-binary "build/ffbin/ffmpeg:." \
  --add-data "assets/icon.png:assets" \
  --exclude-module tkinter --exclude-module scipy --exclude-module PIL --exclude-module matplotlib \
  --exclude-module PySide6.QtNetwork --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick \
  --exclude-module PySide6.QtPdf --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtMultimedia \
  --exclude-module PySide6.QtOpenGL --exclude-module PySide6.QtOpenGLWidgets --exclude-module PySide6.QtDBus \
  app.py
echo "== trim unused Qt files"
APP=dist/DZync.app
find "$APP" -type d -path "*PySide6/Qt/translations" -prune -exec rm -rf {} + || true
for PLUG in $(find "$APP" -type d -path "*PySide6/Qt/plugins" ! -type l); do
  for d in "$PLUG"/*; do
    case "$(basename "$d")" in platforms|styles|imageformats|iconengines) ;; *) rm -rf "$d" ;; esac
  done
  find "$PLUG/imageformats" -type f ! -name "*qsvg*" -delete 2>/dev/null || true
  find "$PLUG/platforms" -type f ! -name "*cocoa*" -delete 2>/dev/null || true
done
find "$APP" -name "*.pyi" -delete || true
echo "== size report"
du -sh "$APP"
du -sh "$APP"/Contents/Frameworks/* 2>/dev/null | sort -hr | head -12

/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" dist/DZync.app/Contents/Info.plist
/usr/libexec/PlistBuddy -c "Add :NSHumanReadableCopyright string 'DZync by Dasun Prabhashwara'" dist/DZync.app/Contents/Info.plist || true
/usr/libexec/PlistBuddy -c "Add :NSRequiresAquaSystemAppearance bool false" dist/DZync.app/Contents/Info.plist || true
/usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string 14.0" dist/DZync.app/Contents/Info.plist || \
  /usr/libexec/PlistBuddy -c "Set :LSMinimumSystemVersion 14.0" dist/DZync.app/Contents/Info.plist
codesign --force --deep --sign - dist/DZync.app
codesign --verify --deep dist/DZync.app && echo "ad-hoc signed"

echo "== check architecture"
FF=$(find dist/DZync.app -name ffmpeg -type f | head -1)
lipo -archs "$FF"
lipo -archs dist/DZync.app/Contents/MacOS/DZync
lipo -archs dist/DZync.app/Contents/MacOS/DZync | grep -qw "$ARCH"
if [ "$ARCH" = "$(uname -m)" ]; then "$FF" -hide_banner -version | head -1; fi

echo "== dmg"
STAGE=build/dmg && rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -R dist/DZync.app "$STAGE/"
ln -s /Applications "$STAGE/Applications"
DMG="dist/DZync-$VERSION-$ARCH.dmg"
rm -f "$DMG"
for i in 1 2 3 4 5; do
  hdiutil create -volname "DZync $VERSION" -srcfolder "$STAGE" -ov -format ULMO "$DMG" && break
  echo "hdiutil busy, retrying ($i)…"; sleep 5
done
ls -lh "$DMG"
