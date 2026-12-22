"""Offline HTTP and browser lifecycle tests; Playwright is not installed."""

import io
import socket
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlencode

from naver_render import (
    Handler,
    Renderer,
    Server,
    allowed_clients,
    is_allowed_url,
    main,
)

SEARCH = "https://search.naver.com/search.naver"
HTML = "<html>날씨</html>"


class AllowedURLTest(unittest.TestCase):
    def test_only_naver_search_documents_are_allowed(self) -> None:
        for url in (SEARCH, SEARCH + "?query=서울 날씨&where=nexearch"):
            with self.subTest(url=url):
                self.assertTrue(is_allowed_url(url))
        for url in (
            "", "/search.naver", "http://search.naver.com/search.naver",
            "https://example.invalid/search.naver", SEARCH + "/",
            "https://search.naver.com/", "https://search.naver.com:443/search.naver",
            "https://search.naver.com:/search.naver", "https://user@search.naver.com/search.naver",
            "https://user:password@search.naver.com/search.naver", SEARCH + "#top", SEARCH + "#",
            "https://search.naver.com.evil.invalid/search.naver", "https://[bad/search.naver",
            " " + SEARCH, SEARCH + "?query=secret\n",
        ):
            with self.subTest(url=url):
                self.assertFalse(is_allowed_url(url))


class HandlerTest(unittest.TestCase):
    def _request(self, request: bytes) -> tuple[bytes, str, Mock]:
        connection = Mock()
        connection.makefile.return_value = io.BytesIO(request)
        renderer = Mock(render=Mock(return_value=(200, HTML)))
        stderr = io.StringIO()
        with patch.object(Handler, "renderer", renderer), redirect_stderr(stderr):
            Handler(connection, ("client", 0), Mock())
        response = b"".join(call.args[0] for call in connection.sendall.call_args_list)
        return response, stderr.getvalue(), renderer

    def test_health_and_unknown_path(self) -> None:
        for path, status, body in (("/health", 200, b"ok"), ("/missing", 404, None)):
            with self.subTest(path=path):
                response, log, renderer = self._request(f"GET {path} HTTP/1.1\r\n\r\n".encode())
                self.assertIn(f"HTTP/1.0 {status}".encode(), response)
                self.assertEqual(log.splitlines(), [f"GET {path} {status}"])
                renderer.render.assert_not_called()
                if body is not None:
                    self.assertEqual(response.split(b"\r\n\r\n", 1)[1], body)

    def test_render_returns_html_and_logs_only_the_path(self) -> None:
        url = SEARCH + "?query=private-area"
        query = urlencode({"url": url})
        response, log, renderer = self._request(f"GET /render?{query} HTTP/1.1\r\n\r\n".encode())
        renderer.render.assert_called_once_with(url)
        self.assertIn(b"HTTP/1.0 200", response)
        self.assertIn(b"Content-Type: text/html; charset=utf-8", response)
        self.assertEqual(response.split(b"\r\n\r\n", 1)[1], HTML.encode())
        self.assertEqual(log.splitlines(), ["GET /render 200"])
        for secret in ("private-area", query, "url=", "query="):
            self.assertNotIn(secret, log)

    def test_invalid_or_duplicate_url_is_not_rendered(self) -> None:
        for query in ("", "url=", "url=https://example.invalid/", urlencode({"url": [SEARCH, SEARCH]}, doseq=True)):
            with self.subTest(query=query):
                response, log, renderer = self._request(f"GET /render?{query} HTTP/1.1\r\n\r\n".encode())
                self.assertIn(b"HTTP/1.0 400", response)
                self.assertIn(b"Content-Type: text/plain; charset=utf-8", response)
                self.assertEqual(log.splitlines(), ["GET /render 400"])
                renderer.render.assert_not_called()

    def test_write_methods_are_refused_and_other_methods_keep_501(self) -> None:
        for method, status in (("POST", 405), ("PUT", 405), ("DELETE", 405), ("PATCH", 405), ("OPTIONS", 501), ("HEAD", 501)):
            with self.subTest(method=method):
                response, log, renderer = self._request(f"{method} /render?private-area HTTP/1.1\r\n\r\n".encode())
                self.assertIn(f"HTTP/1.0 {status}".encode(), response)
                self.assertEqual(log.splitlines(), [f"{method} /render {status}"])
                self.assertNotIn("private-area", log)
                renderer.render.assert_not_called()

    def test_malformed_request_logs_one_line_without_query_or_traceback(self) -> None:
        response, log, renderer = self._request(b"GET /render?private-area HTTP/1.1 extra\r\n\r\n")
        self.assertIn(b"400", response)
        self.assertEqual(log.splitlines(), ["- - 400"])
        self.assertNotIn("private-area", log)
        self.assertNotIn("Traceback", log)
        renderer.render.assert_not_called()

    def test_upstream_error_is_plain_text(self) -> None:
        with patch.object(Renderer, "render", return_value=(502, "네이버 응답 상태: 403")):
            connection = Mock()
            connection.makefile.return_value = io.BytesIO(
                f"GET /render?{urlencode({'url': SEARCH})} HTTP/1.1\r\n\r\n".encode()
            )
            with redirect_stderr(io.StringIO()):
                Handler(connection, ("client", 0), Mock())
        response = b"".join(call.args[0] for call in connection.sendall.call_args_list)
        self.assertIn(b"HTTP/1.0 502", response)
        self.assertIn(b"Content-Type: text/plain; charset=utf-8", response)
        self.assertNotIn(HTML.encode(), response)

    def test_query_in_an_invalid_method_is_not_logged(self) -> None:
        response, log, _ = self._request(b"GET?private-area /render?private-area HTTP/1.1\r\n\r\n")
        self.assertIn(b"HTTP/1.0 501", response)
        self.assertEqual(log.splitlines(), ["GET /render 501"])
        self.assertNotIn("private-area", log)


class RendererTest(unittest.TestCase):
    def setUp(self) -> None:
        self.response = Mock(status=200, url=SEARCH)
        self.page = Mock(url=SEARCH)
        self.page.goto.return_value = self.response
        self.page.content.return_value = HTML
        self.context = Mock()
        self.context.new_page.return_value = self.page
        self.browser = Mock()
        self.browser.is_connected.return_value = True
        self.browser.new_context.return_value = self.context
        self.chromium = Mock()
        self.chromium.launch.return_value = self.browser
        self.playwright = Mock(chromium=self.chromium)
        self.start = Mock(return_value=self.playwright)
        self.renderer = Renderer(self.start)

    def test_lazy_launch_reuses_browser_and_context_with_new_pages(self) -> None:
        self.start.assert_not_called()
        second_page = Mock(url=SEARCH)
        second_page.goto.return_value = self.response
        second_page.content.return_value = HTML
        self.context.new_page.side_effect = [self.page, second_page]
        self.assertEqual(self.renderer.render(SEARCH), (200, HTML))
        self.assertEqual(self.renderer.render(SEARCH + "?query=weather"), (200, HTML))
        self.start.assert_called_once_with()
        self.chromium.launch.assert_called_once_with(
            headless=True, chromium_sandbox=True, args=["--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE search.naver.com"]
        )
        self.browser.new_context.assert_called_once_with(locale="ko-KR", java_script_enabled=False)
        self.assertEqual(self.context.new_page.call_count, 2)
        for page in (self.page, second_page):
            page.route.assert_called_once()
            page.close.assert_called_once_with()
        self.page.goto.assert_called_once_with(SEARCH, wait_until="domcontentloaded", timeout=30_000)
        self.browser.close.assert_not_called()
        self.playwright.stop.assert_not_called()

    def _decision(self, handler: Callable[[Mock], None], url: str, navigation: bool, resource: str = "document") -> str:
        request = Mock(resource_type=resource, url=url)
        request.is_navigation_request.return_value = navigation
        route = Mock(request=request)
        handler(route)
        self.assertEqual(route.continue_.call_count + route.abort.call_count, 1)
        return "continue" if route.continue_.called else "abort"

    def _page_route(self) -> Callable[[Mock], None]:
        """Render one page and return the route handler it registered."""
        self.page.route.reset_mock()
        self.renderer.render(SEARCH)
        pattern, handler = self.page.route.call_args.args
        self.assertEqual(pattern, "**/*")
        return handler

    def test_only_the_first_request_of_each_page_goes_out(self) -> None:
        for _ in range(2):
            handler = self._page_route()
            self.assertEqual(self._decision(handler, SEARCH, True), "continue")
            self.assertEqual(self._decision(handler, SEARCH, True), "abort")
            for resource in ("script", "stylesheet", "xhr", "image", "media", "font"):
                with self.subTest(resource=resource):
                    self.assertEqual(self._decision(handler, SEARCH, False, resource), "abort")

    def test_first_request_must_be_an_allowed_navigation(self) -> None:
        for url, navigation in (
            ("https://example.invalid/", True),
            ("http://search.naver.com/search.naver", True),
            (SEARCH, False),
        ):
            with self.subTest(url=url, navigation=navigation):
                handler = self._page_route()
                self.assertEqual(self._decision(handler, url, navigation), "abort")
                self.assertEqual(self._decision(handler, SEARCH, True), "abort")

    def test_upstream_status_and_missing_response_never_return_html(self) -> None:
        for response, expected in ((Mock(status=403, url=SEARCH), "403"), (None, "응답 없음")):
            with self.subTest(response=response):
                self.page.reset_mock()
                self.page.goto.return_value = response
                status, body = self.renderer.render(SEARCH)
                self.assertEqual(status, 502)
                self.assertIn(expected, body)
                self.assertNotIn(HTML, body)
                self.page.content.assert_not_called()
                self.page.close.assert_called_once_with()
        self.browser.close.assert_not_called()
        self.playwright.stop.assert_not_called()

    def test_both_response_and_serialized_document_must_stay_on_naver_search(self) -> None:
        for response_url, page_url in (("https://example.invalid/", SEARCH), (SEARCH, "https://example.invalid/")):
            with self.subTest(response_url=response_url, page_url=page_url):
                self.page.reset_mock()
                self.response.url = response_url
                self.page.url = page_url
                status, body = self.renderer.render(SEARCH)
                self.assertEqual(status, 502)
                self.assertIn("redirect", body)
                self.assertNotIn(HTML, body)
                self.page.content.assert_not_called()
                self.page.close.assert_called_once_with()
        self.browser.close.assert_not_called()
        self.playwright.stop.assert_not_called()

    def _assert_stopped_then_restarted(self) -> None:
        """Both parts were stopped once; the next render starts both again."""
        self.browser.close.assert_called_once_with()
        self.playwright.stop.assert_called_once_with()
        self.assertEqual(self.start.call_count, 1)
        self.assertEqual(self.renderer.render(SEARCH), (200, HTML))
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.chromium.launch.call_count, 2)

    def test_errors_stop_browser_and_driver_and_next_render_restarts_both(self) -> None:
        for operation in ("new_context", "new_page", "route", "goto", "content"):
            for failing_stop in ("browser", "playwright"):
                with self.subTest(operation=operation, failing_stop=failing_stop):
                    self.setUp()
                    owner = {"new_context": self.browser, "new_page": self.context}.get(operation, self.page)
                    method = getattr(owner, operation)
                    method.side_effect = TimeoutError(SEARCH + "?query=private-area")
                    stop = self.browser.close if failing_stop == "browser" else self.playwright.stop
                    stop.side_effect = RuntimeError("stopping failed")
                    status, body = self.renderer.render(SEARCH)
                    self.assertEqual(status, 502)
                    self.assertIn("TimeoutError", body)
                    self.assertNotIn("private-area", body)
                    self.assertNotIn(SEARCH, body)
                    if owner is self.page:
                        self.page.close.assert_called_once_with()
                    method.side_effect = None
                    self._assert_stopped_then_restarted()

    def test_launch_error_stops_the_driver_and_next_render_starts_a_new_one(self) -> None:
        self.chromium.launch.side_effect = TimeoutError
        self.assertEqual(self.renderer.render(SEARCH), (502, "브라우저 오류: TimeoutError"))
        self.assertIs(self.chromium.launch.call_args.kwargs["chromium_sandbox"], True)
        self.chromium.launch.assert_called_once()
        self.browser.close.assert_not_called()
        self.playwright.stop.assert_called_once_with()
        self.chromium.launch.side_effect = None
        self.assertEqual(self.renderer.render(SEARCH), (200, HTML))
        self.assertEqual(self.start.call_count, 2)

    def test_disconnected_browser_stops_both_then_next_render_restarts(self) -> None:
        self.assertEqual(self.renderer.render(SEARCH), (200, HTML))
        self.browser.is_connected.return_value = False
        self.browser.close.side_effect = RuntimeError("closing failed")
        status, body = self.renderer.render(SEARCH)
        self.assertEqual(status, 502)
        self.assertIn("ConnectionError", body)
        self.assertEqual(self.context.new_page.call_count, 1)
        self.browser.is_connected.return_value = True
        self._assert_stopped_then_restarted()

    def test_failed_page_close_keeps_the_html_and_stops_both(self) -> None:
        self.page.close.side_effect = RuntimeError("closing failed")
        self.browser.close.side_effect = RuntimeError("closing failed")
        self.assertEqual(self.renderer.render(SEARCH), (200, HTML))
        self.page.close.side_effect = None
        self._assert_stopped_then_restarted()


class ClientLimitTest(unittest.TestCase):
    LISTED = "192.0.2.10"
    UNLISTED = "198.51.100.20"

    def test_empty_or_spaces_lists_no_client(self) -> None:
        for value in ("", "   "):
            with self.subTest(value=value):
                self.assertEqual(allowed_clients(value), frozenset())

    def test_comma_separated_ipv4_addresses(self) -> None:
        self.assertEqual(allowed_clients("192.0.2.10"), {"192.0.2.10"})
        self.assertEqual(allowed_clients(" 192.0.2.10 ,198.51.100.20,  203.0.113.30"), {"192.0.2.10", "198.51.100.20", "203.0.113.30"})

    def test_anything_but_an_ipv4_address_is_an_error(self) -> None:
        for value in ("2001:db8::1", "::ffff:192.0.2.10", "192.0.2.10,", ",", "192.0.2.10,,198.51.100.20", "homeassistant.local", "192.0.2.0/24", "192.0.2.10 198.51.100.20"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                allowed_clients(value)

    def _handled(self, clients: frozenset[str], address: str) -> bool:
        """Accept one silent loopback connection as if it came from address; tell whether it reached the handler."""
        handler = Mock()
        log = io.StringIO()
        with Server(("127.0.0.1", 0), handler) as server, redirect_stderr(log):
            server.clients = clients
            server.timeout = 5
            accept = server.get_request
            with (
                patch.object(server, "get_request", lambda: (accept()[0], (address, 50000))),
                socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as client,
            ):
                server.handle_request()
                self.assertEqual(client.recv(1), b"")
        self.assertEqual(log.getvalue(), "")
        return handler.called

    def test_only_listed_clients_and_loopback_reach_the_handler(self) -> None:
        listed = frozenset({self.LISTED})
        for clients, address, expected in (
            (listed, self.LISTED, True),
            (listed, self.UNLISTED, False),
            (listed, "127.0.0.1", True),
            (frozenset[str](), self.UNLISTED, True),
        ):
            with self.subTest(clients=clients, address=address):
                self.assertIs(self._handled(clients, address), expected)

    def _main(self, environment: dict[str, str]) -> tuple[Mock, list[frozenset[str]]]:
        """Run main with a fake server; return its class and the clients set when it began serving."""
        server_class = MagicMock()
        server = server_class.return_value.__enter__.return_value
        served: list[frozenset[str]] = []
        server.serve_forever.side_effect = lambda: served.append(server.clients)
        with patch("naver_render.Server", server_class), patch.dict("os.environ", environment, clear=True):
            try:
                main()
            except ValueError:
                server_class.assert_not_called()
                raise
        return server_class, served

    def test_main_reads_the_clients_before_serving(self) -> None:
        for environment, clients in (({}, frozenset()), ({"NAVER_RENDER_CLIENTS": self.LISTED}, {self.LISTED})):
            with self.subTest(environment=environment):
                server_class, served = self._main(environment)
                server_class.assert_called_once_with(("0.0.0.0", 8765), Handler)
                self.assertEqual(served, [clients])

    def test_malformed_clients_stop_main_before_the_port_opens(self) -> None:
        with self.assertRaisesRegex(ValueError, "2001:db8::1"):
            self._main({"NAVER_RENDER_CLIENTS": f"{self.LISTED},2001:db8::1"})


if __name__ == "__main__":
    unittest.main()
