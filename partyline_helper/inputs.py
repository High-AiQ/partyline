"""Local tools emergency stop key listener."""
import ctypes
import sys

PERMISSION = ("macOS: open System Settings > Privacy & Security, enable your terminal or Python under "
              "both Accessibility and Input Monitoring, then quit and reopen it.")


def trusted():
    if sys.platform != "darwin":
        return True
    services = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    services.AXIsProcessTrusted.restype = ctypes.c_bool
    return bool(services.AXIsProcessTrusted())


# X11 keysyms pynput reports as unnamed KeyCodes: the standard keymap turns Shift+Tab into
# ISO_Left_Tab (/usr/share/X11/xkb/symbols/pc: <TAB> [Tab, ISO_Left_Tab]).
UNNAMED_VK = {0xFE20: "tab"}


def key_name(key):
    """Normalize a pynput key for the local tools listener (ctrl_l -> ctrl, cmd -> meta)."""
    name = getattr(key, "name", None)
    if name is None:
        char = getattr(key, "char", None)
        if char:
            return char.lower()
        return UNNAMED_VK.get(getattr(key, "vk", None), "unknown")
    name = name.removesuffix("_l").removesuffix("_r").removesuffix("_gr")
    return "meta" if name == "cmd" else name


class Inputs:
    def __init__(self):
        if not trusted():
            raise RuntimeError("Local tools need permission. " + PERMISSION)
        from pynput import keyboard
        self.keyboard_module = keyboard
        self.listener = None

    def listen(self, on_key):
        listener = self.keyboard_module.Listener(
            on_press=lambda key, injected: on_key(key_name(key), bool(injected), True),
            on_release=lambda key, injected: on_key(key_name(key), bool(injected), False))
        listener.start()
        self.listener = listener
        listener.wait()
        if not getattr(listener, "IS_TRUSTED", True) or not listener.is_alive():
            raise RuntimeError("The kill-switch key listener could not start. " + PERMISSION)

    def stop(self):
        listener, self.listener = self.listener, None
        if listener:
            listener.stop()
