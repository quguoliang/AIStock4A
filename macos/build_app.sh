#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SRC_DIR="$SCRIPT_DIR/AIStock4A"
BUILD_DIR="$SCRIPT_DIR/build"
APP_NAME="AIStock4A.app"
APP_BUNDLE="$BUILD_DIR/$APP_NAME"
INSTALL_PATH="/Applications/$APP_NAME"

DO_INSTALL=1
for arg in "$@"; do
  case "$arg" in
    --no-install) DO_INSTALL=0 ;;
    --install) DO_INSTALL=1 ;;
    *) echo "Unknown argument: $arg" >&2; exit 2 ;;
  esac
done

ARCH="$(uname -m)"
if [ "$ARCH" != "arm64" ] && [ "$ARCH" != "x86_64" ]; then
  echo "Unsupported architecture: $ARCH" >&2
  exit 1
fi

echo "[1/4] Preparing bundle directory..."
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"

echo "[2/4] Generating AppIcon.icns..."
CACHE_DIR="${TMPDIR:-/tmp}/aistock4a-swift-cache"
mkdir -p "$CACHE_DIR"
export CLANG_MODULE_CACHE_PATH="$CACHE_DIR"
export SWIFT_MODULECACHE_PATH="$CACHE_DIR"
ICON_OUT="$APP_BUNDLE/Contents/Resources/AppIcon.icns"
swift -module-cache-path "$CACHE_DIR" - "$ICON_OUT" <<'SWIFT'
import Cocoa

let outPath = CommandLine.arguments[1]
let entries: [(String, Int)] = [
    ("icp4", 16),
    ("icp5", 32),
    ("ic11", 32),
    ("icp6", 64),
    ("ic12", 64),
    ("ic07", 128),
    ("ic08", 256),
    ("ic13", 256),
    ("ic09", 512),
    ("ic14", 512),
    ("ic10", 1024),
]

var pngCache: [Int: Data] = [:]

func renderPNG(px: Int) -> Data? {
    if let cached = pngCache[px] { return cached }
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: px,
        pixelsHigh: px,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .calibratedRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else { return nil }
    rep.size = NSSize(width: px, height: px)

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)

    let s = CGFloat(px)
    let inset = s * 0.097
    let rect = NSRect(x: inset, y: inset, width: s - inset * 2, height: s - inset * 2)
    let radius = rect.width * 0.2237
    let bgPath = NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)

    let grad = NSGradient(
        starting: NSColor(calibratedRed: 0.075, green: 0.098, blue: 0.148, alpha: 1.0),
        ending: NSColor(calibratedRed: 0.135, green: 0.172, blue: 0.245, alpha: 1.0)
    )
    grad?.draw(in: bgPath, angle: 115)

    NSColor.white.withAlphaComponent(0.12).setStroke()
    bgPath.lineWidth = max(1, s * 0.012)
    bgPath.stroke()

    // Subtle horizontal reference grid
    let grid = NSBezierPath()
    grid.move(to: NSPoint(x: s * 0.23, y: s * 0.36))
    grid.line(to: NSPoint(x: s * 0.77, y: s * 0.36))
    grid.move(to: NSPoint(x: s * 0.23, y: s * 0.57))
    grid.line(to: NSPoint(x: s * 0.77, y: s * 0.57))
    NSColor.white.withAlphaComponent(0.065).setStroke()
    grid.lineWidth = max(0.8, s * 0.008)
    grid.stroke()

    // Soft glow behind the chart polyline
    let glow = NSBezierPath()
    glow.move(to: NSPoint(x: s * 0.25, y: s * 0.36))
    glow.line(to: NSPoint(x: s * 0.42, y: s * 0.57))
    glow.line(to: NSPoint(x: s * 0.56, y: s * 0.46))
    glow.line(to: NSPoint(x: s * 0.76, y: s * 0.68))
    glow.lineWidth = max(2, s * 0.105)
    glow.lineCapStyle = .round
    glow.lineJoinStyle = .round
    NSColor(calibratedRed: 0.94, green: 0.27, blue: 0.27, alpha: 0.22).setStroke()
    glow.stroke()

    // Main rising line (matches frontend favicon)
    let line = NSBezierPath()
    line.move(to: NSPoint(x: s * 0.25, y: s * 0.36))
    line.line(to: NSPoint(x: s * 0.42, y: s * 0.57))
    line.line(to: NSPoint(x: s * 0.56, y: s * 0.46))
    line.line(to: NSPoint(x: s * 0.76, y: s * 0.68))
    line.lineWidth = max(1.5, s * 0.062)
    line.lineCapStyle = .round
    line.lineJoinStyle = .round
    NSColor(calibratedRed: 0.96, green: 0.31, blue: 0.29, alpha: 1.0).setStroke()
    line.stroke()

    // Crisp terminal dot
    let dotR = max(1.0, s * 0.036)
    let dot = NSBezierPath(ovalIn: NSRect(x: s * 0.76 - dotR, y: s * 0.68 - dotR, width: dotR * 2, height: dotR * 2))
    NSColor(calibratedRed: 1.0, green: 0.80, blue: 0.77, alpha: 1.0).setFill()
    dot.fill()

    NSGraphicsContext.restoreGraphicsState()

    guard let png = rep.representation(using: .png, properties: [:]) else { return nil }
    pngCache[px] = png
    return png
}

var body = Data()
for (fourCC, px) in entries {
    guard let png = renderPNG(px: px), let tag = fourCC.data(using: .ascii), tag.count == 4 else { continue }
    var chunkLen = UInt32(8 + png.count).bigEndian
    body.append(tag)
    withUnsafeBytes(of: &chunkLen) { body.append(contentsOf: $0) }
    body.append(png)
}

var icns = Data("icns".utf8)
var totalLen = UInt32(8 + body.count).bigEndian
withUnsafeBytes(of: &totalLen) { icns.append(contentsOf: $0) }
icns.append(body)
try icns.write(to: URL(fileURLWithPath: outPath))
SWIFT

echo "[3/4] Compiling Swift sources ($ARCH)..."
swiftc -O \
  -module-cache-path "$CACHE_DIR" \
  -target "${ARCH}-apple-macosx13.0" \
  -framework Cocoa \
  -framework WebKit \
  -framework UserNotifications \
  -framework IOKit \
  "$SRC_DIR/Config.swift" \
  "$SRC_DIR/ServerManager.swift" \
  "$SRC_DIR/AppDelegate.swift" \
  "$SRC_DIR/main.swift" \
  -o "$APP_BUNDLE/Contents/MacOS/AIStock4A"

cp "$SRC_DIR/Info.plist" "$APP_BUNDLE/Contents/Info.plist"
plutil -replace AIStockRepoPath -string "$REPO_ROOT" "$APP_BUNDLE/Contents/Info.plist"
plutil -lint "$APP_BUNDLE/Contents/Info.plist" >/dev/null

echo "[4/4] Signing app bundle..."
codesign --force --deep --sign - "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"

echo "Built: $APP_BUNDLE"

if [ "$DO_INSTALL" -eq 1 ]; then
  echo "Installing to $INSTALL_PATH..."
  rm -rf "$INSTALL_PATH"
  ditto "$APP_BUNDLE" "$INSTALL_PATH"
  echo "Installed: $INSTALL_PATH"
fi
