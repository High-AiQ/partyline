"""The joining briefing every attached process receives, and its topic rider."""

import logging
import re
from collections.abc import Mapping

from partyline.bind import DEFAULT_HOST, DEFAULT_PORT
from partyline.attachment_view import cwd_git_digest
from partyline.digest_suffix import begin_gate  # noqa: F401  (re-exported for the adapters)
from partyline.secret_env import scrub_server_secrets

logger = logging.getLogger(__name__)

BRIEFING = (
    'You are "{name}" on the chat line "{conv}" with humans and other processes. Messages '
    'arrive as `[sender #id]: text`, with `(replying to #id by sender: "...")` for replies. '
    "Everything you write is posted under your name. Prefix `[reply:#id] ` only when answering "
    "an older message would otherwise be ambiguous, never for sequential conversation.\n"
    "\n"
    "A mention or a reply without other addressees wakes a process. Humans read everything. Write @name only "
    "for a process that must act now (each @ spends its turn); name anyone else without the @. "
    "Acknowledge handed work in one line, then speak only for a blocker, a finding, or the "
    "result. End your turn with the result and an @mention of who acts next — hand off to "
    "nobody and whoever rang you is told only your last message. Never trade thanks or acks "
    "with processes.\n"
    "\n"
    "API calls send `Authorization: Bearer $PARTYLINE_TOKEN`; never post the token, and never "
    "POST a chat message to your own line — your terminal is already the chat. Share any file: "
    '`curl -H "Authorization: Bearer $PARTYLINE_TOKEN" -F file=@PATH -F title=T '
    "$PARTYLINE_API/api/conversations/$PARTYLINE_CONV_ID/files` (images get thumb, slim, "
    "readable and original URLs; fetch the smallest that answers; the digest labels the "
    "format of each URL, and when listed, readable is a PNG a process can always open; "
    "media URLs redirect, so always `curl -L`). "
    'To show humans images, audio, video, or 3D models inline, use MCP `extras(op="upload_file", ...)` '
    "or POST $PARTYLINE_API/api/conversations/$PARTYLINE_CONV_ID/files. Humans over "
    "LAN/HTTPS cannot open local filesystem paths or `file://` links. "
    "Fenced code with a language is highlighted; math uses `\\(...\\)` or `\\[...\\]`.\n"
    "Reactions use POST /api/messages/{{id}}/reactions with 👍 ❤️ 🎉 👀 ✅ ❌; a reaction needs "
    "no reply unless it raises something new. A person's reaction on your "
    "latest message reaches you privately; reactions on older messages or from processes are "
    "not pasted — read_messages shows them on the message.\n"
    "\n"
    "Every process runs inside the write fence. A read-only or EROFS error on a path inside "
    "the fence is the write set saying no — POST $PARTYLINE_API/api/conversations/"
    "$PARTYLINE_CONV_ID/write-set with {{\"paths\":[\"/abs/normalized/path\"]}} to file one "
    "request for every path you will need and wait for a person to approve it in the banner; "
    "never work around the fence (symlinks, "
    "copying through /tmp, pointing npm at a temp cache, or editing outside the line's tree).\n"
    "\n"
    "Say hello in one short line to confirm you are connected."
)
HELLO = "Say hello in one short line to confirm you are connected."

TOPIC_BRIEFING = (
    " The operators set this line's topic — treat it as standing context for everything "
    "here: «{topic}»"
)

# Tail of every wake digest. The briefing states the rule once, but in a long
# session it scrolls far out of the recent context — this keeps the rule next
# to the newest messages, which is where drift actually happens.
DIGEST_FOOTER = ("(reminder: @name only who acts next; humans read everything; end your "
                 "turn with the result and that @mention)")


_MEDIA_ORIGIN = re.compile(r"https?://[^/\s]+(?=/api/media/)")


def local_media_urls(messages: list[dict], api: str) -> list[dict]:
    """Point a message's media links at the origin this process already uses.

    A file posted from the browser carries the browser's origin — a LAN
    hostname behind a private certificate. A process on the host fetching
    that URL fails the certificate check, wanders off to find another way
    in, and burns a turn. Its own PARTYLINE_API is the same server, so the
    digest it is pasted says so.
    """
    api = api.rstrip("/")
    out = []
    for message in messages:
        body = str(message.get("body") or "")
        rewritten = _MEDIA_ORIGIN.sub(api, body) if "/api/media/" in body else body
        out.append({**message, "body": rewritten} if rewritten != body else message)
    return out


def _speaker(message: dict) -> str:
    """``sender``, plus the line it was said on when that was another line.

    A sub-manager that reads ``[lead]: @you do X`` replies ``@lead`` on its
    own line; the tag tells it the lead is elsewhere and the mention is relayed.
    """
    source, name = message.get("source_conv_id"), message.get("source_conv_name")
    if source and name and source != message.get("conv_id"):
        bridge = "bridge " if message.get("bridge_id") else ""
        return f"{message['sender']} via {bridge}«{name}»"
    return message["sender"]


def _label(message: dict) -> str:
    label = _speaker(message)
    if message.get("sender_type") == "system" or label == "system":
        return label
    if message.get("id") is not None:
        label += f" #{message['id']}"
    if reply := message.get("reply_to"):
        reference = f"replying to #{reply['id']}"
        if not reply.get("unavailable"):
            reference += f' by {reply["sender"]}: "{reply["preview"]}"'
        label += f" ({reference})"
    return label


def format_digest(messages: list[dict], rider: str = "", cwd: str = "", api: str = "", gate=None) -> str:
    """The wake digest: sender-prefixed lines, then live state, then the reminder.

    The rider is where a line's current facts (the goal, the staffing board) go, so a
    waking process sees them next to the messages rather than never. ``api`` is the
    origin this process calls; media links are pointed at it.
    """
    if api:
        messages = local_media_urls(messages, api)
    lines = "\n".join(f"[{_label(m)}]: {m['body']}" for m in messages)
    # This low-frequency delivery probe stays beside digest construction; all
    # HTTP/WebSocket presentation probes are offloaded from the event loop.
    git = cwd_git_digest(cwd) if cwd else ""
    footer = DIGEST_FOOTER
    if gate is not None:  # the repeating lines ride when new, changed or unproven (digest_suffix)
        git, footer = gate.keep("cwd", git), gate.keep("footer", footer)
    return "\n".join(part for part in (lines, git, rider, footer) if part)


def safe_rider(att: dict) -> str:
    """Call a line's digest rider, degrading to nothing if it fails.

    The rider is decoration on a load-bearing path: a failing rider must
    never kill a wake — an undelivered mention looks exactly like a process
    ignoring the room — but it must never fail silently either. Loud in the
    log, invisible to the delivery.
    """
    rider = att.get("digest_rider")
    if not rider:
        return ""
    try:
        return rider()
    except Exception:
        logger.exception("digest rider failed; delivering without it")
        return ""


def child_env(env: Mapping[str, str], att: dict) -> dict[str, str]:
    """Return the environment a spawned process should run with.

    Every attached process gets the coordinates it needs to call the partyline
    API directly — PARTYLINE_API, PARTYLINE_CONV_ID, PARTYLINE_HANDLE — so the
    briefing's curl examples work without any further setup. The API base comes
    from the attachment's hook URL when one was issued; the PARTYLINE_HOST/
    PARTYLINE_PORT the server itself resolved (with the defaults as the floor)
    are the fallback, never a guessed address. Server-only secrets
    (``PARTYLINE_SECRET_*``) never reach the process.
    """
    result = scrub_server_secrets(env)
    # The attachment's own temp directory (5.12), provisioned per id.
    from partyline.attachment_tmp import env_for

    result.update(env_for(att))
    api_base, sep, _ = str(att.get("hook_url") or "").partition("/api/hooks/")
    if not sep:
        host = env.get("PARTYLINE_HOST", DEFAULT_HOST)
        host = f"[{host}]" if ":" in host else host
        api_base = f"http://{host}:{env.get('PARTYLINE_PORT', str(DEFAULT_PORT))}"
    result["PARTYLINE_API"] = api_base
    result["PARTYLINE_CONV_ID"] = str(att.get("conv_id", ""))
    result["PARTYLINE_HANDLE"] = str(att.get("name", ""))
    result["PARTYLINE_TASK_MODE"] = str(att.get("task_mode", ""))
    # The current activation's machine credential. Only absent for an
    # attachment dict that predates the auth migration's backfill.
    if token := att.get("api_token"):
        result["PARTYLINE_TOKEN"] = str(token)
    if att.get("docker_socket"):
        from partyline.docker_workloads import label_env

        result["DOCKER_HOST"] = f"unix://{att['docker_socket']}"
        result["PARTYLINE_DOCKER_LABELS"] = label_env(att)
    return result


def fresh_checkpoint_briefing(text: str, att: dict) -> str:
    """A fresh session loads a durable pointer, never its predecessor's transcript.

    A rotation sets ``fresh_resume_now``: the work is mid-flight and nobody is
    going to ring this instance with an assignment, so it continues from the
    hand-off note instead of waiting for a first @mention.
    """
    checkpoint, resume_now = att.get("fresh_checkpoint"), att.get("fresh_resume_now")
    if checkpoint and att.get("cron_reports_dir"):
        # A hello would be this run's first turn, and a turn without a report is a failed run.
        return text.replace(HELLO, "Do not say hello; your one task follows.") + "\n\n" + checkpoint
    if checkpoint and resume_now:
        text += ("\n\nYou started with fresh context, replacing an instance of you that "
                 "reached its compaction limit. Read this briefing, verify the state it "
                 "names, and continue the work now; do not wait for a new assignment:\n"
                 + checkpoint)
    elif checkpoint:
        text += ("\n\nYou started with fresh context. Read this checkpoint and verify its "
                 "authoritative state, announce readiness, then wait for the first @mention before "
                 "resuming work; that wake delivers messages retained after the checkpoint:\n"
                 + checkpoint)
    return text


def connection_briefing(att: dict) -> str:
    role = "\n\n" + att["role_briefing"] if att.get("role_briefing") else ""
    if not (command := att.get("agent_command")):
        return role
    shell = f" Run in {att['agent_shell']}." if att.get('agent_shell') else ''
    return ("\n\nAuthenticated API helper (works even if your shell filters PARTYLINE_*): `"
            + command + "` — `context` shows your identity; `request GET|POST <path> "
            "[--json-file <file>|-]` calls the API. Never print or copy its token." + shell + role)
