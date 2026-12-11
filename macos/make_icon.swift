import AppKit
import CoreGraphics
import Foundation

// 将正方形原始图标渲染为符合 macOS Big Sur+ 规范的 1024x1024 Squircle 应用图标（带标准边距、柔和投影与精细玻璃高光内缘）
guard CommandLine.arguments.count == 3 else {
    fputs("Usage: make_icon <source_png> <output_1024_png>\n", stderr)
    exit(1)
}

let srcPath = CommandLine.arguments[1]
let outPath = CommandLine.arguments[2]

guard let srcImage = NSImage(contentsOfFile: srcPath) else {
    fputs("Failed to load source image: \(srcPath)\n", stderr)
    exit(1)
}

let canvasSize: CGFloat = 1024
let iconInset: CGFloat = 100
let iconRect = NSRect(x: iconInset, y: iconInset, width: canvasSize - iconInset * 2, height: canvasSize - iconInset * 2)
let cornerRadius: CGFloat = 186

guard let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: Int(canvasSize),
    pixelsHigh: Int(canvasSize),
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
) else {
    fputs("Failed to create bitmap\n", stderr)
    exit(1)
}

NSGraphicsContext.saveGraphicsState()
guard let ctx = NSGraphicsContext(bitmapImageRep: rep) else {
    fputs("Failed to create graphics context\n", stderr)
    exit(1)
}
NSGraphicsContext.current = ctx
ctx.imageInterpolation = .high

let cg = ctx.cgContext
cg.clear(CGRect(x: 0, y: 0, width: canvasSize, height: canvasSize))

let squircle = NSBezierPath(roundedRect: iconRect, xRadius: cornerRadius, yRadius: cornerRadius)

// 1. 柔和自然投影（贴合 macOS 原生图标体量）
cg.saveGState()
let shadow = NSShadow()
shadow.shadowOffset = NSSize(width: 0, height: -18)
shadow.shadowBlurRadius = 36
shadow.shadowColor = NSColor(calibratedRed: 0.08, green: 0.14, blue: 0.22, alpha: 0.28)
shadow.set()
NSColor.white.setFill()
squircle.fill()
cg.restoreGState()

// 2. 裁切并高精绘制原始图标
cg.saveGState()
squircle.addClip()
srcImage.draw(in: iconRect, from: .zero, operation: .sourceOver, fraction: 1.0)

// 3. 细腻内缘玻璃高光
let innerBorder = NSBezierPath(roundedRect: iconRect.insetBy(dx: 3, dy: 3), xRadius: cornerRadius - 3, yRadius: cornerRadius - 3)
innerBorder.lineWidth = 6
NSColor(calibratedWhite: 1.0, alpha: 0.65).setStroke()
innerBorder.stroke()
cg.restoreGState()

// 4. 极细外轮廓，避免浅色壁纸下边缘融入背景
let outerHairline = NSBezierPath(roundedRect: iconRect.insetBy(dx: 1, dy: 1), xRadius: cornerRadius - 1, yRadius: cornerRadius - 1)
outerHairline.lineWidth = 2
NSColor(calibratedRed: 0.12, green: 0.20, blue: 0.30, alpha: 0.12).setStroke()
outerHairline.stroke()

NSGraphicsContext.restoreGraphicsState()

guard let pngData = rep.representation(using: .png, properties: [:]) else {
    fputs("Failed to encode PNG\n", stderr)
    exit(1)
}

do {
    try pngData.write(to: URL(fileURLWithPath: outPath))
} catch {
    fputs("Failed to write output PNG: \(error)\n", stderr)
    exit(1)
}
