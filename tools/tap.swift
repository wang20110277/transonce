import CoreGraphics
import Foundation

// 用法: tap.swift <x> <y> —— 在屏幕坐标 (x, y) 合成一次左键点击。
// 移动预览交互注入：镜像模式点击 → 后端换算成 Simulator 窗口屏幕坐标 → 本工具合成事件。
// （simctl 无触控子命令、System Events click at 不注入 Simulator 屏幕——实测 2026-12-23 只有 CGEvent 路通。）
let args = CommandLine.arguments
guard args.count >= 3, let x = Double(args[1]), let y = Double(args[2]) else {
    FileHandle.standardError.write("usage: tap.swift <x> <y>\n".data(using: .utf8)!)
    exit(2)
}
let point = CGPoint(x: x, y: y)
let source = CGEventSource(stateID: .combinedSessionState)
for (type, delaySec) in [(CGEventType.mouseMoved, 0.05), (CGEventType.leftMouseDown, 0.1), (CGEventType.leftMouseUp, 0.0)] {
    guard let event = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: point, mouseButton: .left) else {
        FileHandle.standardError.write("event create failed\n".data(using: .utf8)!)
        exit(1)
    }
    event.post(tap: .cghidEventTap)
    usleep(useconds_t(delaySec * 1_000_000))
}
