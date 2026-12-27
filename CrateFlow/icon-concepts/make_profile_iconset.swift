import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers

guard CommandLine.arguments.count == 3 else {
    fputs("usage: make_profile_iconset.swift <source.png> <output.iconset>\n", stderr)
    exit(2)
}

let sourceURL = URL(fileURLWithPath: CommandLine.arguments[1])
let iconsetURL = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)

guard
    let source = CGImageSourceCreateWithURL(sourceURL as CFURL, nil),
    let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
else {
    fputs("unable to load source image\n", stderr)
    exit(1)
}

try FileManager.default.createDirectory(
    at: iconsetURL,
    withIntermediateDirectories: true
)

let colorSpace = CGColorSpaceCreateDeviceRGB()

func writeIcon(name: String, pixels: Int) throws {
    guard let context = CGContext(
        data: nil,
        width: pixels,
        height: pixels,
        bitsPerComponent: 8,
        bytesPerRow: 0,
        space: colorSpace,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    ) else {
        throw NSError(domain: "Iconset", code: 1)
    }

    let canvas = CGRect(x: 0, y: 0, width: pixels, height: pixels)
    context.clear(canvas)
    context.interpolationQuality = .high
    context.setAllowsAntialiasing(true)
    context.setShouldAntialias(true)

    let margin = CGFloat(pixels) * 0.008
    let maxWidth = CGFloat(pixels) - margin * 2
    let maxHeight = CGFloat(pixels) - margin * 2
    let scale = min(
        maxWidth / CGFloat(image.width),
        maxHeight / CGFloat(image.height)
    )
    let width = CGFloat(image.width) * scale
    let height = CGFloat(image.height) * scale
    let rect = CGRect(
        x: (CGFloat(pixels) - width) / 2,
        y: (CGFloat(pixels) - height) / 2,
        width: width,
        height: height
    )
    context.draw(image, in: rect)

    guard let outputImage = context.makeImage() else {
        throw NSError(domain: "Iconset", code: 2)
    }

    let outputURL = iconsetURL.appendingPathComponent(name)
    guard let destination = CGImageDestinationCreateWithURL(
        outputURL as CFURL,
        UTType.png.identifier as CFString,
        1,
        nil
    ) else {
        throw NSError(domain: "Iconset", code: 3)
    }
    CGImageDestinationAddImage(destination, outputImage, nil)
    guard CGImageDestinationFinalize(destination) else {
        throw NSError(domain: "Iconset", code: 4)
    }
}

let icons: [(String, Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024)
]

for (name, pixels) in icons {
    try writeIcon(name: name, pixels: pixels)
}

print("wrote \(icons.count) icons to \(iconsetURL.path)")
