"""Reuse host materials, with a standalone Qt fallback for the Atherium package."""

try:
    from personal_intelligence.glass import GlassFrame
    from personal_intelligence.appearance import palette
    from personal_intelligence.native_icons import apply_icon
except ImportError:
    from PySide6.QtWidgets import QFrame

    class GlassFrame(QFrame):
        pass

    def palette(accent="#ffffff", mode="dark"):
        light = mode == "light"
        return {
            "ink": "#18232e" if light else "#eef1f7",
            "raised": "#dfe7ef" if light else "#26313c",
            "secondary": "#627282" if light else "#9baabd",
            "light": light,
        }

    def apply_icon(button, name, color=None, text=None):
        if text is not None:
            button.setText(text)
        elif name == "arrow.up":
            button.setText("↑")
