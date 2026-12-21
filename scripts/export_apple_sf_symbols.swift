#!/usr/bin/env swift
// Copyright (C) 2026 Kairui Su (苏恺瑞)
// Renders genuine macOS Apple SF Symbols via AppKit NSImage(systemSymbolName:withConfiguration:)
// into crisp Retina PNG assets for GradeForge's UI and app icon.

import AppKit
import Foundation

struct SymbolSpec {
    let slug: String
    let symbolName: String
    let canvasPx: Int
}

let symbols: [SymbolSpec] = [
    SymbolSpec(slug: "checklist", symbolName: "checklist.checked", canvasPx: 144),
    SymbolSpec(slug: "stack", symbolName: "square.stack.3d.up.fill", canvasPx: 288),
    SymbolSpec(slug: "history", symbolName: "clock.arrow.trianglehead.counterclockwise.rotate.90", canvasPx: 288),
    SymbolSpec(slug: "cpu", symbolName: "cpu.fill", canvasPx: 144),
    SymbolSpec(slug: "ellipsis", symbolName: "ellipsis", canvasPx: 144),
    SymbolSpec(slug: "book", symbolName: "book.closed.fill", canvasPx: 288),
    SymbolSpec(slug: "bubble-check", symbolName: "checkmark.bubble.fill", canvasPx: 288),
    SymbolSpec(slug: "terminal", symbolName: "terminal.fill", canvasPx: 144),
    SymbolSpec(slug: "compose", symbolName: "square.and.pencil", canvasPx: 144),
    SymbolSpec(slug: "doc-text", symbolName: "doc.text.fill", canvasPx: 144),
    SymbolSpec(slug: "clipboard", symbolName: "list.bullet.clipboard.fill", canvasPx: 144),
    SymbolSpec(slug: "sparkles", symbolName: "sparkles", canvasPx: 144),
    SymbolSpec(slug: "doc", symbolName: "doc.fill", canvasPx: 144),
    SymbolSpec(slug: "guidelines", symbolName: "text.book.closed.fill", canvasPx: 144),
    SymbolSpec(slug: "gradcap", symbolName: "graduationcap.fill", canvasPx: 144),
    SymbolSpec(slug: "play", symbolName: "play.fill", canvasPx: 144),
    SymbolSpec(slug: "doc-upload", symbolName: "arrow.up.doc.fill", canvasPx: 144),
    SymbolSpec(slug: "shield-check", symbolName: "checkmark.shield.fill", canvasPx: 144),
    SymbolSpec(slug: "sun", symbolName: "sun.max.fill", canvasPx: 144),
    SymbolSpec(slug: "moon", symbolName: "moon.fill", canvasPx: 144),
    SymbolSpec(slug: "download", symbolName: "arrow.down.doc.fill", canvasPx: 144),
    SymbolSpec(slug: "chevron-down", symbolName: "chevron.down", canvasPx: 144),
    SymbolSpec(slug: "chevron-right", symbolName: "chevron.right", canvasPx: 144),
    SymbolSpec(slug: "check-circle", symbolName: "checkmark.circle.fill", canvasPx: 144),
    SymbolSpec(slug: "minus-circle", symbolName: "minus.circle.fill", canvasPx: 144),
    SymbolSpec(slug: "xmark-circle", symbolName: "xmark.circle.fill", canvasPx: 144),
    SymbolSpec(slug: "doc-search", symbolName: "doc.text.magnifyingglass", canvasPx: 288),
    SymbolSpec(slug: "gearshape", symbolName: "gearshape.fill", canvasPx: 144),
    SymbolSpec(slug: "xmark", symbolName: "xmark", canvasPx: 144),
    SymbolSpec(slug: "exclamation-triangle", symbolName: "exclamationmark.triangle.fill", canvasPx: 144),
]

func makeBitmap(width: Int, height: Int) -> NSBitmapImageRep {
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: width,
        pixelsHigh: height,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else {
        fputs("Failed to allocate NSBitmapImageRep(\(width)x\(height))\n", stderr)
        exit(1)
    }
    rep.size = NSSize(width: width, height: height)
    return rep
}

func savePNG(_ rep: NSBitmapImageRep, to url: URL) {
    guard let data = rep.representation(using: .png, properties: [:]) else {
        fputs("Failed to encode PNG for \(url.path)\n", stderr)
        exit(1)
    }
    do {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try data.write(to: url)
    } catch {
        fputs("Failed writing \(url.path): \(error)\n", stderr)
        exit(1)
    }
}

func renderMonochromeSymbol(_ spec: SymbolSpec) -> NSBitmapImageRep {
    guard let base = NSImage(systemSymbolName: spec.symbolName, accessibilityDescription: nil) else {
        fputs("Missing macOS SF Symbol: \(spec.symbolName)\n", stderr)
        exit(1)
    }
    let config = NSImage.SymbolConfiguration(pointSize: CGFloat(spec.canvasPx) * 0.72, weight: .medium)
    guard let configured = base.withSymbolConfiguration(config) else {
        fputs("Failed SymbolConfiguration for: \(spec.symbolName)\n", stderr)
        exit(1)
    }

    let rep = makeBitmap(width: spec.canvasPx, height: spec.canvasPx)
    guard let ctx = NSGraphicsContext(bitmapImageRep: rep) else {
        fputs("Failed NSGraphicsContext for \(spec.slug)\n", stderr)
        exit(1)
    }

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = ctx
    ctx.imageInterpolation = .high

    let fullRect = NSRect(x: 0, y: 0, width: spec.canvasPx, height: spec.canvasPx)
    NSColor.clear.set()
    fullRect.fill()

    let pad = CGFloat(spec.canvasPx) * 0.08
    let avail = CGFloat(spec.canvasPx) - 2.0 * pad
    let symSize = configured.size
    let safeW = max(symSize.width, 1.0)
    let safeH = max(symSize.height, 1.0)
    let scale = min(avail / safeW, avail / safeH)
    let drawW = safeW * scale
    let drawH = safeH * scale
    let dest = NSRect(
        x: (CGFloat(spec.canvasPx) - drawW) * 0.5,
        y: (CGFloat(spec.canvasPx) - drawH) * 0.5,
        width: drawW,
        height: drawH
    )

    configured.draw(in: dest, from: .zero, operation: .sourceOver, fraction: 1.0)
    NSColor.black.setFill()
    fullRect.fill(using: .sourceIn)

    ctx.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()
    return rep
}

func superellipsePath(center: NSPoint, halfSide: CGFloat, exponent: CGFloat = 4.5, steps: Int = 360) -> NSBezierPath {
    let path = NSBezierPath()
    let power = 2.0 / exponent
    for i in 0..<steps {
        let theta = (Double(i) / Double(steps)) * 2.0 * Double.pi
        let c = cos(theta)
        let s = sin(theta)
        let x = center.x + halfSide * CGFloat((c >= 0 ? 1.0 : -1.0) * pow(abs(c), Double(power)))
        let y = center.y + halfSide * CGFloat((s >= 0 ? 1.0 : -1.0) * pow(abs(s), Double(power)))
        if i == 0 {
            path.move(to: NSPoint(x: x, y: y))
        } else {
            path.line(to: NSPoint(x: x, y: y))
        }
    }
    path.close()
    return path
}

func srgb(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1.0) -> NSColor {
    return NSColor(srgbRed: r / 255.0, green: g / 255.0, blue: b / 255.0, alpha: a)
}

func renderBrandMark(canvasPx: Int, insetFraction: CGFloat) -> NSBitmapImageRep {
    let rep = makeBitmap(width: canvasPx, height: canvasPx)
    guard let ctx = NSGraphicsContext(bitmapImageRep: rep) else {
        fputs("Failed NSGraphicsContext for brand mark\n", stderr)
        exit(1)
    }

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = ctx
    ctx.imageInterpolation = .high

    let side = CGFloat(canvasPx)
    let fullRect = NSRect(x: 0, y: 0, width: side, height: side)
    NSColor.clear.set()
    fullRect.fill()

    let inset = side * insetFraction
    let squircleSide = side - 2.0 * inset
    let center = NSPoint(x: side * 0.5, y: side * 0.5)
    let squircle = superellipsePath(center: center, halfSide: squircleSide * 0.5, exponent: 4.5)

    // Soft outer ambient drop shadow matching macOS app icon elevation
    NSGraphicsContext.saveGraphicsState()
    let outerShadow = NSShadow()
    outerShadow.shadowOffset = NSSize(width: 0, height: -side * 0.016)
    outerShadow.shadowBlurRadius = side * 0.032
    outerShadow.shadowColor = srgb(0, 36, 107, 0.24)
    outerShadow.set()
    srgb(10, 132, 255, 1.0).setFill()
    squircle.fill()
    NSGraphicsContext.restoreGraphicsState()

    // Apple Cobalt-Azure multi-stop gradient inside squircle
    NSGraphicsContext.saveGraphicsState()
    squircle.addClip()
    let gradient = NSGradient(
        colorsAndLocations:
        (srgb(56, 182, 255), 0.0),
        (srgb(10, 132, 255), 0.52),
        (srgb(0, 81, 213), 1.0)
    )
    gradient?.draw(in: NSRect(x: inset, y: inset, width: squircleSide, height: squircleSide), angle: -90.0)

    // Subtle specular rim highlight
    squircle.lineWidth = max(1.5, side * 0.010)
    srgb(255, 255, 255, 0.28).setStroke()
    squircle.stroke()
    NSGraphicsContext.restoreGraphicsState()

    // Genuine Apple SF Symbol ("graduationcap.fill") rendered crisp white with subtle depth shadow
    guard let baseSymbol = NSImage(systemSymbolName: "graduationcap.fill", accessibilityDescription: nil) else {
        fputs("Missing graduationcap.fill SF Symbol\n", stderr)
        exit(1)
    }
    let symConfig = NSImage.SymbolConfiguration(pointSize: squircleSide * 0.56, weight: .semibold)
        .applying(NSImage.SymbolConfiguration(paletteColors: [.white]))
    let symbolImg = baseSymbol.withSymbolConfiguration(symConfig) ?? baseSymbol

    // Pre-tint a clean white glyph bitmap so shadow applies strictly to the opaque glyph
    let glyphSide = Int((squircleSide * 0.62).rounded())
    let glyphRep = makeBitmap(width: glyphSide, height: glyphSide)
    if let gctx = NSGraphicsContext(bitmapImageRep: glyphRep) {
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = gctx
        gctx.imageInterpolation = .high
        let gRect = NSRect(x: 0, y: 0, width: glyphSide, height: glyphSide)
        NSColor.clear.set()
        gRect.fill()
        let rawSize = symbolImg.size
        let scale = min((CGFloat(glyphSide) * 0.92) / max(rawSize.width, 1), (CGFloat(glyphSide) * 0.92) / max(rawSize.height, 1))
        let dw = rawSize.width * scale
        let dh = rawSize.height * scale
        let dRect = NSRect(x: (CGFloat(glyphSide) - dw) * 0.5, y: (CGFloat(glyphSide) - dh) * 0.5, width: dw, height: dh)
        symbolImg.draw(in: dRect, from: .zero, operation: .sourceOver, fraction: 1.0)
        NSColor.white.setFill()
        gRect.fill(using: .sourceIn)
        gctx.flushGraphics()
        NSGraphicsContext.restoreGraphicsState()
    }

    let glyphWrapped = NSImage(size: NSSize(width: glyphSide, height: glyphSide))
    glyphWrapped.addRepresentation(glyphRep)
    let targetRect = NSRect(
        x: (side - CGFloat(glyphSide)) * 0.5,
        y: (side - CGFloat(glyphSide)) * 0.5,
        width: CGFloat(glyphSide),
        height: CGFloat(glyphSide)
    )
    NSGraphicsContext.saveGraphicsState()
    let glyphShadow = NSShadow()
    glyphShadow.shadowOffset = NSSize(width: 0, height: -side * 0.012)
    glyphShadow.shadowBlurRadius = side * 0.025
    glyphShadow.shadowColor = srgb(0, 30, 96, 0.28)
    glyphShadow.set()
    glyphWrapped.draw(in: targetRect, from: .zero, operation: .sourceOver, fraction: 1.0)
    NSGraphicsContext.restoreGraphicsState()

    ctx.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()
    return rep
}

func renderPreviewSheet(sfDir: URL, brandRep: NSBitmapImageRep, outURL: URL) {
    let cols = 6
    let rows = 5
    let cellW = 164
    let cellH = 128
    let margin = 24
    let width = margin * 2 + cols * cellW
    let height = margin * 2 + rows * cellH
    let sheet = makeBitmap(width: width, height: height)
    guard let ctx = NSGraphicsContext(bitmapImageRep: sheet) else { return }

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = ctx
    NSColor.white.setFill()
    NSRect(x: 0, y: 0, width: width, height: height).fill()

    let labelAttrs: [NSAttributedString.Key: Any] = [
        .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .medium),
        .foregroundColor: NSColor.darkGray,
    ]

    var items: [(String, NSBitmapImageRep)] = []
    for spec in symbols {
        if let rep = NSBitmapImageRep(data: (try? Data(contentsOf: sfDir.appendingPathComponent("\(spec.slug).png"))) ?? Data()) {
            items.append((spec.slug, rep))
        }
    }
    items.append(("brand-mark", brandRep))

    for (idx, item) in items.enumerated() {
        let col = idx % cols
        let row = idx / cols
        let x = CGFloat(margin + col * cellW)
        let y = CGFloat(height - margin - (row + 1) * cellH)

        let cardRect = NSRect(x: x + 6, y: y + 6, width: CGFloat(cellW - 12), height: CGFloat(cellH - 12))
        NSColor(white: 0.96, alpha: 1.0).setFill()
        NSBezierPath(roundedRect: cardRect, xRadius: 12, yRadius: 12).fill()

        let img = NSImage(size: item.1.size)
        img.addRepresentation(item.1)
        let iconSize: CGFloat = 48
        let iconRect = NSRect(
            x: cardRect.midX - iconSize * 0.5,
            y: cardRect.midY - iconSize * 0.5 + 10,
            width: iconSize,
            height: iconSize
        )
        img.draw(in: iconRect, from: .zero, operation: .sourceOver, fraction: 1.0)

        let label = NSString(string: item.0)
        let textSize = label.size(withAttributes: labelAttrs)
        label.draw(
            at: NSPoint(x: cardRect.midX - textSize.width * 0.5, y: cardRect.minY + 10),
            withAttributes: labelAttrs
        )
    }

    ctx.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()
    savePNG(sheet, to: outURL)
}

let cwd = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
let sfDir = cwd.appendingPathComponent("ui/assets/sf", isDirectory: true)

for spec in symbols {
    let rep = renderMonochromeSymbol(spec)
    savePNG(rep, to: sfDir.appendingPathComponent("\(spec.slug).png"))
}

let brandMarkRep = renderBrandMark(canvasPx: 256, insetFraction: 0.055)
savePNG(brandMarkRep, to: sfDir.appendingPathComponent("brand-mark.png"))

let appIconRep = renderBrandMark(canvasPx: 1024, insetFraction: 0.085)
savePNG(appIconRep, to: cwd.appendingPathComponent("assets/app_icon.png"))
savePNG(appIconRep, to: cwd.appendingPathComponent("assets/app_icon_source.png"))

let previewURL = cwd.appendingPathComponent("build/sf_preview_sheet.png")
try FileManager.default.createDirectory(at: previewURL.deletingLastPathComponent(), withIntermediateDirectories: true)
renderPreviewSheet(sfDir: sfDir, brandRep: brandMarkRep, outURL: previewURL)

print("Exported \(symbols.count) Apple SF Symbols + brand-mark.png + app_icon.png")
