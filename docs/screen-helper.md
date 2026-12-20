# Native helper

Open **Settings → Computers** to pair a helper, manage automatic updates, or revoke
a computer. Pairing belongs to your account and survives removal of a line. The
helper opens an outbound authenticated WebSocket to Partyline. Pairing alone does
not grant a process access to your desktop or [local tools](local-tools.md).

## Windows installer (prototype)

For a person who should never open a terminal: one download, one double-click, then only native dialogs.
In Partyline's **Computers** dialog, a visitor on Windows sees **Download for Windows**
(the link points at the exact helper version this server ships). Installers are listed on the
[releases page](https://github.com/High-AiQ/partyline/releases). Each is named `PartylineHelper-Setup-<helper version>.exe`
and attached to the `helper-v<helper version>` release, for example
`releases/download/helper-v1.2.0/PartylineHelper-Setup-1.2.0.exe`; there is no fixed-name or `latest` alias, and the
version also shows in the file's Properties → Details. The server builds that URL in one place
(`installer_info` in `partyline/helper_release.py`); the web UI reads it from `GET /api/screen/helper-installer` and a
connecting helper gets the same link in its update message. Linux and macOS visitors keep the `uvx`
commands described below.

1. Open `PartylineHelper-Setup-<version>.exe`. It installs for the current user only (no administrator rights, no UAC
   prompt) to `%LOCALAPPDATA%\Programs\Partyline Helper`, adds a Start-menu entry and an uninstaller
   (Settings → Apps), registers `partyline://` and start-at-login (the same `install` logic as the `uvx`
   route, pointed at the installed exe) and starts the helper.
2. **SmartScreen.** The prototype is not code-signed, so Windows may show "Windows protected your PC".
   Click **More info**, then **Run anyway**. (Edge/Chrome may also ask to keep the download; choose **Keep**.)
   This warning goes away once the installer is signed and has reputation.
3. Back in Partyline click **Pair with installed helper** and answer the dialogs. A round icon appears in the
   system tray.

## Live Desktop Drive on Windows

On Windows build 19041 or later, the floating card and tray offer **Connect**
and **Disconnect**. The helper enables Drive only if Windows can exclude the
card from capture. Drag the card by its background to reposition it.

Connecting streams the full monitor under the pointer at session start.
Keyboard and pointer commands can interact with the entire computer.
The card shows who has control and the current instruction status. A physical
click or key interrupts a directive. Press **Esc twice** within 400 ms to end
the session. See [Desktop Drive](desktop-drive.md) for approval and data flow.

Hold **Ctrl+Space** or **Hold to Talk** to stream microphone audio. Release
both to finish speaking. To change the shortcut, set the environment variable
`PARTYLINE_DRIVE_HOTKEY` before launching the helper, for example to
`ctrl+shift+space`. Pick a shortcut that does not conflict with the foreground
application. Physical keystrokes still reach that application.

## One-time install with uv (Linux, macOS, or Windows with Python)

Run this once on the computer you want to pair, and you never type a helper
command again:

```sh
uvx --from 'partyline[helper] @ git+https://github.com/High-AiQ/partyline.git' partyline-helper install
```

(From a checkout use `uv run --extra helper partyline-helper install`.) Afterwards the
Partyline dialog's **Pair with installed helper** button is a `partyline://pair?...`
link: your OS opens the helper, which asks "Pair this computer with <origin>?" in a
native dialog (a web page can trigger the link, so it never pairs silently), pairs, and
starts the helper in the background. The helper also starts at every login. Nothing
needs administrator rights; everything is per user.

`install` records the exact launch command (`<python> -m partyline_helper`) in
`install.json` next to the credentials. If it detects a temporary `uvx` cache (which
uv may delete), it first runs `uv tool install --force 'partyline[helper] @ git+...'`
and points everything at that stable tool environment instead, and prints that it did so.
It is idempotent: run it again to refresh after moving or upgrading. It prints each
thing it registered and where:

| OS | `partyline://` handler | Start at login | Log |
| --- | --- | --- | --- |
| Windows | `HKCU\Software\Classes\partyline` (uses `pythonw`, no console) | `HKCU\...\Run\PartylineHelper` | `helper.log` in the config dir |
| Linux | `~/.local/share/applications/partyline-helper.desktop` (`MimeType=x-scheme-handler/partyline`) + `xdg-mime default` | `~/.config/autostart/partyline-helper.desktop` | same |
| macOS | **not supported in phase 1** (receiving a URL needs a signed `.app` bundle); use the copyable commands | LaunchAgent `~/Library/LaunchAgents/io.partyline.helper.plist` | same |

`partyline-helper uninstall` removes exactly those entries and `install.json`, and
leaves pairing credentials alone (`unpair` deletes those). A tool installed by
`uv tool install` is removed with `uv tool uninstall partyline`.

Links are `partyline://pair?server=<origin>&code=<8 hex digits>[&name=<text>]` and
`partyline://run`. `partyline-helper open <url>` (what the OS calls) accepts nothing else:
the server must be an explicit `http(s)` origin (HTTP only on a private LAN, as for
`pair`), the code must be the 8-hex-digit format, unknown or repeated parameters are
rejected, and the URL is never passed through a shell. Only one helper runs per user (a
lock file and `run.pid` under the config dir): a second `run` or `partyline://run` exits cleanly, and
a new pairing replaces the credentials and restarts the running helper. Rejected links
and failed pairings show a short native message; details go to `helper.log`.

## Manual commands (fallback)

From a checkout:

```sh
uv run --extra helper partyline-helper pair https://partyline.example YOUR-CODE --name "My desktop"
uv run --extra helper partyline-helper monitors
uv run --extra helper partyline-helper run
```

Without a checkout (use the same prefix for each command):

```sh
uvx --from 'partyline[helper] @ git+https://github.com/High-AiQ/partyline.git' partyline-helper pair https://partyline.example YOUR-CODE
uvx --from 'partyline[helper] @ git+https://github.com/High-AiQ/partyline.git' partyline-helper run
```

Pairing codes are 8 hexadecimal digits. Create a short-lived pairing code in Settings → Computers first. Pairing
claims that code and stores the server origin, device ID, device name and token.
The helper never prints the token. HTTPS is the default when the scheme is omitted.
Explicit HTTP is accepted only for private LAN addresses and prints an unencrypted
transport warning. Certificate verification failures print the host and verification
reason, then exit without reconnecting; fix the certificate before retrying. Use
HTTPS on any network you do not fully trust.

Credentials live at `$XDG_CONFIG_HOME/partyline/helper.json` (default
`~/.config/partyline/helper.json`) on POSIX, mode 0600; on Windows they live in
`~/AppData/Local/Partyline/helper.json` under your profile's default ACL.
`partyline-helper unpair` deletes the local credential. Also revoke the device in
Partyline to invalidate existing copies; revocation disconnects the running helper.


## Walkthroughs

On a computer with a connected Windows helper, choose **Record a walkthrough**
in the composer. Select a computer and monitor. You can adjust the recording area in pixels before approving the request locally.
The helper uses Windows Graphics Capture for the window at the centre of the
selected rectangle. Keep the intended content there. The browser records your
voice and sends selected frames and narration together when you stop.
Cancel or press Escape to discard the recording. See [privacy limits](security.md#screen-helper-pairing).

The helper shows a local dialog when running in the background. In a terminal,
answer the consent prompt after the one-second input guard. Silence declines
after one minute. The optional run flag --yes accepts all walkthrough requests
automatically. Local tools still require separate consent. Stop capture from the
tray or type s and press Enter in the terminal.

## Helper versions and updates

The helper reports its version and automatic update preference on connection.
The server sends release information on connection and publication. Automatic
installation is opt-in on Windows. The helper verifies the download, ends active
sessions and launches the installer. The update supervisor waits for the new
helper to reconnect and rolls back on failure. Reinstall manually to update
other platforms.

Each helper release has a separate version in partyline_helper/__init__.py. CI
builds the Windows installer and checksum for the corresponding helper tag.
The Windows tray and Settings → Computers show available updates. You can
change the automatic update preference while a computer is offline. The server
sends the pending choice when the helper reconnects and records changes in
the helper update audit.

With the setting enabled, a connection's update announcement makes one attempt.
If the installer or checksum is missing (404), nothing happens: the release has not
been published yet. Other transient download failures can be tried on the next connection or
published-release event, without a timer. There is no polling, sleep loop, retry timer, or added background
watcher. After both release assets exist, the captain makes one authenticated
`POST /api/screen/helper-release-published` with `{"version":"<helper-version>"}`.
Only a person or the root captain can announce the server's helper version. This
push reaches computers connected before the installer finished building. CI can
make the same call when `PARTYLINE_RELEASE_API` and `PARTYLINE_RELEASE_TOKEN` are
configured as a repository variable and secret; keep the credential out of logs.

The helper waits for the server to acknowledge the update before stopping
walkthrough capture and local tool sessions. Pairing credentials stay in place.
Each version has its own folder, keeping the previous executable available
for rollback. The supervisor waits for both installation and reconnection.
On failure it restores the previous registration and starts the old helper.
The helper remembers the failed version to avoid an automatic retry loop.
