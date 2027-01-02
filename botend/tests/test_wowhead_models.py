"""模型显示编号来自 21482 采集样例。全部传输使用替身。"""
import json
from types import SimpleNamespace
from io import BytesIO
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from django.test import SimpleTestCase
from PIL import Image

from botend.controller.plugins.wow.wowheadMonitor import wowheadMonitor
from botend.services.article_content_service import extract_structured_article
from botend.services.article_image_service import upload_article_images_in_blocks
from botend.services.article_content_service import html_block_translate_texts
from botend.services.article_presentation import build_presentation
from botend.services.wowhead_models import fetch_preview
from botend.services.wowhead_source import check_blocks, replay_body

URL = "https://www.wowhead.com/news/third-week-of-turbulent-timeways-final-week-to-start-for-mount-382165"
PHOTO = "https://wow.zamimg.com/uploads/screenshots/normal/1243214.jpg"
THUMB = "https://wow.zamimg.com/modelviewer/live/webthumbs/npc/119/98167.webp"
BUTTON = "https://wow.zamimg.com/images/news/view-in-model-viewer-800.jpg"
MODEL = f"[model npc=98167 slot=0 img={BUTTON}][/model]"
INTRO = "The third week of Turbulent Timeways is now live with Shadowlands Timewalking. These rewards are available. "
OSS = "https://oss.wowdaily.cn/portal/articles/wowhead/test/"


def page(markup):
    return ('<article class="news-post-content"><div id="body"></div>'
            f'<script>WH.markup.printHtml({json.dumps(INTRO + markup)},"body");</script></article>')


class ModelTests(SimpleTestCase):
    def fetch(self, markup, fail=False):
        def upload(url, **kwargs):
            if url == (THUMB if fail is True else fail):
                return ""
            return OSS + url.split("/")[-1]
        req = Mock(is_chrome=False)
        req.get.return_value = SimpleNamespace(status_code=200, text=page(markup))
        with patch(wowheadMonitor.__module__ + ".build_translation_service"), \
                patch("botend.services.article_image_service.download_and_upload_article_image", side_effect=upload) as send:
            blocks = wowheadMonitor(req, None)._fetch_article_blocks(URL)
        self.assertTrue(blocks)
        dom = BeautifulSoup(blocks[0]["html"], "html.parser")
        self.assertNotIn("npc=98167", str(dom))
        self.assertEqual(dom.select_one("a.wh-model-source")["href"], URL)
        return dom, [c.args[0] for c in send.call_args_list]

    def test_live_model(self):
        dom, sent = self.fetch(f"[img src={PHOTO}]\n" + MODEL)
        self.assertCountEqual(sent, [PHOTO, THUMB])
        self.assertEqual([i["src"] for i in dom.select("img")], [OSS+"1243214.jpg", OSS+"98167.webp"])
        self.assertFalse(dom.select("a.wh-model-source img, a a"))

    def test_item_photo_requires_same_name_and_group(self):
        item = '[item=258515 tempname="Crimson Lupine"]'
        photo = PHOTO.replace("1243214", "1243215")
        image = f'[img src={photo} width=800 alt="Crimson Lupine"]'
        model = MODEL.replace("98167", "138451")
        group = f"[div]{item}\n[i]Description[/i]\n{image}\n{model}[/div]"
        dom, sent = self.fetch("[table]" + group + "[/table]")
        self.assertEqual(sent, [photo])
        self.assertEqual(len(dom.select("img")), 1)
        dom, sent = self.fetch(group, fail=photo)
        self.assertEqual(len(dom.select("img.wh-model-preview")), 1)
        for other in (group.replace(image, image.replace("Crimson", "Other")),
                      group.replace(model, "[/div][div]" + model), group.replace(item, ""),
                      group.replace(model, model + MODEL)):
            dom, sent = self.fetch(other)
            self.assertIn(THUMB.replace("119/98167", "211/138451"), sent)

    def test_no_guess_and_no_duplicates(self):
        for markup in ("[model race=1 items=22]", "[model npc=98167 slot=3]", "[db=classic]" + MODEL):
            dom, sent = self.fetch(markup)
            self.assertFalse(sent)
            self.assertFalse(dom.select("img"))
        dom, sent = self.fetch(f"[img src={THUMB}]" + MODEL)
        self.assertEqual(sent, [THUMB])
        self.assertEqual(len(dom.select("img")), 1)

    def test_upload_failure(self):
        dom, sent = self.fetch(MODEL, fail=True)
        self.assertEqual(sent, [THUMB])
        self.assertFalse(dom.img)
        self.assertTrue(dom.a.text.strip())

    def test_optional_model_does_not_replace_a_photo(self):
        shown, _ = self.fetch(MODEL)
        missing, _ = self.fetch(MODEL, fail=True)
        photo, _ = self.fetch(f"[img src={PHOTO}]" + MODEL, fail=True)
        def block(dom):
            return [{"type": "html", "html": str(dom)}]
        check_blocks(block(missing), block(shown), fetching=True)
        with self.assertRaisesRegex(ValueError, "图片减少"):
            check_blocks(block(shown), block(photo), fetching=True)

    def test_html_button_only(self):
        raw = f'<article>{INTRO}<a href="#modelviewer:1:98167:0"><img src="{BUTTON}"></a></article>'
        blocks = extract_structured_article(raw, source="wowhead", base_url=URL)
        dom = BeautifulSoup(blocks[0]["html"], "html.parser")
        self.assertFalse(dom.img)
        self.assertEqual(dom.a["href"], URL)
        self.assertTrue(dom.a.get_text(strip=True))

    def test_archive_and_html(self):
        frame = '<iframe src="https://www.wowhead.com/dressing-room#abc"></iframe>'
        raw = f'<article class="news-post-content">{INTRO}{frame}</article>'
        with patch("botend.services.wowhead_source.os.replace"), \
                patch("botend.services.wowhead_source.tempfile.NamedTemporaryFile") as temp:
            blocks = extract_structured_article(raw, source="wowhead", base_url=URL, archive_source=True)
            packed = temp.return_value.__enter__.return_value.write.call_args.args[0]
        dom = BeautifulSoup(blocks[0]["html"], "html.parser")
        self.assertFalse(dom.iframe)
        self.assertEqual(dom.a["href"], URL)
        self.assertEqual(blocks, extract_structured_article(replay_body(packed), source="wowhead", base_url=URL))

    def test_model_archive_and_translation(self):
        with patch("botend.services.wowhead_source.os.replace"), \
                patch("botend.services.wowhead_source.tempfile.NamedTemporaryFile") as temp:
            markup = "[db=live][modelviewer npc=98167 slot=0][/modelviewer][model npc=138451/][modelviewer npc=138874 /]"
            blocks = extract_structured_article(page(markup), base_url=URL, source="wowhead", archive_source=True)
            packed = temp.return_value.__enter__.return_value.write.call_args.args[0]
        self.assertEqual(blocks, extract_structured_article(replay_body(packed), source="wowhead", base_url=URL))
        self.assertEqual(blocks[0]["html"].count("data-wh-preview="), 3)
        self.assertNotIn("[/modelviewer]", blocks[0]["html"])
        with patch("botend.services.article_image_service.download_and_upload_article_image",
                   side_effect=lambda url, **kwargs: OSS + url.split("/")[-1]):
            saved = upload_article_images_in_blocks(blocks, article_url=URL, source="wowhead")
        translated = html_block_translate_texts(saved[0], {}, ["时空漫游第三周"])
        article = SimpleNamespace(url=URL, source="wowhead", title="Test", content=INTRO, content_cn="",
                                  content_blocks=json.dumps(saved), content_blocks_cn=json.dumps([translated]))
        with patch("botend.services.news_entity_tooltips.decorate_article_blocks_with_tooltips",
                   side_effect=lambda blocks, **kw: blocks):
            body = build_presentation(article)
        for key in ("content_blocks", "content_blocks_cn"):
            dom = BeautifulSoup(body[key][0]["html"], "html.parser")
            self.assertEqual([img["src"] for img in dom.select("img")],
                             [OSS + name + ".webp" for name in ("98167", "138451", "138874")])
            self.assertEqual(dom.a["href"], URL)
        self.assertIn("时空漫游", translated["html"])

    def test_limits_and_explicit_image(self):
        dom, sent = self.fetch(f"[model race=1 items=22 img={PHOTO}]")
        self.assertEqual(sent, [PHOTO])
        self.assertEqual(len(dom.select("img")), 1)
        many = "".join(f"[modelviewer npc={n} slot=0]" for n in range(1, 27))
        dom, sent = self.fetch(many)
        self.assertEqual(len(sent), 24)
        self.assertEqual(len(dom.select("a.wh-model-source")), 26)

    @patch("requests.get")
    def test_validate_cdn(self, get):
        self.assertIsNone(fetch_preview("https://example.com/model.webp", None))
        get.assert_not_called()
        resp = get.return_value.__enter__.return_value
        resp.status_code = 302
        self.assertIsNone(fetch_preview(THUMB, None))
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        resp.status_code = 200
        resp.iter_content.return_value = [bytes(4 * 1024 * 1024)]
        self.assertIsNone(fetch_preview(THUMB, None))
        image = BytesIO()
        Image.new("RGB", (300, 300), "red").save(image, format="WEBP")
        resp.iter_content.return_value = [image.getvalue()]
        self.assertEqual(fetch_preview(THUMB, None), image.getvalue())
