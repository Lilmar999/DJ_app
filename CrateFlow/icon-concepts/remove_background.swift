import Foundation
import CoreImage
import CoreImage.CIFilterBuiltins
import Vision
import ImageIO
import UniformTypeIdentifiers

guard CommandLine.arguments.count >= 3 else {
    fputs("usage: remove_background.swift <input.png> <output.png> [target-size]\n", stderr)
    exit(2)
}

let inputURL = URL(fileURLWithPath: CommandLine.arguments[1])
let outputURL = URL(fileURLWithPath: CommandLine.arguments[2])
let targetSize = CommandLine.arguments.count > 3 ? CGFloat(Double(CommandLine.arguments[3]) ?? 1024) : 1024

guard let original = CIImage(contentsOf: inputURL) else {
    fputs("unable to load input image\n", stderr)
    exit(1)
}

let sourceWidth = original.extent.width
let sourceHeight = original.extent.height
let scale = max(targetSize / sourceWidth, targetSize / sourceHeight)

let lanczos = CIFilter.lanczosScaleTransform()
lanczos.inputImage = original.clampedToExtent()
lanczos.scale = Float(scale)
lanczos.aspectRatio = 1

guard let scaledBase = lanczos.outputImage?.cropped(to: CGRect(x: 0, y: 0, width: targetSize, height: targetSize)) else {
    fputs("unable to scale input image\n", stderr)
    exit(1)
}

let handler = VNImageRequestHandler(ciImage: scaledBase, options: [:])
let request = VNGenerateForegroundInstanceMaskRequest()

do {
    try handler.perform([request])
} catch {
    fputs("vision request failed: \(error)\n", stderr)
    exit(1)
}

guard let observation = request.results?.first else {
    fputs("no foreground subject found\n", stderr)
    exit(1)
}

let instances = observation.allInstances
guard !instances.isEmpty else {
    fputs("empty foreground instance mask\n", stderr)
    exit(1)
}

let maskBuffer: CVPixelBuffer
do {
    maskBuffer = try observation.generateScaledMaskForImage(forInstances: instances, from: handler)
} catch {
    fputs("unable to generate foreground mask: \(error)\n", stderr)
    exit(1)
}

let maskImage = CIImage(cvPixelBuffer: maskBuffer)
let blend = CIFilter.blendWithMask()
blend.inputImage = scaledBase
blend.backgroundImage = CIImage(color: .clear).cropped(to: scaledBase.extent)
blend.maskImage = maskImage

guard let result = blend.outputImage?.cropped(to: scaledBase.extent) else {
    fputs("unable to blend mask\n", stderr)
    exit(1)
}

let context = CIContext(options: [.workingColorSpace: CGColorSpaceCreateDeviceRGB()])
guard let cgImage = context.createCGImage(result, from: result.extent, format: .RGBA8, colorSpace: CGColorSpaceCreateDeviceRGB()) else {
    fputs("unable to create output image\n", stderr)
    exit(1)
}

guard let destination = CGImageDestinationCreateWithURL(outputURL as CFURL, UTType.png.identifier as CFString, 1, nil) else {
    fputs("unable to create png destination\n", stderr)
    exit(1)
}

CGImageDestinationAddImage(destination, cgImage, nil)
guard CGImageDestinationFinalize(destination) else {
    fputs("unable to write output png\n", stderr)
    exit(1)
}

print("wrote \(outputURL.path) at \(cgImage.width)x\(cgImage.height)")
