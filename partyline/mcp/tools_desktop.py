"""Fixed home-line desktop operations."""

from urllib.parse import quote

from ..desktop_drive_uia import budget_snapshot, compact_snapshot
from .desktop_format import default_formatter, extract_raw_document_url

OPERATIONS = {"desktop_request": "request", "desktop_drive": "drive", "desktop_look": "look",
              "desktop_act": "act", "desktop_find": "find", "desktop_release": "release"}
DRIVE_MAX_TURNS = 6
MIN_UIA_ELEMENTS_TO_OMIT_IMAGE = 3
UIA_IMAGE_OMITTED = "UIA controls returned; pass include_image=true or call desktop_look if you need pixels"


CROP_CENTER = ("Crop centered on (x, y) in full-screen pixels (NOT top-left corner): {x, y, width, height} "
               "crops [x - width/2 .. x + width/2, y - height/2 .. y + height/2].")


def _crop_schema(description):
    return {
        "type": "object",
        "description": f"{CROP_CENTER} {description}",
        "properties": {
            "x": {"type": "integer", "minimum": 0, "description": "CENTER x of the box, not its left edge"},
            "y": {"type": "integer", "minimum": 0, "description": "CENTER y of the box, not its top edge"},
            "width": {"type": "integer", "minimum": 1}, "height": {"type": "integer", "minimum": 1},
        },
        "required": ["x", "y", "width", "height"],
        "additionalProperties": False,
    }


def tool_list():
    def tool(name, description, properties, required):
        return {"name": name, "description": description, "inputSchema": {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False}}

    crop = _crop_schema(
        "Center it on just the relevant window, form, table or region. Preferred over a full-screen "
        "screenshot: saves image tokens and keeps small text sharp."
    )
    elements = {"include_elements": {"type": "boolean", "default": True, "description":
                "Windows UI Automation controls as compact one-line strings, "
                'Role "Name" (cx,cy) with exact click coordinates; pass false when you only need pixels.'},
                "max_elements": {"type": "integer", "minimum": 1, "maximum": 250, "default": 120}}
    return [
        tool("desktop_request", "Request exclusive desktop control and wait for private human approval.", {
            "reason": {"type": "string", "minLength": 1, "maxLength": 500},
            "device_id": {"type": "string"}}, ["reason"]),
        tool("desktop_drive", "Secondary visual/delegated path for non-UIA/canvas screens or messy "
             "visual steps where desktop_look + desktop_act UIA controls are insufficient; prefer "
             "desktop_look(include_image=false) + desktop_act first for standard UIA-backed work. "
             "Delegate a narrow, single-purpose, single-step or single-screen sub-goal to the "
             "UIA+vision executor (default max_turns=6, max 12). "
             "Instructions MUST be a single short line (<=280 chars, no newlines): break multi-screen "
             "workflows or multi-tab checklists into sequential desktop_drive calls—one dialog, tab "
             "action, or form section per call—rather than mega-drives. "
             "Good (one action per call): \"Switch to the Reports tab\", \"Click Settings\", "
             "\"Type 'draft' into the Search box\", \"Scroll down to the Billing section\". "
             "Bad (compound — split into sequential calls): \"Open Settings, scroll to Billing, and "
             "click Export\". Action/write steps (read_only=false, default) run the Decision Model "
             "for step_done and mid_batch_replan (skip_step_eval=false); read_only=true defaults to "
             "skip_step_eval=true for extracted summary/notes (explicit skip_step_eval overrides "
             "both). Reply carries summary, notes, and landing window/controls. Use desktop_look / "
             "desktop_act for UIA workflows, pixel checks, controls that ignore clicks, or "
             "high-stakes actions (payments, deletes, launches). A person can interrupt.", {
                 "instruction": {"type": "string", "minLength": 1, "maxLength": 280, "description":
                     "One short single-line step (<=280 chars, no newlines); split multi-step specs "
                     "into sequential desktop_drive calls. Good: \"Click Settings\" / \"Type 'draft' "
                     "into the Search box\"; Bad (compound): \"Open Settings, scroll to Billing, "
                     "and click Export\"."},
                 "timeout_s": {"type": "integer", "minimum": 1, "maximum": 600},
                 "max_turns": {"type": "integer", "minimum": 1, "maximum": 12, "default": DRIVE_MAX_TURNS,
                               "description": "Planner turns before the sub-goal is cut off."},
                 "read_only": {"type": "boolean", "default": False, "description":
                     "Inspect, navigate and extract only: typing, dragging and non-navigation keys are "
                     "refused. Clicks still run, so it is a guardrail rather than a sandbox."},
                 "skip_step_eval": {"type": "boolean", "description":
                     "Override post-action Decision Model completion checks (step_done). Defaults to "
                     "false for action/write steps (read_only=false) so the Decision Model runs both "
                     "step_done and mid_batch_replan; defaults to true for read_only=true so the "
                     "planner writes extracted data into summary/notes. For pure-navigation read_only=true "
                     "steps where the caller reads the returned elements, pass skip_step_eval=false for "
                     "fast step_done exit. Explicit true or false wins."},
                 "include_final_elements": {"type": "boolean", "default": True, "description":
                     "Return notes plus the landing window and UIA controls."},
             }, ["instruction"]),
        tool("desktop_look", "See your approved desktop: UI Automation controls with text and exact "
             "(cx, cy) click coordinates, plus an optional screenshot. Also returns recent human clicks "
             "and chat. Prefer a tight crop={x,y,width,height}, where (x, y) is the CENTER of the box (NOT "
             "the top-left corner), around the window, form, table or region you are inspecting instead of "
             "a full-screen screenshot: fewer image tokens and sharper small text. Pass "
             "include_image=false when the UIA elements already give the text and (cx, cy) click "
             "coordinates you need. If elements_truncated is true and a target control is missing from "
             "elements, call desktop_find(query=...) (searches up to 250 controls with zero image "
             "tokens) or retry desktop_look(include_image=false, max_elements=250) before taking a "
             "cropped screenshot. Read-only.", {
                 "crop": crop,
                 "include_image": {"type": "boolean", "default": True, "description":
                     "Attach a screenshot (default true). Pass false once you know the layout and only "
                     "need updated UIA control text/coordinates (saves tokens)."},
                 **elements}, []),
        tool("desktop_act", "Primary fast path for standard UIA-backed desktop work: inspect with "
             "desktop_look(include_image=false) and batch up to 12 deterministic UIA steps (e.g. "
             "click_element, type_text, wait_for) in one call instead of one action per turn. All "
             "steps are validated first and run in order; guard_divergence (default true) aborts "
             "remaining queued steps and returns fresh controls if an unexpected modal or major "
             "screen shift interrupts the batch. Prefer click_element ({name, role?, index?, exact?, "
             "button?, double?, crop?}) over raw (x, y) clicks and wait_for ({text?, gone?, "
             "url_contains?, role?, timeout_ms?}) over blind waits. By default (include_image "
             "omitted), returns UIA controls (or a compact diff on the same page) without a "
             "screenshot when UIA controls are available (attaches pixels on non-UIA/canvas "
             "screens); pass include_image=true for pixels, include_image=false to skip pixels, or "
             "look_after=false between chained batches. For a small visual check, pass "
             "crop={x,y,width,height} or desktop_look(crop={x,y,width,height}) over a full-screen "
             "screenshot, with (x, y) the CENTER of the box (NOT top-left corner). "
             "If elements_truncated is true and a target control is missing from elements, call "
             "desktop_find(query=...) (searches up to 250 controls with zero image tokens) or "
             "desktop_look(include_image=false, max_elements=250) before taking a cropped screenshot. "
             "Use desktop_drive for non-UIA/canvas screens or messy visual steps. "
             "Names: click_element, wait_for, click, double_click, move, drag, scroll, type_text, "
             "press_key, hold_key, release_key, wait, key_burst, set_keys, move_relative, overlay, "
             "clear_overlay, say. A person can interrupt.", {
                 "actions": {"type": "array", "minItems": 1, "maxItems": 12, "description":
                     "Batch up to 12 related steps (e.g. click_element, type_text, wait_for) "
                     "to run in order in one call instead of one action per turn.",
                     "items": {
                         "type": "object",
                         "properties": {"name": {"type": "string"}, "args": {"type": "object"}},
                         "required": ["name"], "additionalProperties": False}},
                 "guard_divergence": {"type": "boolean", "default": True, "description":
                     "Automatically abort remaining queued steps and return fresh controls if an "
                     "unexpected modal or major screen shift interrupts the batch (default true). "
                     "Pass false to run without mid-batch visual checks."},
                 "look_after": {"type": "boolean", "default": True, "description":
                     "Inspect UIA controls/frame after the batch (default true). Pass false between "
                     "chained action batches to skip the intermediate look."},
                 "include_image": {"type": "boolean", "description":
                     "Omit to skip re-attaching a screenshot when UIA controls are available (falls back "
                     "to attaching pixels on canvas/game/non-UIA screens); pass true to force pixels or "
                     "false to skip pixels."},
                 "crop": crop,
                 "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
                 **elements}, ["actions"]),
        tool("desktop_find", "Search up to 250 visible accessibility controls by text/role with zero "
             "image tokens: use when a desktop_look/desktop_act snapshot has elements_truncated=true "
             "and a target control is missing from elements (or call "
             "desktop_look(include_image=false, max_elements=250)) before taking a cropped "
             "screenshot. Returns matching compact controls in matches with exact (cx, cy) "
             "coordinates.", {
                 "query": {"type": "string", "minLength": 1, "maxLength": 200, "description":
                     "Text to match against control name or value."},
                 "role": {"type": "string", "maxLength": 64, "description":
                     "Optional UIA role filter (e.g. Button, Edit, Link, Tab)."},
                 "exact": {"type": "boolean", "default": False, "description":
                     "Require an exact text match instead of substring match."},
                 "crop": _crop_schema(
                     "Optional region to restrict the control search."),
                 "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20, "description":
                     "Maximum number of matching controls to return."},
             }, ["query"]),
        tool("desktop_release", "Release your exclusive desktop grant.", {}, []),
    ]


MAX_IMAGE_BYTES = 1_300_000  # the MCP client caps a response at 2 MiB, base64 included


def call(client, name, args):
    path = f"/api/conversations/{quote(client.home, safe='')}/desktop/{OPERATIONS[name]}"
    if name == "desktop_drive":
        payload = {"max_turns": DRIVE_MAX_TURNS, "include_final_elements": True, **args}
        return client.request("POST", path, payload, timeout=args.get("timeout_s", 240) + 10)
    if name == "desktop_find":
        return client.request("POST", path, {**args, "compact": True})
    if name in ("desktop_look", "desktop_act"):
        auto_omit = name == "desktop_act" and "include_image" not in args
        payload = {**args, "max_image_bytes": MAX_IMAGE_BYTES, "compact": True}
        timeout = args.get("timeout_s", 60) + 15 if name == "desktop_act" else 30
        return with_image(
            client.request("POST", path, payload, timeout=timeout),
            auto_omit_image=auto_omit,
            op=name,
            explicit_image=args.get("include_image") is True,
            explicit_elements=args.get("include_elements") is True,
            cropped=bool(args.get("crop")),
        )
    result = client.request("POST", path, args)
    if name in ("desktop_request", "desktop_release"):
        default_formatter.clear_active_session()
    return result


def _has_rich_uia(value):
    elements = value.get("elements")
    return (isinstance(elements, list)
            and len(elements) >= MIN_UIA_ELEMENTS_TO_OMIT_IMAGE
            and not value.get("elements_error"))


def with_image(value, *, auto_omit_image=False, op=None, explicit_image=False,
               explicit_elements=False, cropped=False):
    """Hand the JPEG to the MCP server as an image block, keeping base64 out of the JSON text."""
    if isinstance(value, dict):
        image = value.pop("image_b64", None)
        raw_doc_url = extract_raw_document_url(value)
        compact_snapshot(value)
        default_formatter.trim_noise(value, op=op)
        budget_snapshot(value)
        rich_uia = _has_rich_uia(value)
        default_formatter.format_elements(
            value,
            op=op,
            explicit_image=explicit_image,
            explicit_elements=explicit_elements,
            cropped=cropped,
            document_url=raw_doc_url,
        )
        if auto_omit_image and rich_uia:
            value["image_omitted"] = UIA_IMAGE_OMITTED
            return value
        if isinstance(image, str) and image:
            value["_mcp_image"] = {"data": image, "mimeType": "image/jpeg"}
    return value
