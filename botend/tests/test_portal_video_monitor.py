import datetime
import hashlib
import json
from unittest.mock import Mock, patch

from django.test import TestCase
from django.utils import timezone
from requests import Response, Timeout

from botend.controller.plugins.portal.PortalVideoMonitor import PortalVideoMonitor
from botend.models import PortalVideo, VideoMonitorTarget


class _Response:
    def __init__(self, payload, status_code=200):
        self.text = json.dumps(payload)
        self.status_code = status_code


class _Request:
    def __init__(self, payloads):
        self.payloads = payloads
        self.urls = []

    def get(self, url, *args):
        self.urls.append(url)
        for key, payload in self.payloads:
            if key in url:
                return _Response(payload)
        return _Response({"code": -404, "message": "missing mock"})


class PortalVideoMonitorTest(TestCase):
    def test_scan_reports_source_failure_without_advancing_cursor(self):
        target = self._target(last_seen_bvid='BV1existing')
        monitor = PortalVideoMonitor(_Request([('web-dynamic', {
            'code': -352, 'message': '-352',
        })]), None)
        self.assertFalse(monitor.scan(''))
        self.assertIn(str(target.pk), monitor.last_error_detail)
        target.refresh_from_db()
        self.assertEqual(target.last_seen_bvid, 'BV1existing')
        self.assertFalse(PortalVideo.objects.exists())

    def test_scan_accepts_successful_empty_feed(self):
        self._target()
        monitor = PortalVideoMonitor(_Request([('web-dynamic', {
            'code': 0, 'data': {'items': []},
        })]), None)
        self.assertTrue(monitor.scan(''))
        self.assertEqual(monitor.last_error_detail, '')

    def _target(self, last_seen_bvid=None):
        return VideoMonitorTarget.objects.create(
            name="劳瑞就是LoRexxar",
            tag="wow",
            platform="bilibili",
            target_url="https://space.bilibili.com/20325887/video",
            last_seen_bvid=last_seen_bvid,
        )

    @patch(PortalVideoMonitor.__module__ + ".ossUploadBytes")
    @patch(PortalVideoMonitor.__module__ + ".requests.get")
    def test_dynamic_feed_creates_video_with_full_fields(self, download, upload):
        target = self._target()
        payload = {
            "code": 0,
            "message": "0",
            "data": {
                "items": [
                    {
                        "type": "DYNAMIC_TYPE_DRAW",
                        "modules": {},
                    },
                    {
                        "type": "DYNAMIC_TYPE_AV",
                        "modules": {
                            "module_author": {"name": "劳瑞", "pub_ts": 1782323477},
                            "module_dynamic": {
                                "major": {
                                    "type": "MAJOR_TYPE_ARCHIVE",
                                    "archive": {
                                        "bvid": "BV1dQ7x65E7z",
                                        "title": "第九期下",
                                        "jump_url": "//www.bilibili.com/video/BV1dQ7x65E7z",
                                        "cover": "https://i0.hdslb.com/cover.jpg",
                                    },
                                }
                            },
                        },
                    },
                ]
            },
        }

        content = b"cover image bytes"
        response = Mock(spec=Response, status_code=200, headers={"Content-Type": "image/webp"})
        response.iter_content.return_value = [content]
        download.return_value.__enter__.return_value = response
        digest = hashlib.sha256(content).hexdigest()[:16]
        key = f"portal/videos/covers/{digest}.webp"
        published = f"https://oss.wowdaily.cn/{key}"
        upload.return_value = published + "?signature=test#cover"

        monitor = PortalVideoMonitor(_Request([("web-dynamic", payload)]), None)
        monitor.update_target(target)

        download.assert_called_once_with(
            "https://i0.hdslb.com/cover.jpg", timeout=15, stream=True, allow_redirects=False,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"},
        )
        upload.assert_called_once_with(content, key, content_type="image/webp")
        video = PortalVideo.objects.get(bvid="BV1dQ7x65E7z")
        self.assertEqual(video.title, "第九期下")
        self.assertEqual(video.url, "https://www.bilibili.com/video/BV1dQ7x65E7z")
        self.assertEqual(video.author_name, "劳瑞")
        self.assertEqual(video.author_url, target.target_url)
        self.assertEqual(video.cover_url, published)
        self.assertEqual(video.tag, "wow")
        self.assertEqual(video.target, target)
        self.assertIsNotNone(video.published_at)
        target.refresh_from_db()
        self.assertEqual(target.last_seen_bvid, "BV1dQ7x65E7z")

    def test_dynamic_rate_limit_does_not_fallback_to_arc(self):
        target = self._target()
        dynamic_payload = {"code": -799, "message": "请求过于频繁"}
        arc_payload = {
            "code": 0,
            "message": "0",
            "data": {
                "list": {
                    "vlist": [
                        {
                            "bvid": "BV1fallback",
                            "title": "投稿接口兜底",
                            "pic": "https://i0.hdslb.com/fallback.jpg",
                            "author": "劳瑞兜底",
                            "created": 1782323000,
                        }
                    ]
                }
            },
        }

        req = _Request([
            ("web-dynamic", dynamic_payload),
            ("arc/search", arc_payload),
        ])
        monitor = PortalVideoMonitor(req, None)
        monitor.update_target(target)

        self.assertFalse(PortalVideo.objects.filter(bvid="BV1fallback").exists())
        self.assertTrue(any("web-dynamic" in url for url in req.urls))
        self.assertFalse(any("arc/search" in url for url in req.urls))
        target.refresh_from_db()
        self.assertIsNone(target.last_seen_bvid)

    def test_dynamic_success_without_videos_does_not_fallback_to_arc(self):
        target = self._target()
        dynamic_payload = {"code": 0, "message": "0", "data": {"items": []}}
        arc_payload = {
            "code": 0,
            "message": "0",
            "data": {
                "list": {
                    "vlist": [
                        {
                            "bvid": "BV1fallback",
                            "title": "投稿接口兜底",
                            "pic": "https://i0.hdslb.com/fallback.jpg",
                            "author": "劳瑞兜底",
                            "created": 1782323000,
                        }
                    ]
                }
            },
        }

        req = _Request([
            ("web-dynamic", dynamic_payload),
            ("arc/search", arc_payload),
        ])
        monitor = PortalVideoMonitor(req, None)
        monitor.update_target(target)

        self.assertFalse(PortalVideo.objects.filter(bvid="BV1fallback").exists())
        self.assertTrue(any("web-dynamic" in url for url in req.urls))
        self.assertFalse(any("arc/search" in url for url in req.urls))
        target.refresh_from_db()
        self.assertIsNone(target.last_seen_bvid)

    @patch(PortalVideoMonitor.__module__ + ".requests.get", side_effect=Timeout)
    def test_stops_at_last_seen_bvid(self, download):
        target = self._target(last_seen_bvid="BV1old")
        payload = {
            "code": 0,
            "message": "0",
            "data": {
                "items": [
                    {
                        "type": "DYNAMIC_TYPE_AV",
                        "modules": {
                            "module_author": {"name": "劳瑞", "pub_ts": 1782323477},
                            "module_dynamic": {
                                "major": {
                                    "type": "MAJOR_TYPE_ARCHIVE",
                                    "archive": {
                                        "bvid": "BV1new",
                                        "title": "新视频",
                                        "jump_url": "//www.bilibili.com/video/BV1new",
                                        "cover": "https://i0.hdslb.com/new.jpg",
                                    },
                                }
                            },
                        },
                    },
                    {
                        "type": "DYNAMIC_TYPE_AV",
                        "modules": {
                            "module_author": {"name": "劳瑞", "pub_ts": 1782323000},
                            "module_dynamic": {
                                "major": {
                                    "type": "MAJOR_TYPE_ARCHIVE",
                                    "archive": {
                                        "bvid": "BV1old",
                                        "title": "旧视频",
                                        "jump_url": "//www.bilibili.com/video/BV1old",
                                    },
                                }
                            },
                        },
                    },
                    {
                        "type": "DYNAMIC_TYPE_AV",
                        "modules": {
                            "module_author": {"name": "劳瑞", "pub_ts": 1782322000},
                            "module_dynamic": {
                                "major": {
                                    "type": "MAJOR_TYPE_ARCHIVE",
                                    "archive": {
                                        "bvid": "BV1older",
                                        "title": "更旧视频",
                                        "jump_url": "//www.bilibili.com/video/BV1older",
                                    },
                                }
                            },
                        },
                    },
                ]
            },
        }

        monitor = PortalVideoMonitor(_Request([("web-dynamic", payload)]), None)
        monitor.update_target(target)

        self.assertEqual(PortalVideo.objects.get(bvid="BV1new").cover_url, "https://i0.hdslb.com/new.jpg")
        download.assert_called_once()
        self.assertFalse(PortalVideo.objects.filter(bvid="BV1old").exists())
        self.assertFalse(PortalVideo.objects.filter(bvid="BV1older").exists())
        target.refresh_from_db()
        self.assertEqual(target.last_seen_bvid, "BV1new")

    def test_scan_backfills_at_most_twenty_recent_active_covers(self):
        now = timezone.now()
        upstream = "https://i1.hdslb.com/cover.jpg"
        published = "https://oss.wowdaily.cn/portal/videos/covers/fixture.jpg"

        def create_video(key, cover_url=upstream, published_at=now, is_active=True):
            return PortalVideo.objects.create(
                title=str(key), url=f"https://www.bilibili.com/video/{key}",
                cover_url=cover_url, published_at=published_at, is_active=is_active,
            )

        oldest = create_video("overflow", published_at=now - datetime.timedelta(days=1))
        eligible = [create_video(i).pk for i in range(20)]
        excluded = [
            (oldest, upstream),
            (create_video("old", published_at=now - datetime.timedelta(days=15)), upstream),
            (create_video("inactive", is_active=False), upstream),
            (create_video("published", cover_url=published), published),
            (create_video("empty", cover_url=""), ""),
            (create_video("no-cover", cover_url=None), None),
        ]

        monitor = PortalVideoMonitor(None, None)
        with patch.object(monitor, "_mirror_cover_to_oss", return_value=published) as mirror:
            self.assertTrue(monitor.scan(""))
        self.assertEqual(mirror.call_count, 20)
        self.assertEqual(PortalVideo.objects.filter(pk__in=eligible, cover_url=published).count(), 20)
        for video, expected in excluded:
            video.refresh_from_db()
            self.assertEqual(video.cover_url, expected)

