import base64
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from partyline.db import Db
from partyline.media import MediaStore
from partyline.media_inline import inside, links, read_file
from partyline.runtime import ChatRuntime

PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII='
)


class InlineTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = Db(str(self.root / 'partyline.db'))
        self.db.create_conversation('line', 'Line', captain_mode='orchestrator')
        self.db.add_attachment('att', 'line', 'worker', 'fake', ['fake'], str(self.root), 'owner')
        self.db.set_attachment_status('att', 'running', 'owner')
        self.runtime = ChatRuntime(self.db, MediaStore(self.db, self.root / 'store'))
        self.runtime.broadcast = AsyncMock()
        self.runtime.route_mentions = AsyncMock()

    def symlink(self, link, target):
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'symlink creation unavailable: {exc}')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    async def test_upload_and_reminder(self):
        path = self.root / 'sound.mp3'
        path.write_bytes(b'audio')
        body = f'[one]({path.as_uri()}) [two](<{path}>)'
        with patch('partyline.mention_relay.post_private', new_callable=AsyncMock) as tell:
            await self.runtime.post_callback('att', 'line', 'owner', route=False)('worker', 'agent', body)
            await self.runtime.post_callback('att', 'line', 'owner', route=False)('worker', 'agent', body)
        self.assertEqual(tell.await_count, 1)
        event = self.runtime.broadcast.await_args.args[1].message
        self.assertEqual(len(event.files), 1)
        self.assertEqual(event.body.count('/api/media/'), 2)
        row = self.db._exec('SELECT body FROM messages WHERE id=?', (event.id,)).fetchone()
        self.assertEqual(row['body'], event.body)

    async def test_denied_and_invalid(self):
        path = self.root / '.ssh' / 'image.png'
        path.parent.mkdir()
        path.write_bytes(PNG)
        invalid = self.root / 'bad.png'
        invalid.write_bytes(b'invalid')
        body = f'[secret]({path}) [bad]({invalid}) [missing]({self.root}/missing.png)'
        with patch('partyline.mention_relay.post_private', new_callable=AsyncMock) as tell:
            await self.runtime.post_callback('att', 'line', 'owner', route=False)('worker', 'agent', body)
        self.assertEqual(self.runtime.broadcast.await_args.args[1].message.body, body)
        tell.assert_awaited_once()

    async def test_image_model_and_human(self):
        from PIL import Image

        image = self.root / 'image with space.png'
        Image.new('RGB', (2, 2)).save(image)
        model = self.root / 'model.glb'
        model.write_bytes(b'model')
        body = f'![image](<{image.as_uri()}>) [model]({model})'
        with patch('partyline.mention_relay.post_private', new_callable=AsyncMock):
            await self.runtime.post_callback('att', 'line', 'owner', route=False)(
                'worker', 'agent', body)
            event = self.runtime.broadcast.await_args.args[1].message
            self.assertEqual({f.kind for f in event.files}, {'image', 'model'})
            self.assertIn('/slim', event.body)
            self.assertIn('/original', event.body)
            await self.runtime.post_callback('att', 'line', 'owner', route=False)(
                'worker', 'human', body)
            self.assertEqual(self.runtime.broadcast.await_args.args[1].message.body, body)

    async def test_over_limit(self):
        paths = [self.root / f'{i}.mp3' for i in range(7)]
        for path in paths:
            path.write_bytes(b'audio')
        body = ' '.join(f'[audio]({path})' for path in paths)
        with patch('partyline.mention_relay.post_private', new_callable=AsyncMock) as tell:
            await self.runtime.post_callback('att', 'line', 'owner', route=False)(
                'worker', 'agent', body)
        event = self.runtime.broadcast.await_args.args[1].message
        self.assertEqual(len(event.files), 6)
        self.assertIn(str(paths[-1]), event.body)
        tell.assert_awaited_once()

    async def test_symlink_escape_and_database(self):
        cwd = self.root / 'cwd'
        cwd.mkdir()
        outside = self.root / 'outside.mp3'
        outside.write_bytes(b'audio')
        escape = cwd / 'escape.mp3'
        self.symlink(escape, outside)
        database = cwd / 'database.png'
        self.symlink(database, self.root / 'partyline.db')
        self.db._exec('UPDATE attachments SET cwd=? WHERE id=?', (str(cwd), 'att'))
        body = f'[outside]({escape}) [database]({database})'
        with (patch('partyline.media_inline.tempfile.gettempdir', return_value='/not-a-temp-root'),
              patch.dict('os.environ', {'PARTYLINE_TMP_BASE': '/not-a-temp-root'}),
              patch('partyline.mention_relay.post_private', new_callable=AsyncMock) as tell):
            await self.runtime.post_callback('att', 'line', 'owner', route=False)(
                'worker', 'agent', body)
        self.assertEqual(self.runtime.broadcast.await_args.args[1].message.body, body)
        tell.assert_awaited_once()

    def test_exclusions(self):
        body = ('`line\n[x](/tmp/multiline.png)` `[x](/tmp/a.png)`\n'
                '```\n[x](/tmp/b.png)\n```\n[x](/tmp/a.py) '
                '[x](https://example.test/a.png) [x](/api/media/id/slim)')
        self.assertEqual(list(links(body)), [])

    async def test_grant_temp_and_system(self):
        from partyline.write_set_routes import add_write_grant

        cwd = self.root / 'cwd'
        cwd.mkdir()
        grant = self.root / 'grant'
        grant.mkdir()
        temp = self.root / 'temp'
        temp.mkdir()
        self.db._exec('UPDATE attachments SET cwd=? WHERE id=?', (str(cwd), 'att'))
        add_write_grant(self.db, 'line', str(grant), 'tester')
        a, b = grant / 'a.mp3', temp / 'b.glb'
        a.write_bytes(b'audio')
        b.write_bytes(b'model')
        body = f'[grant]({a}) [temp]({b})'
        with (patch.dict('os.environ', {'PARTYLINE_TMP_BASE': str(temp)}),
              patch('partyline.media_inline.tempfile.gettempdir', return_value='/not-a-temp-root'),
              patch('partyline.media_inline.inside', side_effect=lambda path, root: (
                  False if root == '/var/tmp' else inside(path, root))),
              patch('partyline.mention_relay.post_private', new_callable=AsyncMock)):
            post = self.runtime.post_callback('att', 'line', 'owner', route=False)
            await post('worker', 'system', body)
            self.assertEqual(self.runtime.broadcast.await_args.args[1].message.body, body)
            await post('worker', 'agent', body)
        event = self.runtime.broadcast.await_args.args[1].message
        self.assertEqual({f.kind for f in event.files}, {'audio', 'model'})

    async def test_mixed_notice_private_and_reports_both(self):
        good = self.root / 'good.mp3'
        good.write_bytes(b'audio')
        body = f'[good]({good}) [missing]({self.root}/missing.mp3)'
        post = self.runtime.post_callback('att', 'line', 'owner', route=False)
        await post('worker', 'agent', body)
        self.assertEqual(self.runtime.broadcast.await_count, 1)
        notice = self.runtime.route_mentions.await_args.args[1]
        self.assertIn('extras(op="upload_file", ...)', notice['body'])
        self.assertIn('converted', notice['body'])
        self.assertIn('could not', notice['body'])
        row = self.db._exec('SELECT task_private FROM messages WHERE id=?', (notice['id'],)).fetchone()
        self.assertEqual(row['task_private'], 1)

    async def test_non_media_target_and_outside_not_opened(self):
        source = self.root / 'source.txt'
        source.write_bytes(b'secret')
        alias = self.root / 'alias.mp3'
        self.symlink(alias, source)
        body = f'[alias]({alias}) [outside](/etc/unavailable.png)'
        with (patch('partyline.media_inline.os.open', wraps=os.open) as opened,
              patch('partyline.mention_relay.post_private', new_callable=AsyncMock) as notice):
            await self.runtime.post_callback('att', 'line', 'owner', route=False)('worker', 'agent', body)
        self.assertNotIn(str(source), [call.args[0] for call in opened.call_args_list])
        self.assertNotIn('/etc/unavailable.png', [call.args[0] for call in opened.call_args_list])
        notice.assert_awaited_once()
        self.assertEqual(self.runtime.broadcast.await_args.args[1].message.body, body)

    def test_nested_fences_and_invalid_closer(self):
        body = ('> ```\n> ``` trailing text\n> [x](/tmp/a.png)\n> ```\n'
                '- ~~~\n  [x](/tmp/b.mp3)\n  ~~~\n')
        self.assertEqual(list(links(body)), [])

    def test_swapped_inode_is_rejected_before_read(self):
        path = self.root / 'audio.mp3'
        path.write_bytes(b'audio')
        replacement = self.root / 'replacement.mp3'
        replacement.write_bytes(b'other')
        real_open = os.open

        def swap(name, flags, *args):
            if name == str(path):
                os.replace(replacement, path)
            return real_open(name, flags, *args)

        att = self.db.get_attachment('att')
        with patch('partyline.media_inline.os.open', side_effect=swap):
            with self.assertRaises(ValueError):
                read_file(self.db, att, 'line', str(path))

    async def test_mixed_notice_success_only_once(self):
        good = self.root / 'good.mp3'
        good.write_bytes(b'audio')
        body = f'[good]({good}) [missing]({self.root}/missing.mp3)'
        post = self.runtime.post_callback('att', 'line', 'owner', route=False)
        with patch('partyline.mention_relay.post_private', new_callable=AsyncMock) as notice:
            await post('worker', 'agent', body)
            await post('worker', 'agent', body)
        messages = [call.args[4] for call in notice.await_args_list]
        self.assertIn('converted', messages[0])
        self.assertNotIn('converted', messages[1])
        self.assertTrue(all('could not' in text for text in messages))

    async def test_denied_alias_does_not_poison_valid_link(self):
        valid = self.root / 'sound.mp3'
        valid.write_bytes(b'audio')
        secret = self.root / '.ssh'
        secret.mkdir()
        alias = secret / 'sound.mp3'
        self.symlink(alias, valid)
        for body in (f'[bad]({alias}) [good]({valid})', f'[good]({valid}) [bad]({alias})'):
            with patch('partyline.mention_relay.post_private', new_callable=AsyncMock):
                await self.runtime.post_callback('att', 'line', 'owner', route=False)(
                    'worker', 'agent', body)
            event = self.runtime.broadcast.await_args.args[1].message
            self.assertIn(f'[bad]({alias})', event.body)
            self.assertIn('[good](/api/media/', event.body)
            self.assertEqual(len(event.files), 1)

    def test_fence_container_implicit_closure(self):
        target = self.root / 'audio.mp3'
        uri = target.as_uri()
        for prefix in ('> ```\n> inside\n', '- ```\n  inside\n',
                       '> - ```\n>   inside\n', '- > ```\n  > inside\n',
                       '> - > ```\n>   > inside\n'):
            body = prefix + f'after\n[real]({uri})'
            self.assertEqual([path for _, _, path in links(body)], [str(target)])
        body = f'> ```\n> [hidden]({uri})\n> ```\n[real]({uri})'
        self.assertEqual([path for _, _, path in links(body)], [str(target)])

    def test_indented_closer_and_malformed_uri(self):
        target = self.root / 'audio.mp3'
        body = ('  ```\ninside\n```\n[broken](file://[bad/a.png) '
                f'[valid]({target.as_uri()})')
        self.assertEqual([path for _, _, path in links(body)], [str(target)])

    def test_windows_file_uri_decoding(self):
        import nturl2path

        with patch('partyline.media_inline.url2pathname', side_effect=nturl2path.url2pathname):
            result = list(links('[image](file:///C:/My%20Files/picture.png)'))
        self.assertEqual(result[0][2], r'C:\My Files\picture.png')

    async def test_list_continuation_fence_and_balanced_paths(self):
        image = self.root / 'plot(1).mp3'
        image.write_bytes(b'audio')
        uri = image.as_uri().replace('%28', '(').replace('%29', ')')
        body = f'1. Item\n\n   ```\n   [example]({uri})\n   ```\n\n[real]({uri})'
        with patch('partyline.mention_relay.post_private', new_callable=AsyncMock):
            await self.runtime.post_callback('att', 'line', 'owner', route=False)(
                'worker', 'agent', body)
        event = self.runtime.broadcast.await_args.args[1].message
        self.assertIn(f'[example]({uri})', event.body)
        self.assertIn('[real](/api/media/', event.body)
        self.assertEqual(len(event.files), 1)

    def test_nested_parentheses_and_links_after_fences(self):
        target = self.root / 'track(one(two)).mp3'
        uri = target.as_uri().replace('%28', '(').replace('%29', ')')
        body = f'12. Item\n\n    ```text\n    sample\n    ```\n\n[real]({uri})'
        self.assertEqual([path for _, _, path in links(body)], [str(target)])
