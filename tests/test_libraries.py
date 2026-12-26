"""Real timeouts from real HTTP libraries, with no timeout_errors configured."""

import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
import requests

from smart_timeout import SmartTimeout


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(0.6)
        try:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        except ConnectionError:
            pass  # the client gave up, as intended

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def with_requests(url, timeout):
    with requests.Session() as session:
        session.trust_env = False
        session.get(url, timeout=timeout)


def with_httpx(url, timeout):
    httpx.get(url, timeout=timeout, trust_env=False)


def with_urllib(url, timeout):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    opener.open(url, timeout=timeout).read()


@pytest.mark.parametrize(
    ("fetch", "error"),
    [
        (with_requests, requests.Timeout),
        (with_httpx, httpx.TimeoutException),
        (with_urllib, (TimeoutError, urllib.error.URLError)),
    ],
)
def test_library(server, fetch, error):
    smart = SmartTimeout(default=0.2, floor=0.1)
    with pytest.raises(error), smart.call("slow") as timeout:
        fetch(server + "/slow", timeout)
    assert smart.get("slow") == 0.4

    for _ in range(2):  # keep retrying: it backs off until the call fits
        try:
            with smart.call("slow") as timeout:
                fetch(server + "/slow", timeout)
        except error:
            pass
    assert smart.stats("slow").samples == 1
