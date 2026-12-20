// Draws the installer background (white, dashed arrow between the app and Applications icons).
//   swiftc installer/make_background.swift -o /tmp/make_background && /tmp/make_background installer
// Writes background.png (600x400, 72 dpi) and background@2x.png (1200x800, 144 dpi).
import Cocoa

let width = 600, height = 400
let arrowCenter = CGPoint(x: 300, y: 215)    // y is measured from the bottom, so this sits 185pt from the top

func render(scale: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width * scale, pixelsHigh: height * scale,
                               bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    rep.size = NSSize(width: width, height: height)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let ctx = NSGraphicsContext.current!.cgContext

    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))

    let gray = CGColor(red: 0.62, green: 0.62, blue: 0.63, alpha: 1)
    ctx.setStrokeColor(gray)
    ctx.setLineWidth(3.5)
    ctx.setLineCap(.round)
    ctx.setLineJoin(.round)

    let half: CGFloat = 36
    let head: CGFloat = 15
    let tip = CGPoint(x: arrowCenter.x + half, y: arrowCenter.y)

    ctx.setLineDash(phase: 0, lengths: [11, 11])
    ctx.move(to: CGPoint(x: arrowCenter.x - half, y: arrowCenter.y))
    ctx.addLine(to: tip)
    ctx.strokePath()

    ctx.setLineDash(phase: 0, lengths: [])
    ctx.move(to: CGPoint(x: tip.x - head, y: tip.y + head))
    ctx.addLine(to: tip)
    ctx.addLine(to: CGPoint(x: tip.x - head, y: tip.y - head))
    ctx.strokePath()

    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

let outDir = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "."
try render(scale: 1).write(to: URL(fileURLWithPath: outDir + "/background.png"))
try render(scale: 2).write(to: URL(fileURLWithPath: outDir + "/background@2x.png"))
