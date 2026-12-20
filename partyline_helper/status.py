"""What the helper is doing, for the tray icon: offline, paired (idle), recording or running tools.

Setters may run on any thread; listeners are called on the setter's thread. `stop_share` and `quit` are
thread-safe callbacks the running session and runner register so the tray can act on them.
"""
import contextlib

LABELS = {"offline": "Not connected to Partyline", "paired": "Paired with Partyline",
          "sharing": "Sharing part of your screen",
          "tools": "An agent is running a local tool session"}


class Status:
    def __init__(self):
        self.state = "offline"
        self.update = None
        from .update_preferences import enabled
        self.auto_update = enabled()
        self.auto_update_toggle = None
        self.notified_updates = set()
        self.when_ready = None  # run once, when the helper first reaches the server
        self.listeners, self.attention_listeners = [], []
        self.stop_share = self.quit = self.stop_tools = None
        self.drive_active, self.drive_toggle = False, None
        self.tools_active = False
        self.checks_active, self.stop_checks = False, None

    @property
    def label(self):
        return LABELS[self.state]

    def ready(self):
        ready, self.when_ready = self.when_ready, None
        if ready:
            with contextlib.suppress(Exception):  # a notice must never stop the helper
                ready()

    def set(self, state):
        if state != self.state:
            self.state = state
            self.changed()

    def changed(self):
        """Tell the tray to redraw (also when only a menu item's availability changed)."""
        for listener in list(self.listeners):
            with contextlib.suppress(Exception):  # a broken tray must never end a share
                listener(self.state)

    def attention(self, text):
        """A prompt needs an answer: the tray can raise a balloon if the dialog is hidden."""
        for listener in list(self.attention_listeners):
            with contextlib.suppress(Exception):
                listener(text)

    def set_update(self, update):
        version, url = update.get("version"), update.get("url")
        valid = update.get("available") and isinstance(version, str) and isinstance(url, str)
        self.update = (version, url) if valid else None
        self.changed()
        if self.update and version not in self.notified_updates:
            self.notified_updates.add(version)
            self.attention(f"Partyline Helper update available ({version})")

    def request_stop_share(self):
        if self.stop_share:
            self.stop_share()

    def request_stop_tools(self):
        if self.stop_tools:
            self.stop_tools()

    def request_stop_checks(self):
        if self.stop_checks:
            self.stop_checks()

    def request_quit(self):
        if self.quit:
            self.quit()

    def request_auto_update(self, value):
        if self.auto_update_toggle:
            self.auto_update_toggle(value)
        else:
            from .update_preferences import set_enabled
            self.auto_update = set_enabled(value)
            self.changed()
