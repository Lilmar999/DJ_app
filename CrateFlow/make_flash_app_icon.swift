import AppKit
import CoreGraphics
import Foundation

let arguments = CommandLine.arguments
let inputPath = arguments.count > 1
    ? arguments[1]
    : "AppIcon-v4-flash-raw.png"
let outputPath = arguments.count > 2
    ? arguments[2]
    : "AppIcon-v4-flash.png"
let canvas: CGFloat = 1024

guard let source = NSImage(contentsOfFile: inputPath) else {
    fatalError("Could not load source icon: \(inputPath)")
}

guard let bitmap = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: Int(canvas),
    pixelsHigh: Int(canvas),
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
) else {
    fatalError("Could not allocate icon bitmap")
}

NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
NSGraphicsContext.current?.imageInterpolation = .high

NSColor.clear.setFill()
NSRect(x: 0, y: 0, width: canvas, height: canvas).fill()

let bodyRect = NSRect(x: 48, y: 48, width: 928, height: 928)
let body = NSBezierPath(
    roundedRect: bodyRect,
    xRadius: 212,
    yRadius: 212
)

let shadow = NSShadow()
shadow.shadowColor = NSColor.black.withAlphaComponent(0.32)
shadow.shadowBlurRadius = 28
shadow.shadowOffset = NSSize(width: 0, height: -14)
NSGraphicsContext.saveGraphicsState()
shadow.set()
NSColor.black.setFill()
body.fill()
NSGraphicsContext.restoreGraphicsState()

NSGraphicsContext.saveGraphicsState()
body.addClip()
source.draw(
    in: bodyRect,
    from: .zero,
    operation: .sourceOver,
    fraction: 1.0,
    respectFlipped: false,
    hints: nil
)
NSGraphicsContext.restoreGraphicsState()

let border = NSBezierPath(
    roundedRect: bodyRect.insetBy(dx: 4, dy: 4),
    xRadius: 208,
    yRadius: 208
)
border.lineWidth = 8
NSColor(
    calibratedRed: 0.055,
    green: 0.045,
    blue: 0.16,
    alpha: 0.94
).setStroke()
border.stroke()

NSGraphicsContext.restoreGraphicsState()

guard let png = bitmap.representation(using: .png, properties: [:]) else {
    fatalError("Could not encode icon PNG")
}
try png.write(to: URL(fileURLWithPath: outputPath))
print(outputPath)
