import CoreGraphics
import Foundation

// 用法: tap_pid <x> <y> <pid> —— 定向左键点击。
// 关键：CGEvent 设置 kCGEventTargetUnixProcessID(=40) 后，窗口服务器把事件
// 路由给目标进程（Simulator）而不是按前台焦点路由——不弹前台也能收到。
let args = CommandLine.arguments
guard args.count >= 4, let x = Double(args[1]), let y = Double(args[2]), let pidNum = Int32(args[3]) else {
    FileHandle.standardError.write("usage: tap_pid <x> <y> <pid>\n".data(using: .utf8)!)
    exit(2)
}
let kTargetUnixProcessID = CGEventField(rawValue: 40)!
let point = CGPoint(x: x, y: y)
let source = CGEventSource(stateID: .combinedSessionState)
for (type, delaySec) in [(CGEventType.mouseMoved, 0.06), (CGEventType.leftMouseDown, 0.12), (CGEventType.leftMouseUp, 0.0)] {
    guard let event = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: point, mouseButton: .left) else {
        FileHandle.standardError.write("event create failed\n".data(using: .utf8)!)
        exit(1)
    }
    event.setIntegerValueField(kTargetUnixProcessID, value: Int64(pidNum))
    event.post(tap: .cghidEventTap)
    usleep(useconds_t(delaySec * 1_000_000))
}
