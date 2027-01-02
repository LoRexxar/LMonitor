"""Wowhead 模型使用显示编号。解析、翻译与阅读阶段均不请求图片。"""
import html
import re
import time
from io import BytesIO

from bs4 import BeautifulSoup


CDN = "https://wow.zamimg.com"
_THUMB = re.compile(r"https://wow\.zamimg\.com/modelviewer/(live|ptr2?)/webthumbs/npc/(\d{1,3})/([1-9]\d{0,8})\.webp")
_SCREEN = re.compile(r"https://wow\.zamimg\.com/uploads/screenshots/(?:normal|large)/[1-9]\d{0,9}\.(?:jpg|png|webp)")
_ORIGIN = re.compile(r"https://(?:www\.)?wowhead\.com/[^?#\s\\]*")


def preview_url(value):
    if _SCREEN.fullmatch(value):
        return value
    match = _THUMB.fullmatch(value)
    return value if match and int(match[2]) == int(match[3]) % 256 else ""


def model_link(base_url, preview=""):
    source = (base_url or "").split("#")[0].split("?")[0]
    if not _ORIGIN.fullmatch(source):
        source = "https://www.wowhead.com/"
    attr = f' data-wh-preview="{preview}"' if preview else ""
    return (f'<a class="wh-model-source" href="{html.escape(source, quote=True)}"{attr} '
            'target="_blank" rel="noopener noreferrer">在 Wowhead 原文查看模型</a>')


def render_model(node, context):
    attrs = node.attrs
    url = context["base_url"]
    image = attrs.get("img", "")
    display = attrs.get("npc", "")
    # 显式截图属于该标记。查看按钮、相邻正文图片均不作为模型来源。
    preview = image if _SCREEN.fullmatch(image) else ""
    if (not preview and re.fullmatch(r"[1-9]\d{0,8}", display) and attrs.get("slot", "0") == "0"
            and not node.value and not node.flags and not (attrs.keys() - {"npc", "slot", "img"})
            and not context["model_ambiguous"]):
        channel = context["model_channel"]
        if channel in ("live", "ptr", "ptr2"):
            thumb = f"{CDN}/modelviewer/{channel}/webthumbs/npc/{int(display) % 256}/{display}.webp"
            if not image or image == thumb or re.fullmatch(
                    r"https://wow\.zamimg\.com/images/news/view-in-model-viewer(?:-\d+)?\.jpg", image):
                preview = thumb
    return model_link(url, preview)


def replace_model_frames(root, url):
    # 文章模板只允许 YouTube 播放器，模型 iframe 不能直接进入正文。
    for button in root.select('img[src*="view-in-model-viewer"]'):
        if re.fullmatch(r"https://wow\.zamimg\.com/images/news/view-in-model-viewer(?:-\d+)?\.jpg", button["src"]):
            parent = button.find_parent("a")
            if parent and (parent.get_text(strip=True) or len(parent.find_all(True)) > 1):
                parent.insert_after(BeautifulSoup(model_link(url), "html.parser").a)
                button.decompose()
            else:
                (parent or button).replace_with(BeautifulSoup(model_link(url), "html.parser").a)
    for frame in root.select("iframe[src]"):
        if re.fullmatch(r"(?:https:)?//(?:www\.)?wowhead\.com/(?:[\w-]+/)?(?:dressing-room|modelviewer|model-viewer)(?:[/?#].*)?",
                        frame["src"], re.I):
            link = BeautifulSoup(model_link(url), "html.parser").a
            if frame.find_parent("a"):
                frame.find_parent("a").insert_after(link)
                frame.decompose()
            else:
                frame.replace_with(link)
    for link in root.select("a.wh-model-source"):
        link["target"] = "_blank"
        link["rel"] = "noopener noreferrer"


def _matching_photo(link):
    """仅认同一分组内唯一的物品、同名原图和紧随的单模型。"""
    group = link.parent
    if group.name != "div" or len(group.select("a.wh-model-source", limit=2)) != 1:
        return ""
    items = group.select('a[data-wh-entity="item"][data-wh-id]')
    if len(items) != 1 or items[0].parent is not group:
        return ""
    photo = next((s for s in link.previous_siblings
                  if s.name != "br" and (s.name or str(s).strip())), None)
    if not photo or photo.name != "img" or not _SCREEN.fullmatch(photo.get("src", "")):
        return ""
    if not any(s is items[0] for s in photo.previous_siblings):
        return ""
    name = items[0].get_text(strip=True)
    if not name or re.fullmatch(r"Item \d+", name) or photo.get("alt", "").strip() != name:
        return ""
    return photo["src"]


def add_previews(soup, upload, upload_photo):
    """只对托管成功的预览插图。先记录原有图片，防止与紧邻的同图重复。"""
    seen = {img["src"] for img in soup.select("img[src]")}
    links = soup.select("a.wh-model-source[data-wh-preview]")
    deadline = time.monotonic() + 8
    attempts = 0
    for link in links:
        preview = preview_url(link.attrs.pop("data-wh-preview"))
        if not preview or preview in seen or attempts >= 24 or time.monotonic() >= deadline:
            continue
        photo = _matching_photo(link) if _THUMB.fullmatch(preview) else ""
        if photo and (upload_photo(photo) or time.monotonic() >= deadline):
            continue
        seen.add(preview)
        attempts += 1
        try:
            managed = upload(preview)
        except Exception:
            continue
        if managed and managed not in seen:
            seen.add(managed)
            link.insert_before(soup.new_tag("img", src=managed, alt="模型预览", loading="lazy",
                                            attrs={"class": "wh-model-preview"}))
    return bool(links)


def fetch_preview(url, proxies):
    """固定 CDN，禁止跳转及携带站点会话。流式限量并解码验证。"""
    import requests
    from PIL import Image

    if not preview_url(url):
        return None
    start = time.monotonic()
    with requests.get(url, proxies=proxies, timeout=(2, 3), stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            return None
        data = bytearray()
        for chunk in response.iter_content(32768):
            if time.monotonic() - start > 5 or len(data) + len(chunk) > 3 * 1024 * 1024:
                return None
            data.extend(chunk)
    with Image.open(BytesIO(data)) as im:
        if (im.format != {"jpg": "JPEG", "png": "PNG", "webp": "WEBP"}[url.rsplit(".", 1)[1]]
                or min(im.size) < 64 or im.width * im.height > 12000000
                or getattr(im, "is_animated", False)):
            return None
        im.load()
        if not im.getbbox():
            return None
    return bytes(data)
