import AppKit
import CoreGraphics
import Foundation

let canvas: CGFloat = 1024
let outputPath = CommandLine.arguments.count > 1
    ? CommandLine.arguments[1]
    : "AppIcon-v3.png"

func rgb(_ hex: UInt32, _ alpha: CGFloat = 1.0) -> NSColor {
    NSColor(
        calibratedRed: CGFloat((hex >> 16) & 0xFF) / 255.0,
        green: CGFloat((hex >> 8) & 0xFF) / 255.0,
        blue: CGFloat(hex & 0xFF) / 255.0,
        alpha: alpha
    )
}

func polygon(_ points: [(CGFloat, CGFloat)]) -> NSBezierPath {
    let path = NSBezierPath()
    for (index, point) in points.enumerated() {
        if index == 0 {
            path.move(to: NSPoint(x: point.0, y: point.1))
        } else {
            path.line(to: NSPoint(x: point.0, y: point.1))
        }
    }
    path.close()
    path.lineJoinStyle = .round
    return path
}

func gradientFill(_ path: NSBezierPath, _ colors: [NSColor], angle: CGFloat) {
    NSGraphicsContext.saveGraphicsState()
    path.addClip()
    NSGradient(colors: colors)?.draw(in: path.bounds, angle: angle)
    NSGraphicsContext.restoreGraphicsState()
}

func glowStroke(
    _ path: NSBezierPath,
    color: NSColor,
    width: CGFloat,
    glow: CGFloat = 18
) {
    NSGraphicsContext.saveGraphicsState()
    path.lineCapStyle = .round
    path.lineJoinStyle = .round
    color.withAlphaComponent(0.08).setStroke()
    path.lineWidth = glow
    path.stroke()
    color.withAlphaComponent(0.18).setStroke()
    path.lineWidth = glow * 0.55
    path.stroke()
    color.setStroke()
    path.lineWidth = width
    path.stroke()
    NSGraphicsContext.restoreGraphicsState()
}

func roundedRect(
    _ rect: CGRect,
    radius: CGFloat
) -> NSBezierPath {
    NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)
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
    fatalError("Could not allocate bitmap")
}

NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)

let outer = roundedRect(CGRect(x: 48, y: 48, width: 928, height: 928), radius: 208)
gradientFill(
    outer,
    [rgb(0x03050A), rgb(0x0B101D), rgb(0x10172A)],
    angle: 62
)

outer.addClip()

// Ambient neon atmosphere behind the subject.
let atmosphere = NSBezierPath(
    ovalIn: CGRect(x: 132, y: 120, width: 760, height: 760)
)
gradientFill(
    atmosphere,
    [rgb(0x174A72, 0.48), rgb(0x2A1648, 0.22), rgb(0x000000, 0.0)],
    angle: 45
)

let magentaSweep = polygon([
    (48, 300), (500, 930), (420, 980), (40, 410)
])
gradientFill(
    magentaSweep,
    [rgb(0xFF218C, 0.30), rgb(0xFF218C, 0.0)],
    angle: 58
)

let cyanSweep = polygon([
    (1020, 180), (1020, 290), (530, 990), (450, 990)
])
gradientFill(
    cyanSweep,
    [rgb(0x0CDDF5, 0.26), rgb(0x0CDDF5, 0.0)],
    angle: 118
)

// Subtle DJ waveform in the lower background.
let waves: [(CGFloat, CGFloat, CGFloat)] = [
    (196, 170, 28), (248, 212, 22), (300, 150, 26),
    (724, 166, 24), (778, 230, 28), (832, 184, 22)
]
for (index, wave) in waves.enumerated() {
    let bar = roundedRect(
        CGRect(x: wave.0, y: 116, width: wave.1 * 0.34, height: wave.2 * 3.0),
        radius: 10
    )
    let color = index < 3 ? rgb(0x15E6FF, 0.34) : rgb(0xFF2F92, 0.34)
    color.setFill()
    bar.fill()
}

// Vinyl halo.
let vinyl = NSBezierPath(
    ovalIn: CGRect(x: 194, y: 206, width: 636, height: 636)
)
gradientFill(
    vinyl,
    [rgb(0x131A2A), rgb(0x070A12), rgb(0x020308)],
    angle: 72
)

for index in 0..<7 {
    let inset = CGFloat(index) * 31
    let ring = NSBezierPath(
        ovalIn: CGRect(
            x: 194 + inset,
            y: 206 + inset,
            width: 636 - inset * 2,
            height: 636 - inset * 2
        )
    )
    rgb(0x6F83A8, index == 0 ? 0.28 : 0.14).setStroke()
    ring.lineWidth = index == 0 ? 4 : 2
    ring.stroke()
}

let centerLabel = NSBezierPath(
    ovalIn: CGRect(x: 422, y: 434, width: 180, height: 180)
)
gradientFill(
    centerLabel,
    [rgb(0x19243D), rgb(0x0B111E)],
    angle: 60
)

let haloCyan = NSBezierPath()
haloCyan.appendArc(
    withCenter: NSPoint(x: 512, y: 524),
    radius: 330,
    startAngle: 16,
    endAngle: 104,
    clockwise: false
)
glowStroke(haloCyan, color: rgb(0x18E7FF), width: 9, glow: 26)

let haloMagenta = NSBezierPath()
haloMagenta.appendArc(
    withCenter: NSPoint(x: 512, y: 524),
    radius: 330,
    startAngle: 196,
    endAngle: 282,
    clockwise: false
)
glowStroke(haloMagenta, color: rgb(0xFF2D91), width: 9, glow: 26)

// Coat and shoulders.
let coat = NSBezierPath()
coat.move(to: NSPoint(x: 112, y: 68))
coat.curve(
    to: NSPoint(x: 244, y: 366),
    controlPoint1: NSPoint(x: 144, y: 174),
    controlPoint2: NSPoint(x: 180, y: 300)
)
coat.curve(
    to: NSPoint(x: 388, y: 450),
    controlPoint1: NSPoint(x: 278, y: 402),
    controlPoint2: NSPoint(x: 330, y: 432)
)
coat.line(to: NSPoint(x: 418, y: 350))
coat.line(to: NSPoint(x: 606, y: 350))
coat.line(to: NSPoint(x: 636, y: 450))
coat.curve(
    to: NSPoint(x: 780, y: 366),
    controlPoint1: NSPoint(x: 694, y: 432),
    controlPoint2: NSPoint(x: 746, y: 402)
)
coat.curve(
    to: NSPoint(x: 912, y: 68),
    controlPoint1: NSPoint(x: 844, y: 300),
    controlPoint2: NSPoint(x: 880, y: 174)
)
coat.close()
gradientFill(
    coat,
    [rgb(0x020308), rgb(0x0B101C), rgb(0x171F32)],
    angle: 74
)

let leftRim = NSBezierPath()
leftRim.move(to: NSPoint(x: 118, y: 78))
leftRim.curve(
    to: NSPoint(x: 250, y: 362),
    controlPoint1: NSPoint(x: 148, y: 176),
    controlPoint2: NSPoint(x: 186, y: 296)
)
glowStroke(leftRim, color: rgb(0xFF2D91), width: 7, glow: 22)

let rightRim = NSBezierPath()
rightRim.move(to: NSPoint(x: 906, y: 78))
rightRim.curve(
    to: NSPoint(x: 774, y: 362),
    controlPoint1: NSPoint(x: 876, y: 176),
    controlPoint2: NSPoint(x: 838, y: 296)
)
glowStroke(rightRim, color: rgb(0x15E5FF), width: 7, glow: 22)

// High collar.
let collar = polygon([
    (348, 348), (404, 474), (512, 424), (620, 474),
    (676, 348), (606, 316), (512, 356), (418, 316)
])
gradientFill(collar, [rgb(0x101625), rgb(0x05070D)], angle: 90)

// Shirt and tie.
let shirt = polygon([
    (424, 356), (512, 206), (600, 356)
])
gradientFill(shirt, [rgb(0xFFFFFF), rgb(0xBFC8D8)], angle: 90)

let tieBlade = polygon([
    (499, 306), (525, 306), (548, 158), (512, 96), (476, 158)
])
gradientFill(tieBlade, [rgb(0xFF3A76), rgb(0x9F0D37)], angle: 84)
glowStroke(tieBlade, color: rgb(0xFF2D91, 0.8), width: 2.5, glow: 10)

let tieKnot = polygon([
    (488, 328), (536, 328), (528, 286), (496, 286)
])
gradientFill(tieKnot, [rgb(0xFF4E87), rgb(0xB5103F)], angle: 90)

// Lapels.
let leftLapel = polygon([
    (384, 394), (512, 204), (450, 440), (338, 386)
])
gradientFill(leftLapel, [rgb(0x1A2336), rgb(0x090C15)], angle: 105)
let rightLapel = polygon([
    (640, 394), (512, 204), (574, 440), (686, 386)
])
gradientFill(rightLapel, [rgb(0x172033), rgb(0x080B13)], angle: 75)

// Neck and head silhouette.
let neckBacking = polygon([
    (410, 512), (614, 512), (628, 382), (396, 382)
])
rgb(0x05070C).setFill()
neckBacking.fill()

let neck = polygon([
    (448, 372), (576, 372), (562, 500), (462, 500)
])
gradientFill(neck, [rgb(0x131A29), rgb(0x05070D)], angle: 90)

let head = NSBezierPath()
head.move(to: NSPoint(x: 432, y: 636))
head.curve(
    to: NSPoint(x: 512, y: 500),
    controlPoint1: NSPoint(x: 430, y: 566),
    controlPoint2: NSPoint(x: 466, y: 522)
)
head.curve(
    to: NSPoint(x: 592, y: 636),
    controlPoint1: NSPoint(x: 558, y: 522),
    controlPoint2: NSPoint(x: 594, y: 566)
)
head.curve(
    to: NSPoint(x: 512, y: 706),
    controlPoint1: NSPoint(x: 592, y: 684),
    controlPoint2: NSPoint(x: 558, y: 706)
)
head.curve(
    to: NSPoint(x: 432, y: 636),
    controlPoint1: NSPoint(x: 466, y: 706),
    controlPoint2: NSPoint(x: 432, y: 684)
)
head.close()
gradientFill(
    head,
    [rgb(0x1A2235), rgb(0x080B13)],
    angle: 80
)

// Cheek planes.
let cheekLeft = polygon([
    (446, 594), (486, 570), (474, 532), (450, 554)
])
rgb(0x05070C, 0.75).setFill()
cheekLeft.fill()
let cheekRight = polygon([
    (578, 594), (538, 570), (550, 532), (574, 554)
])
rgb(0x05070C, 0.75).setFill()
cheekRight.fill()

// Sunglasses with glowing lenses.
let glassesFrame = polygon([
    (426, 636), (602, 636), (588, 594), (522, 594),
    (512, 608), (502, 594), (440, 594)
])
gradientFill(glassesFrame, [rgb(0x05070C), rgb(0x171D2B)], angle: 90)
let leftLens = polygon([
    (440, 628), (498, 628), (490, 600), (448, 600)
])
gradientFill(leftLens, [rgb(0xFF5B35), rgb(0xFFB12C)], angle: 18)
let rightLens = polygon([
    (526, 628), (584, 628), (576, 600), (534, 600)
])
gradientFill(rightLens, [rgb(0xFFB12C), rgb(0xFF4A76)], angle: 162)
glowStroke(leftLens, color: rgb(0xFF7B2E, 0.85), width: 2.0, glow: 12)
glowStroke(rightLens, color: rgb(0xFF3E78, 0.85), width: 2.0, glow: 12)

// Fedora brim and crown.
let brim = NSBezierPath()
brim.move(to: NSPoint(x: 292, y: 692))
brim.curve(
    to: NSPoint(x: 512, y: 724),
    controlPoint1: NSPoint(x: 346, y: 730),
    controlPoint2: NSPoint(x: 420, y: 740)
)
brim.curve(
    to: NSPoint(x: 732, y: 692),
    controlPoint1: NSPoint(x: 604, y: 740),
    controlPoint2: NSPoint(x: 678, y: 730)
)
brim.curve(
    to: NSPoint(x: 512, y: 664),
    controlPoint1: NSPoint(x: 686, y: 680),
    controlPoint2: NSPoint(x: 598, y: 672)
)
brim.curve(
    to: NSPoint(x: 292, y: 692),
    controlPoint1: NSPoint(x: 426, y: 672),
    controlPoint2: NSPoint(x: 338, y: 680)
)
brim.close()
gradientFill(brim, [rgb(0x202A40), rgb(0x070A12)], angle: 86)
glowStroke(brim, color: rgb(0xFF2D91, 0.65), width: 3.0, glow: 14)

let crown = NSBezierPath()
crown.move(to: NSPoint(x: 378, y: 710))
crown.line(to: NSPoint(x: 406, y: 874))
crown.curve(
    to: NSPoint(x: 494, y: 904),
    controlPoint1: NSPoint(x: 430, y: 896),
    controlPoint2: NSPoint(x: 462, y: 902)
)
crown.curve(
    to: NSPoint(x: 618, y: 874),
    controlPoint1: NSPoint(x: 548, y: 888),
    controlPoint2: NSPoint(x: 590, y: 890)
)
crown.line(to: NSPoint(x: 646, y: 710))
crown.close()
gradientFill(crown, [rgb(0x28344F), rgb(0x0B0F1A)], angle: 84)

let crownCrease = NSBezierPath()
crownCrease.move(to: NSPoint(x: 512, y: 896))
crownCrease.curve(
    to: NSPoint(x: 512, y: 842),
    controlPoint1: NSPoint(x: 486, y: 874),
    controlPoint2: NSPoint(x: 488, y: 856)
)
glowStroke(crownCrease, color: rgb(0x5D7097, 0.8), width: 4, glow: 10)

let hatBand = polygon([
    (386, 760), (638, 760), (642, 732), (382, 732)
])
gradientFill(hatBand, [rgb(0x2C0E20), rgb(0xA31549)], angle: 0)
let hatBandGlint = NSBezierPath()
hatBandGlint.move(to: NSPoint(x: 396, y: 746))
hatBandGlint.line(to: NSPoint(x: 628, y: 746))
glowStroke(hatBandGlint, color: rgb(0xFF2D91, 0.65), width: 2.5, glow: 10)

let hatLeftRim = NSBezierPath()
hatLeftRim.move(to: NSPoint(x: 380, y: 714))
hatLeftRim.curve(
    to: NSPoint(x: 414, y: 876),
    controlPoint1: NSPoint(x: 390, y: 788),
    controlPoint2: NSPoint(x: 396, y: 846)
)
glowStroke(hatLeftRim, color: rgb(0xFF2D91), width: 4.5, glow: 16)

let hatRightRim = NSBezierPath()
hatRightRim.move(to: NSPoint(x: 644, y: 714))
hatRightRim.curve(
    to: NSPoint(x: 612, y: 876),
    controlPoint1: NSPoint(x: 634, y: 788),
    controlPoint2: NSPoint(x: 628, y: 846)
)
glowStroke(hatRightRim, color: rgb(0x18E7FF), width: 4.5, glow: 16)

// Raised arm and gloved hand holding the pistol.
let sleeve = NSBezierPath()
sleeve.move(to: NSPoint(x: 672, y: 388))
sleeve.curve(
    to: NSPoint(x: 804, y: 470),
    controlPoint1: NSPoint(x: 718, y: 398),
    controlPoint2: NSPoint(x: 770, y: 432)
)
sleeve.curve(
    to: NSPoint(x: 754, y: 584),
    controlPoint1: NSPoint(x: 812, y: 512),
    controlPoint2: NSPoint(x: 792, y: 558)
)
sleeve.curve(
    to: NSPoint(x: 668, y: 484),
    controlPoint1: NSPoint(x: 718, y: 542),
    controlPoint2: NSPoint(x: 686, y: 512)
)
sleeve.close()
gradientFill(sleeve, [rgb(0x0A0E18), rgb(0x1C263C)], angle: 120)
glowStroke(sleeve, color: rgb(0x18E7FF, 0.55), width: 3, glow: 12)

NSGraphicsContext.saveGraphicsState()
let transform = NSAffineTransform()
transform.translateX(by: 676, yBy: 588)
transform.rotate(byDegrees: 54)
transform.concat()

// Pistol frame and slide.
let slide = roundedRect(CGRect(x: 0, y: -16, width: 218, height: 44), radius: 8)
gradientFill(slide, [rgb(0xD7DFEC), rgb(0x77859D), rgb(0x283144)], angle: 90)
glowStroke(slide, color: rgb(0xA9EEFF, 0.55), width: 1.5, glow: 8)

let barrel = roundedRect(CGRect(x: 128, y: -32, width: 90, height: 18), radius: 5)
gradientFill(barrel, [rgb(0x46536A), rgb(0x141B29)], angle: 90)

let muzzle = roundedRect(CGRect(x: 204, y: -16, width: 24, height: 46), radius: 4)
gradientFill(muzzle, [rgb(0x111827), rgb(0x03050A)], angle: 90)

let triggerGuard = NSBezierPath()
triggerGuard.move(to: NSPoint(x: 58, y: -28))
triggerGuard.curve(
    to: NSPoint(x: 118, y: -30),
    controlPoint1: NSPoint(x: 70, y: -62),
    controlPoint2: NSPoint(x: 106, y: -62)
)
triggerGuard.line(to: NSPoint(x: 128, y: -18))
glowStroke(triggerGuard, color: rgb(0x6A7B96), width: 5, glow: 8)

let trigger = NSBezierPath()
trigger.move(to: NSPoint(x: 84, y: -28))
trigger.curve(
    to: NSPoint(x: 92, y: -50),
    controlPoint1: NSPoint(x: 78, y: -38),
    controlPoint2: NSPoint(x: 86, y: -48)
)
glowStroke(trigger, color: rgb(0xE7EEFB), width: 3.5, glow: 6)

let grip = polygon([
    (18, -28), (84, -28), (58, -166), (-4, -148)
])
gradientFill(grip, [rgb(0x273147), rgb(0x0A0E18)], angle: 96)
let gripInlay = polygon([
    (26, -58), (62, -58), (46, -132), (10, -122)
])
gradientFill(gripInlay, [rgb(0xB92B59), rgb(0x5C0A24)], angle: 100)

let rearSight = polygon([
    (8, 34), (28, 34), (24, 48), (12, 48)
])
rgb(0x1A2233).setFill()
rearSight.fill()
let frontSight = polygon([
    (194, 34), (210, 34), (206, 48), (198, 48)
])
rgb(0x1A2233).setFill()
frontSight.fill()

// Gloved hand wrapped around grip.
let hand = polygon([
    (18, -78), (74, -98), (112, -77), (105, -34),
    (58, -12), (10, -34)
])
gradientFill(hand, [rgb(0x263249), rgb(0x090C14)], angle: 110)
glowStroke(hand, color: rgb(0xFF2D91, 0.42), width: 2.2, glow: 9)

NSGraphicsContext.restoreGraphicsState()

// Forearm/cuff connecting the hand to the sleeve.
let cuff = polygon([
    (696, 506), (758, 572), (794, 548), (738, 474)
])
gradientFill(cuff, [rgb(0x26314A), rgb(0x0B0F1A)], angle: 120)
glowStroke(cuff, color: rgb(0x18E7FF, 0.5), width: 2.5, glow: 10)

// Vignette and inner bevel.
let innerBorder = roundedRect(CGRect(x: 53, y: 53, width: 918, height: 918), radius: 203)
innerBorder.lineWidth = 3
rgb(0xC9D8F4, 0.15).setStroke()
innerBorder.stroke()

let bottomShade = NSBezierPath()
bottomShade.move(to: NSPoint(x: 48, y: 48))
bottomShade.line(to: NSPoint(x: 976, y: 48))
bottomShade.line(to: NSPoint(x: 976, y: 260))
bottomShade.curve(
    to: NSPoint(x: 48, y: 260),
    controlPoint1: NSPoint(x: 700, y: 160),
    controlPoint2: NSPoint(x: 320, y: 160)
)
bottomShade.close()
gradientFill(bottomShade, [rgb(0x000000, 0.62), rgb(0x000000, 0.0)], angle: 90)

NSGraphicsContext.restoreGraphicsState()

guard let png = bitmap.representation(using: .png, properties: [:]) else {
    fatalError("Could not encode PNG")
}
try png.write(to: URL(fileURLWithPath: outputPath))
print(outputPath)
