"""Render Naver search pages with a lazily started, shared Chromium browser."""

import os
import sys
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv4Address
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Playwright, Route

# Page routes do not see redirect hops, so Chromium itself resolves no other host, IP addresses included.
ONLY_NAVER_SEARCH = "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE search.naver.com"


def is_allowed_url(url: str) -> bool:
    """Accept only HTTPS Naver search documents, without credentials or a port."""
    if url != url.lstrip() or "#" in url or any(ord(char) < 32 or ord(char) == 127 for char in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.netloc.lower() == "search.naver.com"
        and parts.path == "/search.naver"
    )


def _start_playwright() -> "Playwright":
    """Import the optional runtime dependency only when rendering starts."""
    from playwright.sync_api import sync_playwright

    return sync_playwright().start()


class Renderer:
    """Reuse one browser and context, closing each request's page."""

    def __init__(self, start: "Callable[[], Playwright] | None" = None) -> None:
        self._start = start or _start_playwright
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None

    def _reset(self) -> None:
        """Drop the browser and its driver, so the next render starts both again."""
        browser, self._browser = self._browser, None
        playwright, self._playwright = self._playwright, None
        self._context = None
        for stop in (browser and browser.close, playwright and playwright.stop):
            if stop is not None:
                try:
                    stop()
                except Exception:
                    pass

    @staticmethod
    def _first_document_only() -> "Callable[[Route], None]":
        """Return a page route that lets out only the page's first request, if it is an allowed navigation."""
        first = True

        def handle(route: "Route") -> None:
            nonlocal first
            allowed = first and route.request.is_navigation_request() and is_allowed_url(route.request.url)
            first = False
            if allowed:
                route.continue_()
            else:
                route.abort()

        return handle

    def render(self, url: str) -> tuple[int, str]:
        """Return HTML or a query-free error, resetting Chromium and its driver after an error."""
        page = None
        try:
            if self._browser is not None and not self._browser.is_connected():
                raise ConnectionError
            if self._browser is None:
                if self._playwright is None:
                    self._playwright = self._start()
                self._browser = self._playwright.chromium.launch(headless=True, chromium_sandbox=True, args=[ONLY_NAVER_SEARCH])
                self._context = self._browser.new_context(locale="ko-KR", java_script_enabled=False)
            assert self._context is not None
            page = self._context.new_page()
            page.route("**/*", self._first_document_only())
            response = page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            if response is None:
                return 502, "네이버 응답 없음"
            if not is_allowed_url(response.url):
                return 502, "허용되지 않은 이동(redirect)"
            if response.status != 200:
                return 502, f"네이버 응답 상태: {response.status}"
            if not is_allowed_url(page.url):
                return 502, "허용되지 않은 이동(redirect)"
            return 200, page.content()
        except Exception as error:
            self._reset()
            return 502, f"브라우저 오류: {type(error).__name__}"
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    self._reset()


class Handler(BaseHTTPRequestHandler):
    """Expose health and rendering without logging the user's search query."""

    renderer = Renderer()

    def _send(self, status: int, body: str, content_type: str = "text/plain; charset=utf-8") -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        try:
            parts = urlsplit(self.path)
        except ValueError:
            self._send(400, "잘못된 요청 주소")
            return
        if parts.path == "/health":
            self._send(200, "ok")
        elif parts.path == "/render":
            urls = parse_qs(parts.query, keep_blank_values=True).get("url", [])
            if len(urls) != 1 or not is_allowed_url(urls[0]):
                self._send(400, "허용되지 않은 네이버 검색 주소")
                return
            status, body = self.renderer.render(urls[0])
            content_type = "text/html; charset=utf-8" if status == 200 else "text/plain; charset=utf-8"
            self._send(status, body, content_type)
        else:
            self._send(404, "찾을 수 없는 경로")

    def do_POST(self) -> None:
        self._send(405, "허용되지 않은 요청 방식")

    do_PUT = do_POST
    do_DELETE = do_POST
    do_PATCH = do_POST

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        method = (getattr(self, "command", None) or "-").split("?", 1)[0]
        path = (getattr(self, "path", None) or "-").split("?", 1)[0]
        sys.stderr.write(f"{method} {path} {code}\n")

    def log_message(self, format: str, *args: object) -> None:
        """Suppress error messages, which can contain the raw request line."""


def allowed_clients(value: str) -> frozenset[str]:
    """Read comma-separated client IPv4 addresses; an empty value allows every client, a malformed one raises."""
    if not value.strip():
        return frozenset()
    return frozenset(str(IPv4Address(part.strip())) for part in value.split(","))


class Server(HTTPServer):
    """Drop connections from clients that are not listed before reading their request."""

    clients: frozenset[str] = frozenset()

    def verify_request(self, request: object, client_address: tuple[str, int]) -> bool:
        address = client_address[0]
        return not self.clients or address in self.clients or IPv4Address(address).is_loopback


def main() -> None:
    """Serve one request at a time on the container's published port."""
    clients = allowed_clients(os.environ.get("NAVER_RENDER_CLIENTS", ""))
    with Server(("0.0.0.0", 8765), Handler) as server:
        server.clients = clients
        server.serve_forever()


if __name__ == "__main__":
    main()
