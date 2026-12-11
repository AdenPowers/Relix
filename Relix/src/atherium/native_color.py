"""Apple's own color wheel for the reusable macOS viewer."""

import objc
from Foundation import NSObject
from AppKit import NSColorPanel, NSColor, NSColorSpace, NSWheelModeColorPanel


class AtheriumColorTarget(NSObject):
    def changeColor_(self, sender):
        color = sender.color().colorUsingColorSpace_(NSColorSpace.sRGBColorSpace())
        if color is not None:
            channels = [
                max(0, min(255, round(c * 255)))
                for c in (
                    color.redComponent(),
                    color.greenComponent(),
                    color.blueComponent(),
                )
            ]
            self.callback("#" + "".join(f"{c:02x}" for c in channels))

    changeColor_ = objc.selector(changeColor_, signature=b"v@:@")


def show_wheel(hex_color, callback):
    panel = NSColorPanel.sharedColorPanel()
    panel.setTarget_(None)
    rgb = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    panel.setColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(*rgb, 1.0))
    target = AtheriumColorTarget.alloc().init()
    target.callback = callback
    panel.setTarget_(target)
    panel.setAction_("changeColor:")
    panel.setMode_(NSWheelModeColorPanel)
    panel.setShowsAlpha_(False)
    panel.setContinuous_(True)
    panel.setTitle_("Atherium · Surface color")
    panel.makeKeyAndOrderFront_(None)
    return target
