"""Convert authorized local media links in agent messages to durable uploads."""

import asyncio
import logging
import os
from pathlib import Path
import re
import stat
import tempfile
from urllib.parse import urlsplit
from urllib.request import url2pathname

from markdown_it import MarkdownIt

from .fence_protect import database_paths
from .media_files import MAX_FILE_BYTES, MAX_FILES_PER_POST, prepared_files
from .task_workspaces import workspaces
from .write_set_routes import list_write_grants

log = logging.getLogger(__name__)
IMAGE = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.avif', '.bmp'}
EXTENSIONS = IMAGE | {'.wav', '.mp3', '.ogg', '.flac', '.m4a', '.opus', '.aac',
                      '.mp4', '.webm', '.mov', '.m4v', '.mkv', '.glb', '.gltf'}
SENSITIVE = {'.git', '.ssh', '.gnupg', '.aws', '.env', 'auth.json', 'agent-connections'}
LINK_START = re.compile(r'!?\[[^\]\n]*\]\(')
MARKDOWN = MarkdownIt('commonmark')


def destinations(body):
    """Find inline link target spans, including balanced destination parentheses."""
    position = 0
    while match := LINK_START.search(body, position):
        start = match.end()
        cursor = start
        depth = 0
        if cursor < len(body) and body[cursor] == '<':
            end = body.find('>', cursor + 1)
            if end >= 0 and end + 1 < len(body) and body[end + 1] == ')':
                yield start, end + 1, body[start + 1:end]
                position = end + 2
                continue
        else:
            while cursor < len(body) and not body[cursor].isspace():
                char = body[cursor]
                if char == '(':
                    depth += 1
                elif char == ')':
                    if not depth:
                        if cursor > start:
                            yield start, cursor, body[start:cursor]
                        position = cursor + 1
                        break
                    depth -= 1
                cursor += 1
            else:
                position = start
                continue
            continue
        position = start


def links(body):
    """Yield local media targets outside Markdown code blocks and spans."""
    masked = list(body)
    lines = body.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    for token in MARKDOWN.parse(body):
        if token.type in ('fence', 'code_block') and token.map:
            start, end = (offsets[line] for line in token.map)
            masked[start:end] = ' ' * (end - start)
    for code in re.finditer(r'(`+)(?!`)(.*?)(?<!`)\1(?!`)', ''.join(masked), re.DOTALL):
        masked[code.start():code.end()] = ' ' * (code.end() - code.start())
    for start, end, target in destinations(''.join(masked)):
        if target.startswith('file://'):
            try:
                uri = urlsplit(target)
                if uri.netloc not in ('', 'localhost') or uri.query or uri.fragment:
                    continue
                path = url2pathname(uri.path)
            except (ValueError, UnicodeError):
                continue
        elif os.path.isabs(target) and not target.startswith('/api/media/'):
            path = target
        else:
            continue
        if Path(path).suffix.lower() in EXTENSIONS:
            yield start, end, path


def inside(path, root):
    try:
        return os.path.commonpath((path, root)) == root
    except ValueError:
        return False


def validate_path(db, att, conv_id, path):
    """Validate every source path before opening or reusing an upload."""
    resolved = os.path.realpath(path)
    if any(part.lower() in SENSITIVE or part.lower().endswith('.agent-connections')
           for part in Path(resolved).parts) or any(
               part.lower() in SENSITIVE or part.lower().endswith('.agent-connections')
               for part in Path(os.path.abspath(path)).parts):
        raise ValueError('sensitive path')
    if Path(resolved).suffix.lower() not in EXTENSIONS:
        raise ValueError('non-media source')
    if resolved in {os.path.realpath(p) for p in database_paths(db)}:
        raise ValueError('database path')
    roots = [att.get('cwd')] + [r['path'] for r in workspaces(db, conv_id)]
    roots += [r['path'] for r in list_write_grants(db, conv_id)]
    roots = [os.path.realpath(root) for root in roots if root and os.path.isabs(root)]
    lexical = os.path.abspath(path)
    if any(inside(lexical, root) for root in roots) and not any(
        inside(resolved, root) for root in roots
    ):
        raise ValueError('symlink escapes authorized root')
    temps = [os.environ.get('PARTYLINE_TMP_BASE'), tempfile.gettempdir(), '/var/tmp']
    temps = [os.path.realpath(root) for root in temps if root and os.path.isabs(root)]
    allowed = any(inside(resolved, root) for root in roots)
    temp = any(inside(resolved, root) for root in temps)
    if not allowed and not temp:
        raise ValueError('outside authorized roots')
    info = os.lstat(resolved)
    if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES
            or (not allowed and hasattr(os, 'getuid') and info.st_uid != os.getuid())):
        raise ValueError('unsafe file')
    return resolved, info, allowed


def read_file(db, att, conv_id, path):
    """Read an authorized regular file after binding its identity to the descriptor."""
    resolved, info, allowed = validate_path(db, att, conv_id, path)
    flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
             | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0))
    fd = os.open(resolved, flags)
    try:
        current = os.fstat(fd)
        if (not stat.S_ISREG(current.st_mode) or current.st_size > MAX_FILE_BYTES
                or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)
                or os.path.realpath(path) != resolved
                or (not allowed and hasattr(os, 'getuid') and current.st_uid != os.getuid())):
            raise ValueError('file changed during read')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ValueError('file too large')
        item = prepared_files([(data, os.path.basename(resolved), None)])[0]
        if Path(resolved).suffix.lower() in IMAGE and item.kind != 'image':
            raise ValueError('invalid image')
        return item
    finally:
        os.close(fd)


def convert(runtime, att_id, conv_id, msg):
    body = msg['body']
    candidates = list(links(body))
    att = runtime.db.get_attachment(att_id)
    if not candidates or not att:
        return False, False
    found = {}
    replacements = []
    failed = False
    for start, end, path in candidates:
        try:
            key, _, _ = validate_path(runtime.db, att, conv_id, path)
            if key not in found:
                if len(found) >= MAX_FILES_PER_POST:
                    raise ValueError('too many files')
                item = read_file(runtime.db, att, conv_id, path)
                refs = runtime.media.store(conv_id, msg['id'], [item], None, None)
                found[key] = next(ref for ref in refs if ref.id not in
                                  {value.id for value in found.values()})
            ref = found[key]
            variant = 'slim' if ref.kind == 'image' and ref.slim else 'original'
            replacements.append((start, end, f'/api/media/{ref.id}/{variant}'))
        except Exception:
            failed = True
    for start, end, target in reversed(replacements):
        body = body[:start] + target + body[end:]
    changed = bool(replacements)
    if changed:
        with runtime.db.lock:
            runtime.db.conn.execute('UPDATE messages SET body=? WHERE id=?', (body, msg['id']))
            runtime.db.conn.commit()
        msg['body'] = body
        msg['files'] = runtime.media.for_message(msg['id'])
    return changed, failed


async def convert_safely(runtime, att_id, conv_id, owner, msg):
    try:
        changed, failed = await asyncio.to_thread(convert, runtime, att_id, conv_id, msg)
        notified = getattr(runtime, '_media_inline_notified', set())
        key = (att_id, owner)
        att = runtime.db.get_attachment(att_id)
        success_notice = changed and key not in notified
        if att and att.get('runtime_owner') == owner and (failed or success_notice):
            if success_notice:
                notified.add(key)
                runtime._media_inline_notified = notified
            from .mention_relay import post_private
            text = ('Local media links were converted to inline uploads. ' if success_notice else '')
            if failed:
                text += 'Some local media links could not be uploaded. '
            await post_private(runtime, conv_id, 'system', 'system',
                               f"@{att['name']} {text}Humans cannot open local paths; use MCP "
                               '`extras(op="upload_file", ...)` or POST '
                               '/api/conversations/$PARTYLINE_CONV_ID/files next time.',
                               audience=att_id, private=True)
    except Exception:
        log.exception('Inline media conversion failed')
