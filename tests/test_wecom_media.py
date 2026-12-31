"""Offline tests only. No second WeCom subscriber and no real recipients."""
import base64
import io
import json
import os
import threading
import unittest
from unittest.mock import Mock, patch

from pilot import wecom_media as media, wecom_wire as wire
from pilot.studio import Studio, write
from test_wecom import callback
import test_liaison
import test_studio


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        fx = test_liaison.DeskTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.fx = fx
        self.bridge = fx.w
        self.link = fx.w.link
        self.bridge.config['enabled'] = True
        self.path = fx.fx.path

    def wait(self):
        with self.fx.e.lock:
            thread = self.bridge.preview_worker
        if thread:
            thread.join(4)
            self.assertFalse(thread.is_alive())

    def test_help_and_unavailable(self):
        for text in ('看看人物形象', '看看分镜', '看看目前的画面', '把封面发给我', '把成片发给我', '看送审包'):
            self.assertIn(text, self.fx.ask('帮助'))
            self.assertIsNotNone(media.parse(text))
        self.assertEqual(media.parse('看送审包 ep002 V10！'), media.Request('送审包', 'EP002', 'v10'))
        self.assertIsNone(media.parse('不要发成片'))
        self.assertIsNone(media.parse('视频做得怎么样？'))
        self.assertIn('还没有开工', self.fx.ask('看成片'))
        self.assertIn('不按路径', self.fx.ask(r'发我 D:\unrelated\封面.png'))
        self.assertFalse(self.fx.fx.calls or self.fx.e.jobs)

    def test_private_nonblocking_and_revalidate(self):
        started, release = threading.Event(), threading.Event()

        def slow(*a, **kw):
            started.set()
            release.wait(3)
            return media.Preview('图片', [('image', b'jpg')])

        with patch.object(media, 'prepare', side_effect=slow) as build:
            for user, group in (('other', None), ('me','g')):
                self.bridge.receive(self.link, callback('看形象', user, group))
            build.assert_not_called()
            self.bridge.receive(self.link, callback('看看人物形象'))
            self.assertTrue(started.wait(2))
            self.assertIn('正在准备', self.fx.ask('看形象'))
            self.assertIn('狗腿子', self.fx.ask('进度'))
            self.bridge.config['owner'] = 'different'
            release.set()
            self.wait()
            self.link.post_media.assert_not_called()
        self.assertFalse(self.fx.e.jobs)

    def test_verified_delivery_no_model_or_approval(self):
        self.fx.fx.send('做一期视频')
        self.fx.fx.send('确认开工')
        with patch.object(media, 'prepare', return_value=media.Preview('测试包', [('image', b'a'), ('video', b'b')])):
            self.bridge.receive(self.link, callback('狗腿子，帮我看送审包'))
            self.wait()
        self.assertEqual([(c.args[:2]) for c in self.link.post_media.call_args_list],
                         [(('me',False),'image'), (('me',False),'video')])
        self.assertFalse(self.fx.e.jobs)
        self.assertFalse(Studio(self.fx.fx.config).s.get('已批版本'))

    def test_only_direct_edit_of_delivered_review_can_start_a_revision(self):
        self.fx.ask('传话 做一期视频')
        self.fx.fx.answers = ['请审片\n[[AGP_NEEDS_REPLY]]']
        package = media.Preview('送审', [('image', b'cover'), ('video', b'movie')], ('EP001', 'v1', 'code'))
        with patch.object(media, 'prepare', return_value=package):
            self.fx.ask('传话 确认开工')
            self.wait()
            self.fx.ask('传话 第15秒的画面重新做一下？')
            self.assertFalse(self.fx.fx.calls[-1][0])
            self.assertIn('请审片', self.fx.ask('待审批'))
            self.fx.ask('传话 第15秒的画面重新做一下')
            self.wait()
            self.assertTrue(self.fx.fx.calls[-1][0])
            self.assertNotIn('请审片', self.fx.ask('待审批'))
            self.assertFalse(Studio(self.fx.fx.config).s.get('已批版本'))

    def test_director_sends_only_versioned_production_and_deduplicates_on_ack(self):
        def build(config, directory, req, *, automatic, seen):
            key = (req.ep, 'v1', 'abcd')
            if automatic and seen(key):
                return None
            return media.Preview('送审', [('image', b'cover'), ('video', b'movie')], key)
        with patch.object(media, 'prepare', side_effect=build) as prep:
            self.fx.desktop(self.fx.crew[0], '先讨论一下\n[[AGP_RELAY]]')
            prep.assert_not_called()
            self.fx.ask('传话 做一期视频')
            self.link.post_media.side_effect = [None,wire.MediaError('重试')]
            self.fx.fx.answers = ['请看\n[[AGP_NEEDS_REPLY]]']
            self.fx.ask('传话 确认开工')
            self.wait()
            self.assertEqual(self.link.post_media.call_count,2)
            self.assertIn('请看', self.fx.ask('待审批'))
            self.link.post_media.side_effect = None
            self.fx.ask('传话 拍板 请修正开头')
            self.wait()
            self.assertEqual(self.link.post_media.call_count,4)
            self.fx.ask('传话 继续制作')
            self.wait()
            self.assertEqual(self.link.post_media.call_count,4)
            self.bridge.config['notify'] = False
            n = prep.call_count
            self.fx.ask('传话 继续制作')
            self.wait()
            self.assertEqual(prep.call_count,n)
            self.fx.ask('看送审包')
            self.wait()
            self.assertEqual(self.link.post_media.call_count,6)


class AssetTests(unittest.TestCase):
    def setUp(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('Pillow optional')
        self.image = Image.new('RGB', (320, 180), 'orange')
        fx = test_studio.BudgetTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.fx, self.root = fx, fx.path
        fx.send('做一期视频')
        fx.send('确认开工')
        self.ep = self.root/'制作'/'分期'/'EP001'

    def preview(self, text):
        request = media.resolve_episode(Studio(self.fx.config), media.parse(text))
        return media.prepare(self.fx.config, self.root, request)

    def test_photos_and_sheets(self):
        from PIL import Image
        shared = self.root/'制作'/'素材库'/'形象'
        shared.mkdir(parents=True)
        self.image.save(shared/'1.png')
        self.assertIn('共用', self.preview('看形象').label)
        self.image.save(self.ep/'视觉'/'人物形象.png')
        self.image.save(self.ep/'视觉'/'分镜02.jpg')
        self.image.save(self.ep/'视觉'/'分镜01.png')
        self.image.save(self.ep/'运营'/'封面.jpg')
        for q in ['看看人物形象','看看分镜','看看目前的画面','把封面发给我']:
            result = self.preview(q)
            self.assertIn('EP001', result.label)
            self.assertEqual('image', result.items[0][0])
            with Image.open(io.BytesIO(result.items[0][1])) as img:
                img.verify()
        self.assertIn('2 张', self.preview('分镜').label)

    def test_matching_versions_and_no_silent_fallback(self):
        for v in ('v2','v10'):
            folder = self.ep/'送审'/v
            folder.mkdir()
            self.image.save(folder/'封面.png')
            (folder/'成片.mp4').write_bytes(v.encode())
            write(folder/'投稿.json', {'标题': v})
        self.assertIn('v10', self.preview('看封面').label)
        with patch.object(media, '_video', side_effect=lambda file,d: file.read_bytes()):
            self.assertEqual(self.preview('看成片 EP001 v2').items, [('video',b'v2')])
            with self.assertRaises(wire.MediaError):
                self.preview('看成片 EP001 v1')
            (folder/'成片.mp4').unlink()
            with self.assertRaises(wire.MediaError):
                self.preview('看成片')
        self.assertFalse(list(self.root.glob('agp-preview-*')))

    def test_cannot_export_linked_or_unrelated_files(self):
        outside = self.root/'私人.png'
        self.image.save(outside)
        self.image.save(self.ep/'导演'/'分镜.png')
        with self.assertRaises(wire.MediaError):
            self.preview('看分镜')
        os.link(outside, self.ep/'视觉'/'分镜.png')
        with self.assertRaises(wire.MediaError):
            self.preview('看分镜')


class UploadTests(unittest.TestCase):
    def run_wire(self, rejected='', revoke=False):
        frames, replies, errors = [], [], []
        link = wire.Connection(None, 'bot', 'offline', Mock(), Mock())
        data = b'x'*(512*1024+17)
        permit = [True]

        class Socket:
            def send(self, raw):
                msg = json.loads(raw)
                frames.append(msg)
                body, cmd = msg.get('body',{}),msg['cmd']
                result = {'aibot_upload_media_init':{'upload_id':'upload'},
                          'aibot_upload_media_finish':{'media_id':'m1','type':'video'}}.get(cmd,{})
                if revoke and cmd == 'aibot_upload_media_chunk':
                    permit[0] = False
                if cmd == 'aibot_upload_media_init':
                    replies.append(dict(headers={'req_id':'foreign'}, errcode=0, body={'upload_id':'wrong'}))
                replies.append(dict(headers=msg['headers'], errcode=int(cmd==rejected), body=result))

            def recv(self,timeout):
                if replies:
                    return json.dumps(replies.pop(0))
                if not worker.is_alive():
                    link.stop.set()
                else:
                    worker.join(.01)
                raise TimeoutError()

        def upload():
            try:
                link.post_media(('me',False),'video','preview.mp4',data,lambda:permit[0])
            except wire.MediaError as exc:
                errors.append(str(exc))

        worker = threading.Thread(target=upload, daemon=True)
        worker.start()
        link.session(Socket())
        worker.join(2)
        self.assertFalse(worker.is_alive())
        return frames,errors,data

    def test_chunk_order_receipts_and_private_target(self):
        frames,errors,data = self.run_wire()
        self.assertFalse(errors)
        self.assertEqual([f['cmd'] for f in frames],['aibot_subscribe','aibot_upload_media_init',
            'aibot_upload_media_chunk','aibot_upload_media_chunk','aibot_upload_media_finish','aibot_send_msg'])
        self.assertEqual(frames[1]['body']['total_chunks'],2)
        chunks = [f['body'] for f in frames[2:4]]
        self.assertEqual([c['chunk_index'] for c in chunks], [0,1])
        self.assertTrue(all(c['upload_id']=='upload' for c in chunks))
        self.assertEqual(b''.join(base64.b64decode(c['base64_data']) for c in chunks), data)
        self.assertEqual(frames[-1]['body'], dict(chatid='me',chat_type=1,msgtype='video',video={'media_id':'m1'}))

    def test_rejection_and_revocation_never_send_after_failure(self):
        for rejected in ('aibot_upload_media_init','aibot_upload_media_chunk','aibot_upload_media_finish','aibot_send_msg',''):
            frames,errors,data = self.run_wire(rejected,revoke=not rejected)
            self.assertEqual(len(errors),1)
            self.assertEqual(sum(f['cmd']=='aibot_send_msg' for f in frames),int(rejected=='aibot_send_msg'))
            if rejected == 'aibot_upload_media_chunk':
                self.assertEqual(len(frames),5)

    def test_group_is_never_a_preview_destination(self):
        link = wire.Connection(None, 'bot', 'offline', Mock(), Mock())
        with self.assertRaises(wire.MediaError):
            link.post_media(('g', True), 'image', 'preview.jpg', b'jpg', lambda: True)
