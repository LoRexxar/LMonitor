from unittest import mock

from requests.exceptions import ConnectionError
from django.test import SimpleTestCase

from core.chromeheadless import ChromeDriver
from utils.LReq import LReq


class LazyBrowserTests(SimpleTestCase):
    @mock.patch('utils.LReq.ChromeDriver')
    def test_http_errors_do_not_start_chrome(self, driver):
        req = LReq(is_chrome=True)
        req._cfg = {'retries': 0}
        with mock.patch.object(req, 'getResp', side_effect=ConnectionError), \
                mock.patch.object(req, 'postResp', side_effect=ConnectionError), \
                mock.patch.object(req, 'reset_chrome') as reset:
            self.assertFalse(req.get('https://example.org'))
            self.assertFalse(req.post('https://example.org'))
            reset.assert_not_called()
        req.close_driver()
        driver.assert_not_called()

    @mock.patch('utils.LReq.ChromeDriver')
    def test_proxy_and_direct_drivers_are_independent_and_closed_once(self, driver):
        proxy, direct = mock.Mock(), mock.Mock()
        driver.side_effect = [proxy, direct]
        req = LReq(is_chrome=True)
        url = 'https://example.org'
        req.getRespByChrome(url, '', is_proxy=True)
        driver.assert_called_once_with(is_proxy=True)
        self.assertIsNone(req.cs)
        for _ in range(2):
            self.assertIs(req.getRespByChrome(url, ''), direct.get_resp.return_value)
        self.assertEqual(driver.call_args_list, [mock.call(is_proxy=True), mock.call()])
        req.close_driver()
        req.close_driver()
        self.assertIsNone(req.cs)
        self.assertFalse(req.csp)
        proxy.close_driver.assert_called_once()
        direct.close_driver.assert_called_once()

    @mock.patch('utils.LReq.ChromeDriver', side_effect=RuntimeError('浏览器不可用'))
    def test_failed_launch_falls_back_without_repeated_launches(self, driver):
        req = LReq(is_chrome=True)
        with mock.patch.object(req, 'getResp', return_value='网页') as http:
            self.assertEqual(req.getRespByChrome('https://example.org', ''), '网页')
            self.assertFalse(req.getRespByChrome('https://example.org', '', is_origin=1))
            http.assert_called_once()
        driver.assert_called_once()
        self.assertFalse(req.is_chrome)
        self.assertIsNone(req.cs)


class ChromeDriverLifecycleTests(SimpleTestCase):
    @mock.patch("core.chromeheadless.ChromiumPage")
    @mock.patch("core.chromeheadless.ChromiumOptions")
    def test_each_driver_uses_an_automatic_debugging_port(self, options_cls, page_cls):
        options = options_cls.return_value
        for method_name in (
            "no_imgs",
            "mute",
            "headless",
            "set_argument",
            "set_tmp_path",
            "auto_port",
        ):
            getattr(options, method_name).return_value = options

        ChromeDriver()

        options.auto_port.assert_called_once_with()
        page_cls.assert_called_once_with(options)
