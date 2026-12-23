use framework "CoreGraphics"
use scripting additions
use framework "Foundation"

on clickAt(x, y)
	set sourceRef to current application's CGEventSourceCreate(current application's kCGEventSourceStateCombinedSessionState)
	set pt to current application's CGPointMake(x, y)
	-- move
	set e to current application's CGEventCreateMouseEvent(sourceRef, current application's kCGEventMouseMoved, pt, 0)
	current application's CGEventPost(current application's kCGHIDEventTap, e)
	delay 0.05
	-- down
	set e to current application's CGEventCreateMouseEvent(sourceRef, current application's kCGEventLeftMouseDown, pt, 0)
	current application's CGEventPost(current application's kCGHIDEventTap, e)
	delay 0.1
	-- up
	set e to current application's CGEventCreateMouseEvent(sourceRef, current application's kCGEventLeftMouseUp, pt, 0)
	current application's CGEventPost(current application's kCGHIDEventTap, e)
	return "clicked"
end clickAt

on run argv
	clickAt((item 1 of argv) as number, (item 2 of argv) as number)
end run
