# -*- coding: UTF-8 -*-
import base64
import functools
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import zlib
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from webgrep import __version__
from webgrep.__main__ import (decode_text, free_path, get_origin, main, neutralize, parse_srcset,
                              prepare_temp_dir, safe_path)
from webgrep.common import LimitExceeded
from webgrep.handlers import IMAGE_TOOLS, css_unminifier, extract_sources, run_tool, tesseract


# 1x1 transparent PNG
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")
PAGE = """<html>
<head>
  <title>Test page</title>
  <link rel="stylesheet" href="style.css">
  <script src="script.js"></script>
  <script>var inline_flag = "FLAG-INLINE-SCRIPT";</script>
  <style>.inline { content: "FLAG-INLINE-STYLE"; }</style>
</head>
<body>
  <p>Welcome to the FLAG-PAGE test</p>
  <img src="img.png">
  <img src="data:image/png;base64,{png}">
  <img src="missing.png">
</body>
</html>
"""
SCRIPT = 'function f(){var a="FLAG-SCRIPT";return a}'
STYLE = ".a{color:red;background:url('bg.png')}.b{content:\"FLAG-STYLE\"}" + ".c{margin:0}" * 30


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    (root / "index.html").write_text(PAGE.replace("{png}", base64.b64encode(PNG).decode()))
    (root / "script.js").write_text(SCRIPT)
    (root / "style.css").write_text(STYLE)
    (root / "img.png").write_bytes(PNG)
    (root / "bg.png").write_bytes(PNG)
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:{}/".format(server.server_address[1])
    server.shutdown()


def run(monkeypatch, capsys, tmp_path, *argv):
    monkeypatch.setattr(sys, "argv", ["webgrep", "-d", "--temp-dir", str(tmp_path / "webgrep")] + list(argv))
    with pytest.raises(SystemExit) as e:
        main()
    # strip grep's color codes
    return e.value.code, re.sub(r"\x1b\[[0-9;]*[mK]", "", capsys.readouterr().out)


def test_version(monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, tmp_path, "-V")
    assert code == 0
    assert "webgrep {}".format(__version__) in out


def test_no_pattern(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "argv", ["webgrep", "-e"])
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 2


def test_page_only(site, monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, tmp_path, "FLAG", site)
    assert code == 0
    assert "FLAG-PAGE" in out
    # resources are not grepped by default
    assert "FLAG-SCRIPT" not in out
    assert "FLAG-STYLE\"" not in out
    # the temporary folder is removed without --keep-files
    assert not (tmp_path / "webgrep").exists()


def test_inline_items(site, monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, tmp_path, "FLAG-INLINE", site)
    assert code == 0
    assert "FLAG-INLINE-SCRIPT" in out
    assert "FLAG-INLINE-STYLE" in out


def test_local_resources(site, monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "--verbose", "-o", "FLAG-[A-Z]*", site)
    assert code == 0
    for flag in ["FLAG-PAGE", "FLAG-SCRIPT", "FLAG-STYLE"]:
        assert flag in out


def test_all_resources_and_headers(site, monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, tmp_path, "-R", "-i", "--include-headers", "--cookie", "a=b",
                    "--referer", site, "content-type", site)
    assert code == 0
    assert "Content-type" in out or "Content-Type" in out


def test_regexp_option(site, monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, tmp_path, "-E", "-e", "FLAG-(PAGE|NONE)", "-m", "1", site)
    assert code == 0
    assert "FLAG-PAGE" in out


def test_shell_metacharacters_not_interpreted(site, monkeypatch, capsys, tmp_path):
    # the pattern and file names are passed to grep as arguments, never through a shell
    code, out = run(monkeypatch, capsys, tmp_path, "FLAG$(echo -PAGE)", site)
    assert code == 1
    assert "FLAG-PAGE" not in out


def test_keep_files(site, monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, tmp_path, "--keep-files", "-r", "FLAG-SCRIPT", site)
    assert code == 0
    assert "FLAG-SCRIPT" in out
    assert (tmp_path / "webgrep" / "cache.json").exists()


def test_local_file(monkeypatch, capsys, tmp_path):
    page = tmp_path / "page.html"
    page.write_text("<html><body>FLAG-LOCAL</body></html>")
    code, out = run(monkeypatch, capsys, tmp_path, "FLAG", page.as_uri())
    assert code == 0
    assert "FLAG-LOCAL" in out


@pytest.mark.parametrize("parts, expected", [
    (("host", "a/b", "c.png"), "host/a/b/c.png"),
    (("host", "../../x", "y"), "host/_/_/x/y"),
    (("..", "", ".."), "_/_"),
    (("", "/etc", "passwd"), "etc/passwd"),
    (("-f@host", "", "x"), "_f@host/x"),
    (("@host", "", "x"), "_host/x"),
])
def test_safe_path(parts, expected):
    assert safe_path(*parts) == expected


def test_no_write_outside_temp_dir(site, tmp_path_factory, monkeypatch, capsys, tmp_path):
    payload = base64.b64encode(b"ESCAPED").decode()
    page = tmp_path_factory.getbasetemp() / "site0" / "evil.html"
    page.write_text("""<p>FLAG-EVIL</p>
<img src="{0}../../img.png">
<img src="data:image/x/../evil.html_image-001.y/z;none,...">
<img src="data:image/y/../../../../data.txt;base64,{1}">""".format(site, payload))
    code, out = run(monkeypatch, capsys, tmp_path, "--keep-files", "-r", "FLAG", site + "evil.html")
    assert code == 0
    assert "FLAG-EVIL" in out
    # everything written is inside the temporary folder
    assert [p.name for p in tmp_path.iterdir()] == ["webgrep"]


def test_default_temp_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    first, second = prepare_temp_dir(), prepare_temp_dir()
    assert first != second
    # with --keep-files, the folder and its content are reused
    kept = prepare_temp_dir(keep=True)
    (tmp_path / os.path.basename(kept) / "cache.json").write_text("{}")
    assert prepare_temp_dir(keep=True) == kept
    assert os.listdir(kept) == ["cache.json"]
    for path in [first, second, kept]:
        assert os.stat(path).st_mode & 0o777 == 0o700


def test_default_temp_dir_removed(site, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["webgrep", "-d", "FLAG", site])
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 0
    assert "FLAG" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("keep", [False, True])
def test_unsafe_temp_dir_refused(monkeypatch, tmp_path, keep):
    folder = tmp_path / "shared"
    folder.mkdir()
    (folder / "file").write_text("content")
    folder.chmod(0o777)
    with pytest.raises(PermissionError, match="writable by any user"):
        prepare_temp_dir(str(folder), keep)
    folder.chmod(0o700)
    uid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: uid + 1)
    with pytest.raises(PermissionError, match="owned by another user"):
        prepare_temp_dir(str(folder), keep)
    # a refused folder is left untouched
    assert (folder / "file").exists()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_keep_files_with_another_url(site, monkeypatch, capsys, tmp_path, host):
    page, script = site.replace("127.0.0.1", host), site.replace("127.0.0.1", host) + "script.js"
    code, out = run(monkeypatch, capsys, tmp_path, "--keep-files", "FLAG-INLINE", page)
    assert code == 0
    assert "FLAG-INLINE-SCRIPT" in out
    # mark the cached copy, to tell it from a new download
    folder = tmp_path / "webgrep" / page.split("/")[2]
    (folder / "index.html").write_text("FLAG-CACHED")
    # the cached URL is grepped from the cache, including its inline items, and the new one is downloaded
    code, out = run(monkeypatch, capsys, tmp_path, "--keep-files", "FLAG", page, script)
    assert code == 0
    for flag in ["FLAG-CACHED", "FLAG-INLINE-SCRIPT", "FLAG-SCRIPT"]:
        assert flag in out
    assert "FLAG-PAGE" not in out


HTML, JS, CSS = "<html><body><p>FLAG {}</p></body></html>", 'var a="FLAG {}";', '.a{{content:"FLAG {}"}}'


@pytest.fixture
def serve():
    """ Serve a single response with the given Content-Type and body. """
    servers = []
    def _serve(content_type, body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        servers.append(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=servers[-1].serve_forever, args=(0.01, ), daemon=True).start()
        return "http://127.0.0.1:{}/".format(servers[-1].server_address[1])
    yield _serve
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("content_type, template, word, encoding", [
    ("text/html; charset=iso-8859-1", HTML, "caf\u00e9", "latin-1"),
    ("text/html; charset=windows-1251", HTML, "\u043f\u0440\u0438\u0432\u0435\u0442", "cp1251"),
    ('text/html; charset="Shift_JIS"', HTML, "\u65e5\u672c\u8a9e", "shift_jis"),
    ("text/html; charset=utf-8", HTML, "caf\u00e9", "utf-8"),
    ("text/html", HTML, "caf\u00e9", "utf-8"),
    ("text/html", "<meta charset=windows-1251>" + HTML, "\u043f\u0440\u0438\u0432\u0435\u0442", "cp1251"),
    ("text/html", HTML, "caf\u00e9", "utf-16"),
    # wrong or unknown charset
    ("text/html; charset=us-ascii", HTML, "caf\u00e9", "utf-8"),
    ("text/html; charset=foo", HTML, "caf\u00e9", "utf-8"),
    ("text/html; charset=hex", HTML, "caf\u00e9", "utf-8"),
    ("text/javascript; charset=iso-8859-1", JS, "caf\u00e9", "latin-1"),
    ("text/javascript", JS, "caf\u00e9", "latin-1"),
    ("text/javascript", JS, "caf\u00e9", "utf-8"),
    ("text/css; charset=iso-8859-1", CSS, "caf\u00e9", "latin-1"),
    ("text/css", '@charset "windows-1251";' + CSS, "\u043f\u0440\u0438\u0432\u0435\u0442", "cp1251"),
    ("text/plain; charset=windows-1251", "FLAG {}", "\u043f\u0440\u0438\u0432\u0435\u0442", "cp1251"),
])
def test_charset(serve, monkeypatch, capsys, tmp_path, content_type, template, word, encoding):
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    url = serve(content_type, template.format(word).encode(encoding))
    code, out = run(monkeypatch, capsys, tmp_path, "-o", "FLAG " + word, url)
    assert code == 0
    assert out.strip() == "FLAG " + word


def test_invalid_bytes_replaced():
    assert decode_text(b"\xef\xf0\x98", charset="cp1251") == "\u043f\u0440\ufffd"


def test_binary_content_unchanged(serve, monkeypatch, capsys, tmp_path):
    data = b"%PDF-1.7 FLAG " + bytes(range(256))
    url = serve("application/pdf", data)
    code, _ = run(monkeypatch, capsys, tmp_path, "--keep-files", "-a", "FLAG", url)
    assert code == 0
    assert (tmp_path / "webgrep" / url.split("/")[2] / "index.html").read_bytes() == data


@pytest.fixture(scope="module")
def tls_site(tmp_path_factory):
    """ Serve a page over HTTPS with a self-signed certificate. """
    if shutil.which("openssl") is None:
        pytest.skip("openssl is required for generating a certificate")
    root = tmp_path_factory.mktemp("tls")
    (root / "site").mkdir()
    (root / "site" / "index.html").write_text("<html><body>FLAG-TLS</body></html>")
    cert, key = str(root / "cert.pem"), str(root / "key.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert], check=True,
                   capture_output=True)
    requests_seen = []

    class Handler(QuietHandler):
        def do_GET(self):
            requests_seen.append(self.path)
            super().do_GET()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(root / "site")))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, args=(0.01, ), daemon=True).start()
    yield "https://127.0.0.1:{}/".format(server.server_address[1]), cert, requests_seen
    server.shutdown()
    server.server_close()


@pytest.fixture
def no_ca_bundle(monkeypatch):
    for name in ["REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"]:
        monkeypatch.delenv(name, raising=False)


def test_tls_certificate_verified(tls_site, no_ca_bundle, monkeypatch, capsys, tmp_path):
    url, _, requests_seen = tls_site
    requests_seen.clear()
    code, out = run(monkeypatch, capsys, tmp_path, "--cookie", "a=b", "FLAG", url)
    assert code == 2
    assert "FLAG-TLS" not in out
    # the request, hence the cookie, is not sent
    assert requests_seen == []


@pytest.mark.parametrize("option", ["-k", "--insecure"])
def test_tls_insecure(tls_site, no_ca_bundle, monkeypatch, capsys, tmp_path, option):
    code, out = run(monkeypatch, capsys, tmp_path, option, "FLAG", tls_site[0])
    assert code == 0
    assert "FLAG-TLS" in out


@pytest.mark.parametrize("name", ["REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"])
def test_tls_ca_bundle(tls_site, no_ca_bundle, monkeypatch, capsys, tmp_path, name):
    monkeypatch.setenv(name, tls_site[1])
    code, out = run(monkeypatch, capsys, tmp_path, "FLAG", tls_site[0])
    assert code == 0
    assert "FLAG-TLS" in out


def test_tls_error_skips_resource_only(tls_site, serve, no_ca_bundle, monkeypatch, capsys, tmp_path):
    page = '<p>FLAG-PAGE</p><img src="{}x.png"><script src="data:text/javascript;base64,{}"></script>'
    url = serve("text/html", page.format(tls_site[0], base64.b64encode(b'a="FLAG-AFTER"').decode()).encode())
    code, out = run(monkeypatch, capsys, tmp_path, "-R", "FLAG", url)
    assert code == 0
    assert "FLAG-PAGE" in out
    # what follows the failed resource is still grepped, on its own
    assert re.search(r'^a = "FLAG-AFTER"', out, re.M)


def test_failed_resource_not_cached(site, monkeypatch, capsys, tmp_path):
    for _ in range(2):  # the second run uses the cache ; the page refers to a missing image
        code, out = run(monkeypatch, capsys, tmp_path, "--keep-files", "-r", "FLAG", site)
        assert code == 0
        assert "FLAG-PAGE" in out
    assert "missing.png" not in (tmp_path / "webgrep" / "cache.json").read_text()


@pytest.mark.parametrize("url, same", [
    ("http://example.com/a/b.png", True),
    ("HTTP://EXAMPLE.com:80/", True),
    ("http://user@example.com/", True),
    ("https://example.com/", False),
    ("http://example.com:8080/", False),
    ("http://sub.example.com/", False),
    ("http://example.com@evil.com/", False),
    # urllib.parse finds example.com, but the request goes to evil.com
    ("http://evil.com\\@example.com/", False),
])
def test_get_origin(url, same):
    assert (get_origin(url) == get_origin("http://example.com/")) is same


def test_cookie_same_origin_only(monkeypatch, capsys, tmp_path):
    cookies, ports = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            cookies[(self.server.server_address[1], self.path)] = self.headers.get("Cookie")
            main_port, other_port = ports
            other = "http://127.0.0.1:{}/".format(other_port)
            if self.path == "/redirect.png":
                self.send_response(302)
                self.send_header("Location", other + "redirected.png")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            # the second same-origin image comes after the external one
            body = '<img src="a.png"><img src="{0}b.png"><img src="c.png"><img src="redirect.png">'.format(other)
            body = body.encode() if self.path == "/" else PNG
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if self.path == "/" else "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    for server in servers:
        ports.append(server.server_address[1])
        threading.Thread(target=server.serve_forever, args=(0.01, ), daemon=True).start()
    try:
        code, _ = run(monkeypatch, capsys, tmp_path, "-R", "--cookie", "session=secret", "FLAG",
                      "http://127.0.0.1:{}/".format(ports[0]))
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
    assert code == 1
    assert cookies == {
        (ports[0], "/"): "session=secret",
        (ports[0], "/a.png"): "session=secret",
        (ports[1], "/b.png"): None,
        (ports[0], "/c.png"): "session=secret",
        (ports[0], "/redirect.png"): "session=secret",
        (ports[1], "/redirected.png"): None,
    }


@pytest.fixture
def web():
    """ Serve responses given as a dictionary of paths and (Content-Type, body) or, for a redirection, a URL. """
    servers = []

    def _web(responses):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                response = responses.get(self.path)
                if callable(response):
                    response = response()
                redirect = isinstance(response, str)
                ctype, body, *status = ("text/plain", "") if redirect or response is None else response
                body = body if isinstance(body, bytes) else body.encode()
                self.send_response(status[0] if status else 302 if redirect else 404 if response is None else 200)
                if redirect:
                    self.send_header("Location", response)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:  # client gone
                    pass

            def log_message(self, *args):
                pass
        servers.append(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=servers[-1].serve_forever, args=(0.01, ), daemon=True).start()
        return "http://127.0.0.1:{}".format(servers[-1].server_address[1])
    yield _web
    for server in servers:
        server.shutdown()
        server.server_close()


LAST = {"/last.js": ("text/javascript", 'var a="FLAG-LAST";')}


@pytest.mark.parametrize("suffix", ["", "/", "/?u=a/b"])
def test_relative_links(web, monkeypatch, capsys, tmp_path, suffix):
    page = ("text/html", '<script src="last.js"></script>')
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "FLAG", web({"/": page, "/?u=a/b": page, **LAST}) + suffix)
    assert code == 0
    assert "FLAG-LAST" in out


def test_base_url(web, monkeypatch, capsys, tmp_path):
    url = web({"/": ("text/html", '<base href="/sub/"><script src="a.js"></script>'),
               "/sub/a.js": ("text/javascript", 'var a="FLAG-SUB";')})
    assert "FLAG-SUB" in run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url)[1]


def test_redirected_page(web, monkeypatch, capsys, tmp_path):
    other = web({"/x/": ("text/html", '<script src="a.js"></script>'),
                 "/x/a.js": ("text/javascript", 'var a="FLAG-REDIRECTED";')})
    url = web({"/": other + "/x/"})
    assert "FLAG-REDIRECTED" in run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url)[1]


@pytest.mark.parametrize("item", [
    '<img src="http://127.0.0.1:1/x.png">',
    '<img src="http://[bad/x.png">',
    '<img src="blob:abc">',
    '<img src="data:,x">',
    '<img src="data:image/png">',
    '<img src="data:image/png;base64,abcde">',
    '<img src="data:image/svg+xml;charset=utf-8,%3Csvg%3E%3C/svg%3E">',
    '<style>p{background:url(missing.png)}</style>',
    '<script></script><style></style>',
])
def test_bad_item_does_not_stop(web, monkeypatch, capsys, tmp_path, item):
    url = web({"/": ("text/html", item + '<script src="last.js"></script>'), **LAST})
    code, out = run(monkeypatch, capsys, tmp_path, "-R", "FLAG", url)
    assert code == 0
    assert "FLAG-LAST" in out


def test_failing_handler_does_not_stop(site, monkeypatch, capsys, tmp_path):
    def fail(*args):
        raise RuntimeError("failure")
    monkeypatch.setattr("jsbeautifier.beautify", fail)
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "FLAG", site)
    assert code == 0
    # the original content is grepped
    for flag in ["FLAG-SCRIPT", "FLAG-INLINE-SCRIPT", "FLAG-STYLE"]:
        assert flag in out


def test_bad_url_does_not_stop(site, monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, tmp_path, "FLAG", "http://127.0.0.1:1/", site)
    assert code == 2
    assert "FLAG-PAGE" in out


def test_inline_style_image(web, monkeypatch, capsys, tmp_path):
    seen = []
    url = web({"/": ("text/html", "<style>p{background:url( 'a.png' )}</style>"),
               "/a.png": lambda: seen.append(1) or ("image/png", PNG)})
    run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url)
    assert seen == [1]


def test_file_and_folder_with_same_name(web, monkeypatch, capsys, tmp_path):
    names = ["a", "a/b.js", "c/d.js", "c"]
    url = web({"/": ("text/html", "".join('<script src="{}"></script>'.format(n) for n in names)),
               **{"/" + n: ("text/javascript", 'var a="FLAG-{}";'.format(i)) for i, n in enumerate(names)}})
    for _ in range(2):  # the second run uses the cache
        out = run(monkeypatch, capsys, tmp_path, "--keep-files", "-r", "FLAG", url)[1]
        for i in range(len(names)):
            assert "FLAG-{}".format(i) in out


def test_free_path(tmp_path):
    (tmp_path / "a").write_text("")
    (tmp_path / "b").mkdir()
    assert free_path(str(tmp_path), "a/x") == "a_/x"
    assert free_path(str(tmp_path), "b") == "b_"
    assert free_path(str(tmp_path), "b/x") == "b/x"
    assert free_path(str(tmp_path), "a") == "a"


def test_query_variants(web, monkeypatch, capsys, tmp_path):
    url = web({"/": ("text/html", '<script src="a.js?v=1"></script><script src="a.js?v=2"></script>'),
               "/a.js?v=1": ("text/javascript", 'var a="FLAG-1";'),
               "/a.js?v=2": ("text/javascript", 'var a="FLAG-2";')})
    for _ in range(2):  # the second run uses the cache
        out = run(monkeypatch, capsys, tmp_path, "--keep-files", "-r", "FLAG", url)[1]
        assert "FLAG-1" in out and "FLAG-2" in out


def test_timeout(web, monkeypatch, capsys, tmp_path):
    release = threading.Event()
    url = web({"/": ("text/html", '<script src="slow.js"></script><script src="last.js"></script>'), **LAST,
               "/slow.js": lambda: release.wait(10) and None})
    start = time.monotonic()
    try:
        code, out = run(monkeypatch, capsys, tmp_path, "--timeout", "0.3", "-r", "FLAG", url)
    finally:
        release.set()
    assert time.monotonic() - start < 8
    assert code == 0
    assert "FLAG-LAST" in out


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "x"])
def test_bad_timeout(monkeypatch, capsys, tmp_path, value):
    assert run(monkeypatch, capsys, tmp_path, "--timeout=" + value, "FLAG", "http://127.0.0.1:1/")[0] == 2


@pytest.mark.parametrize("argv, expected", [
    (["FLAG-PAGE", "{}"], 0),
    (["NOTHING", "{}"], 1),
    (["a\\(", "{}"], 2),
    (["FLAG-PAGE", "{}nothing"], 2),
    (["FLAG-PAGE", "{}", "{}nothing"], 2),
    (["-q", "FLAG-PAGE", "{}", "{}nothing"], 0),
    (["FLAG-PAGE"], 2),
])
def test_exit_code(site, monkeypatch, capsys, tmp_path, argv, expected):
    assert run(monkeypatch, capsys, tmp_path, *[a.replace("{}", site) for a in argv])[0] == expected


def test_exit_code_from_cache(site, monkeypatch, capsys, tmp_path):
    for pattern, expected in [("FLAG-PAGE", 0), ("FLAG-PAGE", 0), ("NOTHING", 1)]:
        assert run(monkeypatch, capsys, tmp_path, "--keep-files", pattern, site)[0] == expected


def test_grep_error_once(site, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "argv", ["webgrep", "-d", "-r", "--temp-dir", str(tmp_path / "webgrep"), "a\\(", site])
    with pytest.raises(SystemExit):
        main()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("grep: ") == 1


@pytest.mark.parametrize("options, colored", [([], False), (["--color=always"], True), (["--colour", "never"], False)])
def test_color(site, monkeypatch, capsys, tmp_path, options, colored):
    monkeypatch.setattr(sys, "argv", ["webgrep", "-d", "--temp-dir", str(tmp_path / "webgrep"), "FLAG-PAGE", site] +
                        options)
    with pytest.raises(SystemExit):
        main()
    out = capsys.readouterr().out
    assert ("\x1b[" in out) is colored
    if not colored:  # exactly what grep outputs, without any additional line
        assert out == "<p>Welcome to the FLAG-PAGE test</p>\n"


def test_pattern_file(site, monkeypatch, capsys, tmp_path):
    (tmp_path / "patterns").write_text("NOTHING\nFLAG-SCRIPT\n")
    monkeypatch.chdir(tmp_path)
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "-f", "patterns", site)
    assert code == 0
    assert "FLAG-SCRIPT" in out and "FLAG-PAGE" not in out
    assert run(monkeypatch, capsys, tmp_path, "-f", "missing", site)[0] == 2


def test_empty_embedded_data(web, monkeypatch, capsys, tmp_path):
    url = web({"/": ("text/html", '<p>FLAG</p><img src="data:,"><img src="data:image/png;base64,">')})
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "--include-headers", "-o", "FLAG", url)
    assert code == 0
    assert out == "FLAG\n"


@pytest.mark.parametrize("argv", [
    ["-o", "FLAG-PAGE", "{}", "{}style.css"],
    ["FLAG-PAGE", "-o", "{}", "{}style.css"],
    ["-o", "-e", "FLAG-PAGE", "{}", "{}style.css"],
    ["{}", "-e", "FLAG-PAGE", "-o", "{}style.css"],
])
def test_argument_order(site, monkeypatch, capsys, tmp_path, argv):
    code, out = run(monkeypatch, capsys, tmp_path, *[a.replace("{}", site) for a in argv])
    assert code == 0
    assert out == "FLAG-PAGE\n"


def test_closed_output(site, tmp_path):
    read, write = os.pipe()
    os.close(read)
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    p = subprocess.run([sys.executable, "-m", "webgrep", "-d", "-s", "-r", "--temp-dir", str(tmp_path / "webgrep"),
                        "FLAG", site], stdout=write, stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": src},
                       timeout=60)
    os.close(write)
    assert p.returncode == 2
    assert b"BrokenPipe" not in p.stderr and b"Broken pipe" not in p.stderr
    assert not (tmp_path / "webgrep").exists()


@pytest.fixture
def proxied(web, monkeypatch):
    """ Serve a proxy and two sites, the second one redirecting to the first one. """
    for name in ["http_proxy", "https_proxy", "all_proxy", "no_proxy"]:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    direct = web({"/": ("text/html", "<p>FLAG-DIRECT</p>")})
    # a request sent to a proxy holds the full URL
    proxy = web({direct + "/": ("text/html", "<p>FLAG-PROXY</p>")})
    return proxy, direct, web({"/": direct + "/"})


def grep_flag(monkeypatch, capsys, tmp_path, *argv):
    monkeypatch.setattr(sys, "argv", ["webgrep", "--temp-dir", str(tmp_path / "webgrep"), "-o", "FLAG-[A-Z]*", *argv])
    with pytest.raises(SystemExit) as e:
        main()
    return e.value.code, capsys.readouterr().out.strip()


def test_proxy(proxied, monkeypatch, capsys, tmp_path):
    proxy, direct, redirect = proxied
    grep = functools.partial(grep_flag, monkeypatch, capsys, tmp_path)
    assert grep("--http-proxy", proxy, direct) == (0, "FLAG-PROXY")
    assert grep(direct) == (0, "FLAG-DIRECT")  # the previous setting is not kept
    monkeypatch.setenv("http_proxy", proxy)
    assert grep(direct) == (0, "FLAG-PROXY")
    assert grep("-d", direct) == (0, "FLAG-DIRECT")
    assert grep("-d", redirect) == (0, "FLAG-DIRECT")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    assert grep(direct) == (0, "FLAG-DIRECT")
    assert grep("--http-proxy", proxy, direct) == (0, "FLAG-PROXY")


def test_unreachable_proxy(proxied, monkeypatch, capsys, tmp_path):
    _, direct, _ = proxied
    grep = functools.partial(grep_flag, monkeypatch, capsys, tmp_path)
    assert grep("--http-proxy", "http://127.0.0.1:1", direct) == (2, "")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    assert grep(direct) == (2, "")


def test_local_page_with_resources(monkeypatch, capsys, tmp_path):
    folder = tmp_path / "saved page"
    folder.mkdir()
    (folder / "page.html").write_text('<script>var a="FLAG-INLINE";</script><link rel="stylesheet" href="a.css?v=1">'
                                      '<script src="a.js"></script><img src="a.png">')
    (folder / "a.css").write_text(STYLE)
    (folder / "a.js").write_text(SCRIPT)
    (folder / "a.png").write_bytes(PNG)
    url = (folder / "page.html").as_uri()
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "--include-headers", "FLAG", url)
    assert code == 0
    for line in ['var a = "FLAG-INLINE";', 'var a = "FLAG-SCRIPT";', "FLAG-STYLE"]:  # beautified
        assert line in out
    code, out = run(monkeypatch, capsys, tmp_path, "FLAG", url)
    assert "FLAG-INLINE" in out and "FLAG-SCRIPT" not in out


def test_remote_page_cannot_use_local_files(web, monkeypatch, capsys, tmp_path):
    local = tmp_path / "local.js"
    local.write_text('var a="FLAG-LOCAL";')
    link = '<script src="{}"></script>'.format(local.as_uri())
    url = web({"/": ("text/html", "<p>FLAG-PAGE</p>" + link + '<script src="redirect.js"></script>'),
               "/base": ("text/html", '<base href="{}/"><script src="local.js"></script>'.format(tmp_path.as_uri())),
               "/redirect.js": local.as_uri(), "/redirect": local.as_uri()})
    for path, expected in [("/", 0), ("/base", 1), ("/redirect", 2)]:
        code, out = run(monkeypatch, capsys, tmp_path, "-R", "FLAG", url + path)
        assert code == expected
        assert "FLAG-LOCAL" not in out


def unminify(css):
    return css_unminifier(types.SimpleNamespace(type="style", content=css.encode()), maxlen=0).decode()


@pytest.mark.parametrize("css, expected", [
    (".a{color:red}.b{margin:0;padding:0;}", ".a {\n  color:red\n}\n.b {\n  margin:0;\n  padding:0;\n}\n"),
    ("@media print{.a{margin:0}}", "@media print {\n  .a {\n  margin:0\n}\n}\n"),
    (".a {\n  color: red;\n}\n", ".a {\n  color: red;\n}\n"),
    ("/* FLAG{a;b} */.a{b:c}", "/* FLAG{a;b} */\n.a {\n  b:c\n}\n"),
    ('.a{content:"FLAG{a;\\"}"}', '.a {\n  content:"FLAG{a;\\"}"\n}\n'),
    (".a{content:'FLAG{a;}'}", ".a {\n  content:'FLAG{a;}'\n}\n"),
    (".a{b:url(data:image/png;base64,AAAA)}", ".a {\n  b:url(data:image/png;base64,AAAA)\n}\n"),
    ("/* unterminated {;}", "/* unterminated {;}\n"),
])
def test_css_unminifier(css, expected):
    assert unminify(css) == expected


@pytest.mark.parametrize("item", ["/*", "url(", '"', "'", "{ ", "; ", "} ", " ", "\\"])
def test_css_unminifier_linear(item):
    start = time.monotonic()
    unminify(item * 200000)
    assert time.monotonic() - start < 5


def test_image_embedded_in_minified_style(web, monkeypatch, capsys, tmp_path):
    data = base64.b64encode(PNG + b"FLAG-EMBEDDED").decode()
    seen = []
    monkeypatch.setitem(IMAGE_TOOLS, "raw", ("function", lambda r: seen.append(open(r.abs_fn, "rb").read()), None))
    css = ".a{margin:0;background:url(data:image/png;base64," + data + ")}" + ".b{c:d}" * 50
    url = web({"/a.css": ("text/css", css)})
    run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url + "/a.css")
    assert seen == [PNG + b"FLAG-EMBEDDED"]


@pytest.mark.parametrize("text, colors, expected", [
    ("a\tb\n", False, "a\tb\n"),
    ("caf\u00e9 \u65e5\n", False, "caf\u00e9 \u65e5\n"),
    ("a\r\nb\rc", False, "a\nb^Mc"),
    ("\x1b[2J\x07\x7f\x9b2J", True, "^[[2J^G^?\\x9b2J"),
    ("\x1b[01;31m\x1b[KFLAG\x1b[m\x1b[K", True, "\x1b[01;31m\x1b[KFLAG\x1b[m\x1b[K"),
    ("\x1b[01;31m\x1b[KFLAG", False, "^[[01;31m^[[KFLAG"),
])
def test_neutralize(text, colors, expected):
    assert neutralize(text, colors) == expected


@pytest.mark.parametrize("terminal", [False, True])
def test_escape_sequences(web, monkeypatch, capsys, tmp_path, terminal):
    url = web({"/": ("text/html", 'FLAG\x1b[2J<img src="http://127.0.0.1:1/\x1b[2J.png">')})
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(sys, "argv", ["webgrep", "-d", "-R", "--temp-dir", str(tmp_path / "webgrep"), "FLAG", url])
    monkeypatch.setattr(sys.stdout, "isatty", lambda: terminal)
    with pytest.raises(SystemExit):
        main()
    captured = capsys.readouterr()
    assert ("\x1b[2J" in captured.out) is not terminal
    assert ("\x1b[01;31m" in captured.out) is terminal
    assert "\x1b[2J" not in captured.err


@pytest.mark.parametrize("where", ["headers", "body"])
def test_max_time(monkeypatch, capsys, tmp_path, where):
    stop = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # send data slowly, so that --timeout does not apply
            self.wfile.write(b"HTTP/1.0 200 OK\r\n" + (b"X: " if where == "headers" else b"\r\n"))
            try:
                while not stop.wait(0.05):
                    self.wfile.write(b"x")
            except OSError:
                pass

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01, ), daemon=True).start()
    start = time.monotonic()
    try:
        code, _ = run(monkeypatch, capsys, tmp_path, "--max-time", "0.5", "FLAG",
                      "http://127.0.0.1:{}/".format(server.server_address[1]))
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
    assert code == 2
    assert time.monotonic() - start < 8


def test_max_size(web, monkeypatch, capsys, tmp_path):
    url = web({"/": ("text/html", '<script src="big.js"></script><img src="big.png"><script src="last.js"></script>'),
               "/big.js": ("text/javascript", "var a='FLAG-BIG';" + " " * 20000), "/big.png": ("image/png", PNG * 300),
               **LAST})
    code, out = run(monkeypatch, capsys, tmp_path, "--max-size", "0.01", "--keep-files", "-r", "FLAG", url)
    assert code == 0
    assert "FLAG-LAST" in out and "FLAG-BIG" not in out
    assert not list((tmp_path / "webgrep").glob("*/big*"))
    assert "FLAG-BIG" in run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url)[1]


def test_repeated_resource(web, monkeypatch, capsys, tmp_path):
    seen = []

    def script():
        seen.append(1)
        return "text/javascript", 'var a="FLAG";'
    page = ("text/html", '<script src="a.js"></script><script src="/a.js"></script><script src="a.js#x"></script>')
    url = web({"/": page, "/other": page, "/a.js": script})
    out = run(monkeypatch, capsys, tmp_path, "-r", "-o", "FLAG", url)[1]
    assert (len(seen), out) == (1, "FLAG\n")
    # but it is processed for each requested page
    run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url, url + "/other")
    assert len(seen) == 3


@pytest.mark.parametrize("content_type", ["application/x-javascript", "Text/JavaScript; charset=utf-8",
                                          "application/ecmascript", "text/plain"])
def test_script_types(web, monkeypatch, capsys, tmp_path, content_type):
    url = web({"/a.js?v=1": (content_type, SCRIPT)}) + "/a.js?v=1"
    assert 'var a = "FLAG-SCRIPT";' in run(monkeypatch, capsys, tmp_path, "FLAG", url)[1]


@pytest.mark.parametrize("content_type, content, is_image", [
    ("application/octet-stream", PNG, True),
    ("text/plain", b"\xff\xd8\xff\xe0...", True),
    ("", b"RIFF\x0a\x0d\x00\x00WEBPVP8 ", True),
    ("text/plain", b"BMW is a car, not a bitmap", False),
    ("application/pdf", PNG, False),
    ("text/html", PNG, False),
])
def test_image_recognition(web, monkeypatch, capsys, tmp_path, content_type, content, is_image):
    seen = []
    monkeypatch.setitem(IMAGE_TOOLS, "raw", ("function", lambda r: seen.append(open(r.abs_fn, "rb").read()), None))
    run(monkeypatch, capsys, tmp_path, "FLAG", web({"/a": (content_type, content)}) + "/a")
    assert seen == [content] * is_image


def test_handler_time(web, monkeypatch, capsys, tmp_path):
    pid = tmp_path / "pid"
    monkeypatch.setitem(IMAGE_TOOLS, "slow", ("function", lambda r: run_tool("sh", "-c", "echo $$ > '{}'; exec sleep 30"
                                                                             .format(pid)).stdout, None))
    url = web({"/": ("text/html", '<img src="a.png"><script src="last.js"></script>'), "/a.png": ("image/png", PNG),
               **LAST})
    start = time.monotonic()
    code, out = run(monkeypatch, capsys, tmp_path, "--handler-time", "1", "-r", "FLAG", url)
    assert time.monotonic() - start < 15
    assert code == 0
    assert "FLAG-LAST" in out
    with pytest.raises(ProcessLookupError):  # the tool is killed
        os.kill(int(pid.read_text()), 0)


def test_partial_ocr(monkeypatch):
    def fake_tool(*cmd):
        if cmd[-1] == "4":
            raise LimitExceeded("limit")
        return types.SimpleNamespace(stdout=b"FLAG\n")
    monkeypatch.setattr("webgrep.handlers.run_tool", fake_tool)
    assert tesseract(types.SimpleNamespace(type="image", rel_fn="a.png")) == b"FLAG"


@pytest.mark.parametrize("value, expected", [
    ("", []),
    ("a.png", ["a.png"]),
    ("a.png 1x, b.png 2x", ["a.png", "b.png"]),
    ("a.png, b.png 100w,c.png", ["a.png", "b.png", "c.png"]),
    (" ,\n a,b.png 2x ", ["a,b.png"]),
    ("data:image/png;base64,AAAA 1x, b.png 2x", ["data:image/png;base64,AAAA", "b.png"]),
])
def test_parse_srcset(value, expected):
    assert parse_srcset(value) == expected


@pytest.mark.parametrize("item, followed", [
    ('<img src="b.png" srcset="c.png 1x, a.png 2x">', True),
    ('<picture><source srcset="a.png"></picture>', True),
    ('<link rel="shortcut icon" href="a.png">', True),
    ('<link rel="Apple-Touch-Icon" href="a.png">', True),
    ('<link rel="preload" as="image" href="a.png">', True),
    ('<link rel="preload" as="font" href="a.png">', False),
    ('<link rel="next" href="a.png">', False),
    ('<input type="image" src="a.png">', True),
    ('<video poster="a.png"></video>', True),
    ('<video><source src="a.png"></video>', False),
    ('<p style="color: red; background: url(\'a.png\')">', True),
    ('<style>@import "a.png";</style>', True),
    ('<a href="a.png">', False),
])
def test_followed_links(web, monkeypatch, capsys, tmp_path, item, followed):
    seen = []
    url = web({"/": ("text/html", item), "/a.png": lambda: seen.append(1) or ("image/png", PNG)})
    run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url)
    assert seen == [1] * followed


def test_css_import(web, monkeypatch, capsys, tmp_path):
    url = web({"/": ("text/html", '<link rel="stylesheet" href="css/a.css">'),
               "/css/a.css": ("text/css", '@import "b.css";\n@import url("c.css");'),
               "/css/b.css": ("text/css", '@import \'a.css\'; .b{content:"FLAG-B"}'),  # loop
               "/css/c.css": ("text/css", '.c{content:"FLAG-C"}')})
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "-o", "FLAG-[A-Z]", url)
    assert (code, out) == (0, "FLAG-B\nFLAG-C\n")


@pytest.mark.parametrize("when, original, beautified", [("yes", 0, 1), ("no", 1, 0), ("both", 1, 1)])
def test_preprocess(web, monkeypatch, capsys, tmp_path, when, original, beautified):
    script = 'var k="FLAG"'
    data = base64.b64encode(script.encode()).decode()
    style = '.a{b:"FLAG"}' + ".c{d:e}" * 50
    url = web({"/": ("text/html", '<script>{}</script><style>{}</style><script src="a.js"></script><link href="a.css" '
                     'rel="stylesheet"><script src="data:text/javascript;base64,{}"></script>'
                     .format(script, style, data)),
               "/a.js": ("text/javascript", script), "/a.css": ("text/css", style)})
    for _ in range(2):  # the second run uses the cache
        out = run(monkeypatch, capsys, tmp_path, "--keep-files", "-r", "--preprocess", when, "FLAG", url)[1]
        assert out.count('var k="FLAG"') == 3 * original
        assert out.count('var k = "FLAG"') == 3 * beautified
        assert out.count('.a{b:"FLAG"}') == 2 * original
        assert len(re.findall(r'^  b:"FLAG"$', out, re.M)) == 2 * beautified


def test_include_errors(web, monkeypatch, capsys, tmp_path):
    url = web({"/": ("text/html", '<p>FLAG-404</p><script src="a.js"></script>', 404),
               "/a.js": ("text/javascript", 'var a="FLAG-500"', 500)})
    assert run(monkeypatch, capsys, tmp_path, "-r", "-o", "FLAG-[0-9]*", url) == (2, "")
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "--include-errors", "-o", "FLAG-[0-9]*", url)
    assert (code, out) == (0, "FLAG-404\nFLAG-500\n")


def make_pdf(text, title):
    """ Make a minimal PDF with a compressed page. """
    stream = zlib.compress("BT /F1 12 Tf 50 700 Td ({}) Tj ET".format(text).encode())
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               b"<</Length %d/Filter/FlateDecode>>stream\n%s\nendstream" % (len(stream), stream),
               b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>", b"<</Title(%s)>>" % title.encode()]
    pdf, offsets = b"%PDF-1.4\n", []
    for i, content in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (i, content)
    xref = len(pdf)
    pdf += b"xref\n0 7\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return pdf + b"trailer\n<</Size 7/Root 1 0 R/Info 6 0 R>>\nstartxref\n%d\n%%%%EOF\n" % xref


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext is required")
@pytest.mark.parametrize("content_type", ["application/pdf", "application/octet-stream"])
def test_pdf(web, monkeypatch, capsys, tmp_path, content_type):
    pdf = make_pdf("FLAG-TEXT", "FLAG-TITLE")
    url = web({"/": ("text/html", '<embed src="a.pdf">'), "/a.pdf": (content_type, pdf)})
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "-h", "-o", "FLAG-[A-Z]*", url)
    assert code == 0
    assert out.count("FLAG-TEXT") == 1
    assert "FLAG-TITLE" in out


def test_missing_tool_warning_once(site, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr("webgrep.__main__.shutil.which", lambda name: None)
    monkeypatch.setattr(sys, "argv", ["webgrep", "-d", "--temp-dir", str(tmp_path / "webgrep"), "FLAG", site])
    with pytest.raises(SystemExit):
        main()
    assert capsys.readouterr().err.count("libimage-exiftool-perl") == 1


@pytest.mark.parametrize("embedded", [False, True])
def test_source_maps(web, monkeypatch, capsys, tmp_path, embedded):
    smap = json.dumps({"version": 3, "sources": ["src/a.ts", "src/b.ts"], "mappings": "",
                       "sourcesContent": ["// FLAG-COMMENT\nlet a = 1;", None]})
    link = "data:application/json;base64," + base64.b64encode(smap.encode()).decode() if embedded else "a.js.map"
    seen = []
    url = web({"/": ("text/html", '<script src="js/a.js"></script>'),
               "/js/a.js": ("text/javascript", "var a=1;\n//# sourceMappingURL=" + link),
               "/js/a.js.map": lambda: seen.append(1) or ("application/octet-stream", ")]}'\n" + smap)})
    assert run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url) == (1, "")
    assert seen == []
    code, out = run(monkeypatch, capsys, tmp_path, "-r", "--source-maps", "-E", "FLAG|b\\.ts", url)
    assert (code, out) == (0, "// FLAG-COMMENT\n/* src/b.ts */\n")


def test_extract_sources_from_sections():
    smap = {"sections": [{"map": {"sources": ["a"], "sourcesContent": ["A"]}}, {"map": {"sources": ["b"]}}]}
    assert extract_sources(types.SimpleNamespace(content=json.dumps(smap).encode())) == "/* a */\nA\n/* b */\n"


def test_bad_source_map(web, monkeypatch, capsys, tmp_path):
    url = web({"/a.js": ("text/javascript", 'var a="FLAG";\n//# sourceMappingURL=a.map'), "/a.map": ("text/html", "x")})
    assert run(monkeypatch, capsys, tmp_path, "-r", "--source-maps", "-o", "FLAG", url + "/a.js") == (0, "FLAG\n")


@pytest.mark.parametrize("jobs", [1, 4])
def test_parallel_downloads(web, monkeypatch, capsys, tmp_path, jobs):
    lock, state = threading.Lock(), {"running": 0, "max": 0}

    def script(i):
        def _script():
            with lock:
                state["running"] += 1
                state["max"] = max(state["max"], state["running"])
            time.sleep(0.3 if i == 0 else 0.1)  # the first one completes last
            with lock:
                state["running"] -= 1
            return "text/javascript", 'var a="FLAG-{}";'.format(i)
        return _script
    url = web({"/": ("text/html", "".join('<script src="{}.js"></script>'.format(i) for i in range(8))),
               **{"/{}.js".format(i): script(i) for i in range(8)}})
    code, out = run(monkeypatch, capsys, tmp_path, "--jobs", str(jobs), "-r", "-o", "FLAG-[0-9]", url)
    assert code == 0
    assert out.split() == ["FLAG-{}".format(i) for i in range(8)]  # the order is kept
    assert state["max"] == 1 if jobs == 1 else 2 <= state["max"] <= jobs


def test_no_background_download_of_other_origin(web, monkeypatch, capsys, tmp_path):
    seen = []
    other = web({"/a.js": lambda: seen.append(1)})
    page = '<script src="{}/a.js"></script><script src="last.js"></script>'.format(other)
    url = web({"/": ("text/html", page), **LAST})
    assert run(monkeypatch, capsys, tmp_path, "-r", "FLAG", url)[0] == 0
    assert seen == []


def test_max_time_in_background(web, monkeypatch, capsys, tmp_path):
    release = threading.Event()
    url = web({"/": ("text/html", '<script src="slow.js"></script><script src="last.js"></script>'), **LAST,
               "/slow.js": lambda: release.wait(10) and None})
    start = time.monotonic()
    try:
        code, out = run(monkeypatch, capsys, tmp_path, "--max-time", "1", "-r", "FLAG", url)
    finally:
        release.set()
    assert time.monotonic() - start < 8
    assert (code, "FLAG-LAST" in out) == (0, True)


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "x"])
def test_bad_jobs(monkeypatch, capsys, tmp_path, value):
    assert run(monkeypatch, capsys, tmp_path, "--jobs=" + value, "FLAG", "http://127.0.0.1:1/")[0] == 2
