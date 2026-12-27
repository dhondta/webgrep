# -*- coding: UTF-8 -*-
import argparse
import base64
import bs4
import codecs
import coloredlogs
import gc
import hashlib
import jsbeautifier
import json
import logging
import mimetypes
import os
import re
import requests
import shutil
import signal
import sys
import tempfile
import threading
import time
import urllib3
from contextlib import contextmanager, nullcontext
from email.message import Message
from os.path import basename, commonpath, dirname, exists, isdir, isfile, join, lexists, realpath, splitext
from subprocess import run, DEVNULL, PIPE, Popen
from urllib.parse import unquote_to_bytes, urldefrag, urlparse, urljoin
from urllib.request import url2pathname

from .__info__ import __author__, __copyright__, __repository__, __version__

# disable annoying requests warnings
logging.getLogger("requests").setLevel(logging.CRITICAL)
logger = logging.getLogger()


__doc__ = """Search for PATTERN in each input URL and its related resources (images, scripts and style sheets).
By default,
 - resources are NOT downloaded
 - response HTTP headers are NOT included in grepping ; use '--include-headers'
 - PATTERN is a basic regular expression (BRE) ; use '-E' for extended (ERE)
Important note: webgrep does not handle recursion (in other words, it does not spider additional web pages).
Examples:
  webgrep example http://www.example.com     # will only grep on HTML code
  webgrep -r example http://www.example.com  # will only grep on LOCAL images, ...
  webgrep -R example http://www.example.com  # will only grep on ALL images, ...
"""


# -------------------- CONSTANTS SECTION --------------------
TIMEOUT = 30    # seconds without any data
MAX_TIME = 300  # seconds per download
JOBS = 4         # parallel downloads
HANDLER_TIME = 60  # seconds per handler and resource
MAX_SIZE = 100  # megabytes per download
# MIME types of the local files that are handled, in addition to images
LOCAL_TYPES = ["application/pdf", "text/html", "text/css", "text/javascript", "application/javascript"]
SCRIPT_TYPES = [t + "/" + s for t in ["application", "text"] for s in ["javascript", "x-javascript", "ecmascript"]]
# types that do not tell anything about the content, in which case images and PDF are recognized from their first bytes
GENERIC_TYPES = ["", "application/octet-stream", "binary/octet-stream", "text/plain"]
IMAGE_REGEX = re.compile(rb"\x89PNG\r\n\x1a\n|\xff\xd8\xff|GIF8[79]a|RIFF.{4}WEBP|II\*\0|MM\0\*|BM.{4}\0{4}", re.S)
# same exit codes as grep
EXIT_MATCH, EXIT_NO_MATCH, EXIT_ERROR = 0, 1, 2
BOMS = [(codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")]
CSS_CHARSET_REGEX = re.compile(rb'^@charset "([^"]+)";')
CSS_IMPORT_REGEX = re.compile(rb"""@import\s+(?:"([^"]+)"|'([^']+)')""", re.I)
CSS_URL_REGEX = re.compile(rb'url\(([^)]+)\)')
# comments, strings and URLs come first, so that their braces and semicolons are not considered as separators ; when
#  unterminated, they extend to the end (of the line for strings), which also keeps the matching time linear
CSS_TOKEN_REGEX = re.compile(rb"""/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|"""
                             rb"""url\((?!\s*["'])[^)]*(?:\)|\Z)|\{\s*|;[\s}]*|\}[\s}]*""", re.S | re.I)
SOURCEMAP_REGEX = re.compile(rb"[#@]\s?sourceMappingURL=([^\s*\"']+)")
DATE_FORMAT = '%H:%M:%S'
DATA_NAME = '{}-{:>03}.{}'
LOG_FORMAT = '%(asctime)s [%(levelname)s] %(message)s'
CACHE_FILE = "cache.json"
PATTERN_FILE = ".patterns"


# -------------------- HANDLERS SECTION ---------------------
# Categories:
# - preprocessors: applied on downloaded resources ; these REPLACE the resource
# - tools: applied after resource download and processing ; these DERIVE new resources
# Naming convention:
#   [resource type]_[preprocessors|tools]
#   e.g. STYLE_TOOLS, IMAGE_PREPROCESSORS
# Structure: dictionary with
# - key: the name of the binary or module
# - value: tuple of the form (type, handler, message if not exists)
#    NB: the handler always takes a Resource object in argument
# Handlers are automatically set as attributes in 'args'
b = lambda c: c if isinstance(c, bytes) else bytes(c, 'utf-8')
s = lambda c: c.decode("utf-8") if isinstance(c, bytes) else c
get_cmd = lambda t: lambda r: run_tool(t, r.rel_fn).stdout

def run_tool(*cmd):
    """ Run a tool in the temporary folder. Unlike with Popen, it is killed if the handler reaches its time limit. """
    return run(cmd, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, cwd=args.tmp)


def css_unminifier(res, indent=2, maxlen=256):
    """ Minimalistic CSS unminifying function. """
    if res.type != "style":
        return
    # CSS is considered minified if any line is longer than a given length
    content, i = b(res.content), b"\n" + b" " * indent
    if all(len(l) <= maxlen for l in content.split(b"\n")):
        return content
    def _format(match):
        token = match.group()
        if token.startswith(b"/*"):
            return token + b"\n"
        elif token.startswith(b"{"):
            return (b"{" if content[match.start()-1:match.start()].isspace() else b" {") + i
        elif token.startswith(b"}"):
            return b"\n}" * token.count(b"}") + b"\n"
        elif token.startswith(b";"):
            return b";" + (b"\n}" * token.count(b"}") + b"\n" if b"}" in token else i)
        return token  # string or URL, kept as is
    return CSS_TOKEN_REGEX.sub(_format, content)


def inline_items(tag, rtype=None, attrs=None):
    """ Decorator for extracting inline items from a Web page. """
    if not rtype:
        rtype = tag
    if not attrs:
        attrs = {}
    def _inline_items(page):
        """ Inline item extraction function. """
        for item in page.soup.find_all(tag, **attrs):
            inline = "data:inline/{};none,...".format(rtype)
            with Resource(inline, page) as res:
                res.type = rtype
                if not hasattr(res, "content"):  # not in cache
                    logger.debug("> Extracting {}".format(res.abs_fn))
                    res.content = item.text or ""
                    res.preprocess()
                    with open(res.abs_fn, 'wb') as f:
                        f.write(b(res.content))
                item.decompose()
                res.grep().handle()
        return b(str(page.soup))
    _inline_items.time_limited = False  # it also processes other resources, which have their own limits
    return _inline_items


def extract_sources(res):
    """ Get the original source files from a source map. """
    text, output = s(res.content), []
    if text.startswith(")]}"):  # protection against cross-site script inclusion
        text = text.partition("\n")[2]
    data = json.loads(text)
    # a map is either made of sources or of sections, each with its own map
    for smap in [data] + [section.get('map', {}) for section in data.get('sections', [])]:
        contents = smap.get('sourcesContent') or []
        for i, name in enumerate(smap.get('sources', [])):
            output.append("/* {} */".format(name))
            if i < len(contents) and contents[i]:
                output.append(contents[i])
    return "\n".join(output) + "\n"


def steghide(res):
    """ Steghide handler for applying steganography on images (only trying an empty passphrase). """
    if res.type != "image":
        return
    tmp_file = join(realpath(args.tmp), "steghide-extracted-text")
    cmd = ['steghide', 'extract', '-sf', res.rel_fn, '-p', "", '-f', '-xf', tmp_file]
    if b(tmp_file) in run_tool(*cmd).stderr:
        with open(tmp_file, 'rb') as f:
            content = f.read()
        os.remove(tmp_file)
        return content
    else:
        return b("")


def tesseract(res):
    """ Tesseract handler for applying OCR on images. """
    if res.type != "image":
        return
    output = []
    for i in range(3,11):
        try:
            result = run_tool('tesseract', res.rel_fn, 'stdout', '--psm', str(i)).stdout.strip()
        except LimitExceeded as e:
            if not output:
                raise
            logger.warning("Partial OCR on {} ({})".format(res.rel_fn, e))
            break
        if len(result) > 0:
            for line in result.split(b('\n')):
                if line not in output:
                    output.append(line)
    return b('\n').join(output)


RESOURCE_TYPES = ['page', 'image', 'script', 'style', 'pdf', 'sourcemap']
IMAGE_TOOLS = {
    "exiftool": ('binary', get_cmd("exiftool"), "Binary required for getting metadata from images and PDF ;\n consider "
                 "running 'sudo apt-get install libimage-exiftool-perl'"),
    "strings": ('binary', get_cmd("strings"), "Binary required for getting strings from downloaded files ;\n consider "
                "running 'sudo apt-get install binutils'"),
    "steghide": ('binary', steghide, "Binary required for applying steganography on images ;\n consider running "
                 "'sudo apt-get install steghide'"),
    "tesseract": ('binary', tesseract, "Binary required for trying OCR on images ;\n consider running "
                  "'sudo apt-get install tesseract-ocr'"),
}
PDF_TOOLS = {
    "exiftool": IMAGE_TOOLS["exiftool"],
    "strings": IMAGE_TOOLS["strings"],
    "pdftotext": ('binary', lambda r: run_tool("pdftotext", "-enc", "UTF-8", r.rel_fn, "-").stdout, "Binary "
                  "required for getting text from PDF documents ;\n consider running "
                  "'sudo apt-get install poppler-utils'"),
}
PAGE_PREPROCESSORS = {
    "inline-script": ('function', inline_items("script", attrs={'src': False}), None),
    "inline-style":  ('function', inline_items("style"), None),
}
SOURCEMAP_PREPROCESSORS = {
    "sources": ('function', extract_sources, None),
}
SCRIPT_PREPROCESSORS = {
    "jsbeautifier": ('module', lambda r: b(jsbeautifier.beautify(s(r.content))), "Python library required for "
                     "deobfuscating Javascript ;\n consider running 'pip install jsbeautifier'"),
}
STYLE_PREPROCESSORS = {
    "unminifier": ('function', css_unminifier, None),
}


# -------------------- FUNCTIONS SECTION --------------------
class LimitExceeded(Exception):
    """ Raised when an operation takes too long or gives too much data. """


@contextmanager
def time_limit(seconds):
    """ Limit the time spent in a block of code, wherever it is blocked. As it relies on SIGALRM, it cannot be nested.

    :param seconds: maximum duration
    """
    def _raise(*_):
        raise LimitExceeded("not completed after {:g} seconds".format(seconds))
    previous = signal.signal(signal.SIGALRM, _raise)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def read_body(resp, deadline):
    """ Read the body of a response, up to the maximum size (once decompressed).

    :param resp: response
    :param deadline: time after which to give up ; this only matters in a thread, where 'time_limit' does not apply
    """
    chunks, size = [], 0
    for chunk in resp.iter_content(65536):
        if time.monotonic() > deadline:
            raise LimitExceeded("too long")
        size += len(chunk)
        if size > args.max_size * 1000000:
            raise LimitExceeded("larger than {:g} MB".format(args.max_size))
        chunks.append(chunk)
    return b"".join(chunks)


def run_handler(name, handler, res, default):
    """ Run a preprocessor or tool on a resource.

    :param name: name of the handler
    :param handler: function taking the resource and returning a content
    :param res: resource to be handled
    :param default: content to be used if the handler fails or does not apply
    :return: resulting content
    """
    try:
        with time_limit(args.handler_time) if getattr(handler, "time_limited", True) else nullcontext():
            content = handler(res)
        return default if content is None else content
    except Exception as e:
        logger.error("{} failed on {} ({})".format(name, res.rel_fn, e))
        logger.debug("Traceback:", exc_info=True)
        return default


def __exit_handler(signal=None, frame=None, code=0):
    """ Exit handler.

    :param signal: signal number
    :param stack: stack frame
    :param code: exit code
    """
    if 'args' in globals():
        if args.keep:
            if args.cache:
                logger.debug("Saving cache at {}".format(args.cache_file))
                with open(args.cache_file, 'w') as f:
                    json.dump(args.cache, f, indent=2)
            logger.info("Temporary files are available at {}".format(args.tmp))
        else:
            logger.debug("Removing temporary folder {}".format(args.tmp))
            shutil.rmtree(args.tmp, ignore_errors=True)
    logging.shutdown()
    sys.exit(code)


def __installed(item, itype, message=None):
    """ Item existence check ; display message if the item is not installed and return boolean so that it can be
         determined if the item can be used.

    :param item: item to be checked
    :param itype: item type (binary | module | function)
    :param message: message to be displayed if the item is not installed
    :return: True if the item is installed, False otherwise.
    """
    if itype == 'binary':
        if shutil.which(item):
            return True
        if message is not None:
            logger.warning(message)
        return False
    elif itype == 'module':
        try:
            globals()[item] = __import__(item)
            return True
        except ImportError:
            if message is not None:
                logger.warning(message)
            return False
    elif itype == 'function':
        # no check required ; this relates to a locally declared function
        return True
    else:
        logger.warning("Unknown item type ({})".format(itype))


def check_temp_dir(path):
    """ Refuse a temporary folder that another user controls, as they could plant files, links or a cache in it.

    :param path: path to the temporary folder
    """
    # check the path itself then, if this is a symbolic link, its target
    for st in [os.lstat(path), os.stat(path)]:
        if st.st_uid != os.geteuid():
            raise PermissionError("temporary folder {} is owned by another user".format(path))
    if st.st_mode & 0o002:
        raise PermissionError("temporary folder {} is writable by any user".format(path))


def decode_text(data, rtype=None, charset=None):
    """ Decode the content of a text resource.

    :param data: raw content
    :param rtype: resource type
    :param charset: charset declared in the HTTP headers, if any
    :return: decoded content
    """
    def _decode(encoding, errors="strict"):
        try:
            return data.decode(encoding, errors)
        except (LookupError, ValueError):  # unknown charset or invalid content
            return
    # a byte order mark takes precedence over any declared charset
    for bom, encoding in BOMS:
        if data.startswith(bom):
            return data.decode(encoding, "replace")
    # then come the HTTP headers and the charset declared in the resource itself
    declared = [charset]
    if rtype == "page":
        declared.append(bs4.dammit.EncodingDetector.find_declared_encoding(data, is_html=True))
    elif rtype == "style":
        m = CSS_CHARSET_REGEX.search(data)
        declared.append(m and m.group(1).decode("latin-1"))
    # a declaration readable as ASCII cannot be in UTF-16 or UTF-32
    if (declared[-1] or "").lower().startswith(("utf-16", "utf-32")) and len(declared) > 1:
        declared.pop()
    declared = [c for c in declared if c and _decode(c, "replace") is not None]
    # a wrong charset may be declared, hence UTF-8 is tried before replacing invalid bytes
    for encoding in declared[:1] + ["utf-8"]:
        text = _decode(encoding)
        if text is not None:
            return text
    if declared:
        return _decode(declared[0], "replace")
    if rtype == "page":
        text = bs4.dammit.UnicodeDammit(data, is_html=True).unicode_markup
        if text is not None:
            return text
    return data.decode("latin-1")


def get_proxies(url):
    """ Get the proxies to be used for a URL.

    :param url: URL to be requested
    :return: dictionary of proxies per scheme ; the system proxies honor NO_PROXY, not the ones set manually
    """
    if not args.proxy:
        return {}
    return {**requests.utils.get_environ_proxies(url), **args.proxies}


def fetch(link, page):
    """ Download a resource. This does not change any state, as it can run in a thread.

    :param link: URL of the resource
    :param page: URL requested by the user, which the resource is needed for
    :return: request, response and content of the response
    """
    deadline = time.monotonic() + args.max_time
    req = requests.Request('GET', link, headers={**Resource.headers, **args.headers}).prepare()
    # the cookie is meant for the requested URL ; do not leak it to the other sites that the page refers to
    if get_origin(req.url) != get_origin(page):
        req.headers.pop('Cookie', None)
    with session.send(req, proxies=get_proxies(req.url), verify=args.verify, timeout=args.timeout, stream=True) as resp:
        return req, resp, read_body(resp, deadline) if accept_response(resp) else b""


def accept_response(resp):
    """ Whether the body of a response is to be grepped. """
    return resp.status_code == 200 or args.inc_errors and resp.status_code >= 400


class Download(threading.Thread):
    """ Download in the background. As a daemon, it does not prevent from exiting if the server is stuck. """
    def __init__(self, link, page):
        super().__init__(daemon=True)
        self._params, self._result, self._error = (link, page), None, None
        self.start()

    def run(self):
        try:
            self._result = fetch(*self._params)
        except Exception as e:
            self._error = e

    def result(self):
        """ Wait for the download to complete. """
        self.join()
        if self._error is not None:
            raise self._error
        return self._result


def get_type(mime, ext=""):
    """ Get the resource type corresponding to a MIME type.

    :param mime: value of the Content-Type header
    :param ext: extension, for recognizing the scripts served with a wrong type
    :return: page | image | script | style | pdf | other
    """
    # some servers give several types
    mimes = [m.strip().lower() for m in mime.split(";")[0].split(",")]
    if any(m.startswith("image") for m in mimes):
        return "image"
    if "application/pdf" in mimes or "application/x-pdf" in mimes:
        return "pdf"
    if "text/css" in mimes:
        return "style"
    if any(m in SCRIPT_TYPES for m in mimes) or \
       any(m in ["application/octet-stream", "text/plain", "text/html"] for m in mimes) and ext in [".js", ".mjs"]:
        return "script"
    if any(m in ["text/html", "application/xhtml+xml"] for m in mimes):
        return "page"
    return "other"


def get_charset(mime):
    """ Get the charset from the value of a Content-Type header, if any. """
    msg = Message()
    msg['Content-Type'] = mime
    return msg.get_content_charset()


def get_origin(url):
    """ Get the origin of a URL, parsed the same way as when the request is sent (urllib.parse may find another host).

    :param url: URL to be parsed
    :return: tuple with the scheme, host and port
    """
    parsed = urllib3.util.parse_url(url)
    return parsed.scheme, parsed.host, parsed.port or {'http': 80, 'https': 443}.get(parsed.scheme)


def color_enabled(when):
    """ Determine whether grep has to color its output, as it cannot check by itself: its output is captured.

    :param when: always | never | auto (only when writing to a terminal)
    """
    return when == "always" or when == "auto" and sys.stdout.isatty() and os.environ.get("TERM") != "dumb"


def neutralize(text, colors=False):
    """ Make the control characters visible, as a Web page could otherwise use them to alter the terminal.

    :param text: text to be displayed
    :param colors: whether the color sequences, as output by grep, are to be kept
    :return: text with only newlines and tabs as control characters
    """
    def _escape(match):
        char = match.group()
        if len(char) > 1:  # end of line or color sequence
            return "\n" if char == "\r\n" else char
        return "^" + chr(ord(char) ^ 64) if ord(char) < 128 else "\\x{:02x}".format(ord(char))
    return re.sub(("\x1b\\[[0-9;]*m\x1b\\[K|" if colors else "") + "\r\n|[\x00-\x08\x0b-\x1f\x7f-\x9f]", _escape, text)


def neutralize_record(record):
    """ Logging filter ; the messages can hold links or headers from a Web page. """
    record.msg, record.args = neutralize(record.getMessage()), ()
    return True


def output(text):
    """ Write the output of grep, as is unless this is to a terminal. """
    if sys.stdout.isatty():
        text = neutralize(text, color_enabled(args.color))
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:  # e.g. with '| head'
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        globals()['__exit_handler'](code=EXIT_ERROR)


def parse_srcset(value):
    """ Get the URLs of a 'srcset' attribute, e.g. "small.png 480w, large.png 2x". A URL can include commas. """
    urls, value = [], value.lstrip(" \t\r\n\f,")
    while value:
        link, *rest = value.split(None, 1)
        rest = rest[0] if rest else ""
        if link.endswith(","):  # no descriptor
            link = link.rstrip(",")
        else:
            rest = rest.partition(",")[2]
        urls.append(link)
        value = rest.lstrip(" \t\r\n\f,")
    return urls


def page_links(soup):
    """ Get the links to the resources of a Web page: images, scripts, style sheets, then the other ones.

    :param soup: parsed Web page
    """
    def _rel(link):
        return {r.lower() for r in link.get_attribute_list("rel") if r}
    for item in soup.find_all(["img", "source"]):
        # the source of a <source> tag is a video or audio file
        if item.name == "img" and item.get("src"):
            yield item['src']
        yield from parse_srcset(item.get("srcset", ""))
    for item in soup.find_all("script", src=True):
        yield item['src']
    links = soup.find_all("link", href=True)
    for link in links:
        if "stylesheet" in _rel(link):
            yield link['href']
    for link in links:
        if _rel(link) & {"icon", "apple-touch-icon", "apple-touch-icon-precomposed", "mask-icon", "modulepreload"} or \
           "preload" in _rel(link) and link.get("as", "").lower() in ["image", "script", "style"]:
            yield link['href']
    for item in soup.find_all("input", type=re.compile("^image$", re.I), src=True):
        yield item['src']
    for item in soup.find_all("embed", src=True):
        yield item['src']
    for item in soup.find_all("object", data=True):
        yield item['data']
    for item in soup.find_all("video", poster=True):
        yield item['poster']
    for item in soup.find_all(style=True):
        yield from style_links(b(item['style']))


def style_links(content):
    """ Get the links to the style sheets and images of a style sheet.

    :param content: content of the style sheet, as bytes
    """
    for groups in CSS_IMPORT_REGEX.findall(content):
        yield (groups[0] or groups[1]).decode("utf-8", "replace")
    for link in CSS_URL_REGEX.findall(content):
        link = link.strip().strip(b"\'\"").decode("utf-8", "replace")
        if not link.startswith("#"):  # exclude anchor tags
            yield link


def positive_int(value):
    """ Argparse type for a strictly positive integer. """
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive number: {}".format(value))
    return number


def positive_float(value):
    """ Argparse type for a strictly positive number. """
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("must be a positive number: {}".format(value))
    return number


def prepare_temp_dir(path=None, keep=False):
    """ Create the temporary folder, only accessible to the current user.

    :param path: path to the temporary folder ; if None, a new folder with an unpredictable name is created or, when
                  keeping files, a folder specific to the user, so that a next run can find the cache
    :param keep: whether the content of an existing folder is to be kept
    :return: path to the temporary folder
    """
    if path is None:
        if not keep:
            return tempfile.mkdtemp(prefix="webgrep-")
        path = join(tempfile.gettempdir(), "webgrep-{}".format(os.geteuid()))
    if lexists(path):
        check_temp_dir(path)
        if not keep:
            shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, mode=0o700, exist_ok=True)
    # check again, in case another user created it in the meantime
    check_temp_dir(path)
    return path


def free_path(folder, path):
    """ Adapt a relative path so that it does not use a file as a folder, or conversely, as a Web site can have both 'a'
         and 'a/b'.

    :param folder: folder that the path is relative to
    :param path: relative path
    :return: relative path, with '_' appended to the conflicting components
    """
    result, names = "", path.split("/")
    for i, name in enumerate(names):
        conflicts = isdir if i == len(names) - 1 else isfile
        while conflicts(join(folder, result, name)):
            name += "_"
        result = join(result, name)
    return result


def safe_path(*parts):
    """ Build a relative path from untrusted (URL-derived) parts, so that it always stays inside the folder it is joined
         to and cannot be mistaken for an option (-...) or a response file (@...) by the tools it is passed to.

    :param parts: path parts, possibly including slashes
    :return: relative path without any empty, '.' or '..' component
    """
    names = [n for n in "/".join(parts).replace("\0", "_").split("/") if n not in ["", "."]]
    path = "/".join("_" if n == ".." else n for n in names)
    return re.sub(r"^[-@]", "_", path)


# --------------------- CLASSES SECTION ---------------------
class ArgCollectOption(argparse.Action):
    """ Argparse action for handling keyword arguments collection in grep_opts so that these can be passed to grep. """
    def __call__(self, parser, args, values, option_string=None):
        if not hasattr(args, "grep_opts") or args.grep_opts is None:
            args.grep_opts = []
        if values is not None:
            if len(self.dest) == 1:
                args.grep_opts.append("-" + self.dest)
                args.grep_opts.append("{}".format(values))
            elif len(self.dest) > 1:
                dest = self.dest.replace('_', '-')
                args.grep_opts.extend(["--" + dest, values])
        delattr(args, self.dest)


class ArgVersion(argparse.Action):
    """ Display version by calling -V/--version. """
    def __call__(self, parser, args, values, option_string=None):
        print("webgrep {}".format(__version__))
        print(__copyright__)
        print("\nWritten by {}, see <{}>.".format(__author__, __repository__))
        globals()['__exit_handler']()


class GetHeader(argparse.Action):
    """ Collect HTTP headers. """
    def __call__(self, parser, args, values, option_string=None):
        if not hasattr(args, "headers") or args.headers is None:
            args.headers = {}
        if values is not None:
            args.headers[self.dest.capitalize()] = values
        delattr(args, self.dest)


#based on: https://stackoverflow.com/questions/10123929/fetch-a-file-from-a-local-url-with-python-requests
class LocalFileAdapter(requests.adapters.BaseAdapter):
    """ Protocol Adapter to allow Requests to GET file:// URL's. """
    @staticmethod
    def _check_path(method, path):
        """Return an HTTP status for the given filesystem path."""
        if method.lower() in ["delete", "option", "put", "trace"]:
            return 501, "Not Implemented"
        elif method.lower() not in ["get", "head"]:
            return 405, "Method Not Allowed"
        elif os.path.isdir(path):
            return 400, "Path Not A File"
        elif not os.path.isfile(path):
            return 404, "File Not Found"
        elif not os.access(path, os.R_OK):
            return 403, "Access Denied"
        return 200, "OK"

    def send(self, request, **kwargs):
        """ Return the file specified by the given request. """
        # the query is ignored, as saved pages can still refer to e.g. "style.css?v=1"
        path = os.path.normcase(os.path.normpath(url2pathname(urlparse(request.url).path)))
        resp = requests.Response()
        resp.status_code, resp.reason = self._check_path(request.method, path)
        if resp.status_code == 200 and request.method.lower() != "head":
            try:
                resp.raw = open(path, 'rb')
                # set the type from the extension, for the resources that have handlers ; others are grepped as is
                mime, encoding = mimetypes.guess_type(path)
                if encoding is None and mime and (mime.startswith("image/") or mime in LOCAL_TYPES):
                    resp.headers['Content-Type'] = mime
            except (OSError, IOError) as err:
                resp.status_code = 500
                resp.reason = str(err)
        resp.url = request.url.decode('utf-8') if isinstance(request.url, bytes) else request.url
        resp.request = request
        resp.connection = self
        return resp

    def close(self):
        pass


class ProxySetting(argparse.Action):
    """ Manually set proxy setting. """
    def __call__(self, parser, args, values, option_string=None):
        if not hasattr(args, "proxies"):
            args.proxies = {}
        if values is not None:
            args.proxies[self.dest] = values
        delattr(args, self.dest)


class Session(requests.Session):
    """ Session applying the proxy settings to every request, including the redirected ones. """
    def __init__(self):
        super().__init__()
        # otherwise, requests uses the system proxy for a redirected request, even with --disable-proxy
        self.trust_env = False

    def get_redirect_target(self, resp):
        """ Called for each response. """
        target = super().get_redirect_target(resp)
        # like browsers, do not let a Web site redirect to a local file
        if target and urlparse(urljoin(resp.url, target)).scheme.lower() not in ["http", "https"]:
            raise requests.exceptions.InvalidSchema("redirection to {}".format(target))
        return target

    def rebuild_proxies(self, prepared_request, proxies):
        """ Called for each redirection. """
        return super().rebuild_proxies(prepared_request, get_proxies(prepared_request.url))


class Resource(object):
    """ Class for downloading web page and its related resources and for grepping each downloaded data. """
    grep_exclude = ["image", "pdf"]  # binary, only the output of their tools is grepped
    headers = {'User-Agent': "Mozilla/5.0 (X11; Ubuntu; Linux x86_64;"
                             " rv:50.0) Gecko/20100101 Firefox/50.0",
               'Accept': "text/html,application/xhtml+xml,application/"
                         "xml;q=0.9,*/*;q=0.8",
               'Accept-Language': "en-US,en;q=0.5",
               'Accept-Encoding': "gzip, deflate",
               'Connection': "keep-alive",
               'DNT': "1",
               'Upgrade-Insecure-Requests': "1"}

    def __init__(self, rurl, parent=None, rtype=None, background=None):
        self.url = rurl
        self._background = background  # download already started
        self._rtype = rtype  # known from the parent, whatever the Content-Type
        self.parent = parent
        self.path = rurl  # URL from which the relative links are resolved
        parsed = urlparse(rurl)
        self.base = "{}://{}".format(parsed.scheme, parsed.netloc)
        self.netloc = parsed.netloc
        self._download = True
        self._error = False
        self._raw_data = 0
        self._main = parent is None or parsed.scheme == "data"
        self._same_origin = parent is None or self.base == parent.base or parsed.scheme == 'data'  # i.e. embedded image
        # check if the resource is an embedded data
        if parsed.scheme == "data":
            self._download = False
            self.path, self.base = parent.path, parent.base  # relative links are resolved from the parent
            # first, decompose the URL ; form: data:[type]/[subtype][;parameters][;base64],[data]
            header, sep, data = rurl.split(":", 1)[1].partition(",")
            mime, *params = [p.strip() for p in header.split(";")]
            self.type, _, ext = (mime or "text/plain").partition("/")
            ext = ext.split("+", 1)[0]
            # the type and extension come from the Web page ; do not let them add path components
            fn = DATA_NAME.format(*(re.sub(r"[^\w.+-]", "_", str(x)) for x in [self.type, parent._raw_data, ext]))
            parent._raw_data += 1
            self.rel_fn = "{}_{}".format(parent.rel_fn, fn)
            self.abs_fn = "{}_{}".format(parent.abs_fn, fn)
            self._check_path()
            try:
                if not sep:
                    raise ValueError("no data")
                content = unquote_to_bytes(data)
                if params and params[-1].lower() == "base64":
                    # the padding is optional
                    content = base64.b64decode(content + b"=" * (-len(content) % 4))
            except ValueError as e:
                logger.warning("Bad embedded data ({}) in {}".format(e, parent.rel_fn))
                self._error, self.type = True, "failure"
                return
            if len(data.strip('.')) > 0:
                self._embedded = (header, content)
                with open(self.abs_fn, 'wb') as f:
                    f.write(content)
        # otherwise, compute resource paths
        else:
            url_path = parsed.path
            fn = basename(url_path) or "index.html"
            fp = dirname(url_path).strip('/')
            # the same path with another query is another resource
            query = "{0.params}?{0.query}".format(parsed)
            if query != "?":
                fn += "_" + hashlib.sha256(query.encode("utf-8", "replace")).hexdigest()[:8]
            self.rel_fn = free_path(args.tmp, safe_path(self.netloc, fp, fn))
            self.abs_fn = join(args.tmp, self.rel_fn)
            self._check_path()
        abs_fp = dirname(self.abs_fn)
        if not exists(abs_fp):
            os.makedirs(abs_fp)

    def __enter__(self):
        return self._load()

    def __exit__(self, *unused):
        self._cache()
        del self
        gc.collect()

    @property
    def failed(self):
        """ Whether the resource could not be retrieved. """
        return self._error

    def _allowed(self):
        """ Handle only same-origin or also external resources. """
        return self._main or args.inc_all or (args.inc_local and self._same_origin)

    def _cache(self):
        """ Resource caching for use with '--keep-files'. """
        if args.cache is not None and self.rel_fn not in args.cache.get(url, {}):
            logger.debug("> Registering '{}' to cache".format(self.rel_fn))
            if not hasattr(self, "type"):
                self._update_type()
            if self.type not in ["undefined", "failure"]:
                args.cache.setdefault(url, {})
                args.cache[url][self.rel_fn] = self.type

    def _charset(self):
        """ Get the charset from the Content-Type header, if any. """
        return get_charset(self.response.headers.get('Content-Type', ""))

    def _check_path(self):
        """ Ensure that the resource is saved inside the temporary folder, also when following symbolic links. """
        tmp = realpath(args.tmp)
        if commonpath([tmp, realpath(self.abs_fn)]) != tmp:
            raise ValueError("{} is outside of the temporary folder".format(self.abs_fn))

    def _resolve(self, link):
        """ Get the URL of a resource that this one refers to, or None if it is not to be processed. """
        target = urljoin(self.path, link.strip())
        # skip e.g. blob:... or about:blank and, like browsers, local files unless the page is local too
        if urlparse(target).scheme not in ["http", "https", "data"] + ["file"] * self.base.startswith("file:"):
            logger.debug("> Skipping {}".format(target))
            return
        # process each resource once per page, even if it is used several times
        if not target.startswith("data:"):
            target = urldefrag(target).url
        if target in args.seen:
            logger.debug("> Already processed {}".format(target))
            return
        args.seen.add(target)
        return target

    def _follow(self, links, rtype=None):
        """ Grep and handle the resources that this one refers to, in the order of the links. Meanwhile, the next ones
         are downloaded in the background. A failure is reported, but does not prevent the others from being processed.

        :param links: links as found in the resource
        :param rtype: type of the resources, if known
        """
        targets, downloads = [], {}
        for link in links:
            try:
                target = self._resolve(link)
            except ValueError as e:
                logger.error("Bad link {} ({})".format(link[:200], e))
                continue
            if target is not None:
                targets.append(target)
        for i, target in enumerate(targets):
            # only start a few downloads in advance, as their content is kept in memory
            for j in range(i, min(i + args.jobs, len(targets))) if args.jobs > 1 else []:
                if j not in downloads:
                    parsed = urlparse(targets[j])
                    allowed = args.inc_all or args.inc_local and "{0.scheme}://{0.netloc}".format(parsed) == self.base
                    downloads[j] = Download(targets[j], url) if parsed.scheme in ["http", "https"] and allowed else None
            try:
                with Resource(target, self, rtype, downloads.pop(i, None)) as res:
                    res.grep().handle()
            except Exception as e:
                logger.error("Failed to process {} ({})".format(target[:200], e))
                logger.debug("Traceback:", exc_info=True)

    def _is_text(self):
        """ Check whether the downloaded content is text, as binary content must be kept as is. """
        if self.type in ["page", "script", "style", "sourcemap"] or self._charset():
            return True
        if self.type == "undefined":  # no Content-Type, e.g. with a local file
            return self.content.startswith(tuple(bom for bom, _ in BOMS)) or b"\0" not in self.content
        mime = self.response.headers['Content-Type'].split(';')[0].strip().lower()
        return mime.startswith("text/") or mime.endswith(("json", "xml", "javascript"))

    def _load(self):
        """ Resource loading for use with '--keep-files', allowing to re-grep on different keywords without
         re-downloading everything. """
        if exists(self.abs_fn) and args.cache is not None and self.rel_fn in args.cache.get(url, {}):
            with open(self.abs_fn, 'rb') as f:
                self.content = f.read()
            self.type = args.cache[url][self.rel_fn]
            logger.debug("> Loading '{}' from cache".format(self.rel_fn))
            return self
        else:
            return self.download()

    def _parse(self):
        """ Parse the Web page, taking its base URL into account. """
        self.soup = bs4.BeautifulSoup(self.content, 'html.parser', from_encoding="utf-8")
        base = self.soup.find("base", href=True)
        if base is not None:
            try:
                self.path = urljoin(self.path, base['href'].strip())
            except ValueError:
                logger.warning("Bad base URL in {}".format(self.rel_fn))

    def _load_embedded(self):
        """ Handle the scripts and style sheets of data URLs like the other ones. """
        header, content = getattr(self, "_embedded", ("", b""))
        rtype = self._rtype or get_type(header)
        if self._error or rtype not in ["script", "style", "pdf", "sourcemap"]:
            return
        self.type = rtype
        if rtype == "pdf":
            return
        self.content = decode_text(content, rtype, get_charset(header)).encode("utf-8", "replace")
        self.preprocess()
        with open(self.abs_fn, 'wb') as f:
            f.write(self.content)

    def _update_type(self):
        """ Update resource type based on HTTP response content type. """
        if self._error:
            self.type = "failure"
            return
        # NB: a response with an error status is considered as false
        mime = self.response.headers.get('Content-Type') if hasattr(self, "response") else None
        if not mime:
            self.type = self._rtype or "undefined"
            return
        self.type = self._rtype or get_type(mime, splitext(urlparse(self.url).path)[1].lower())
        logger.debug("> Resource type set to '{}'".format(self.type))

    def download(self):
        """ Download the resource then save it to a temporary folder. Afterwards, trigger grep and particular handling.
        """
        if not self._download:
            self._load_embedded()
            return self
        if not self._allowed():
            return self
        logger.debug("> Downloading {}".format(self.url))
        try:
            with time_limit(args.max_time):
                req, resp, self.content = self._background.result() if self._background else fetch(self.url, url)
        except (requests.exceptions.ProxyError, requests.exceptions.SSLError) as e:
            # only skip this resource, so that the others are still grepped ; when a proxy fails, never send the request
            #  directly, as this could reveal the IP address of the user
            error, hint = ("Proxy", "'-d' to disable the proxy") if isinstance(e, requests.exceptions.ProxyError) else \
                          ("TLS", "'-k' to skip certificate verification")
            logger.error("Failed to get {} ({} error: {}) ; use {}".format(self.url, error, e, hint))
            self._error = True
            self._update_type()
            return self
        # attach HTTP headers if they are to be grepped
        if args.inc_headers and not resp.url.startswith("file:"):
            self.resp_headers = resp.headers
        # print debug information if necessary
        Resource.pprint_req(req)
        Resource.pprint_resp(resp)
        # adjust resource type if necessary
        self.response = resp
        # relative links are resolved from the final URL ; if the requested page redirects to another site, then
        #  same-origin means this other site
        self.path = resp.url
        if self.parent is None:
            self.base = "{0.scheme}://{0.netloc}".format(urlparse(resp.url))
        self._error = not accept_response(resp)
        self._update_type()
        if not self._error:
            mime = resp.headers.get('Content-Type', "").split(";")[0].strip().lower()
            if self.type in ["other", "undefined"] and mime in GENERIC_TYPES:
                if IMAGE_REGEX.match(self.content):
                    self.type = "image"
                elif self.content.startswith(b"%PDF-"):
                    self.type = "pdf"
            # binary resources handled separately, no preprocessor applied
            if self.type in self.grep_exclude:
                with open(self.abs_fn, 'wb') as f:
                    f.write(self.content)
                self.content = b""
            # other types of resources are handled with preprocessors
            else:
                # preprocessors, tools and grep all expect UTF-8
                if self._is_text():
                    self.content = decode_text(self.content, self.type, self._charset()).encode("utf-8", "replace")
                if self.type == "page":
                    self._parse()
                self.preprocess()
                with open(self.abs_fn, 'wb') as f:
                    f.write(b(self.content))
            self._cache()
        elif resp.status_code == 204:  # No Content
            pass
        else:
            reason = "({} - {})".format(resp.status_code, resp.reason)
            logger.error("Failed to get {} {}".format(self.url, reason))
        return self

    def grep(self):
        """ Call built-in grep command on the downloaded resource then remove it. """
        if not self._allowed() or self._error or self.type in self.grep_exclude: # or not hasattr(self, "type")
            return self
        if not exists(self.abs_fn):  # no content, e.g. with "data:,"
            return self
        logger.debug("> Grepping {}".format(self.abs_fn))
        # make the command from input arguments
        tokens = ['grep', '--color=' + ["never", "always"][color_enabled(args.color)]]
        if hasattr(args, "grep_opts"):
            tokens.extend(args.grep_opts or [])
        if hasattr(args, "pattern") and args.pattern is not None:
            tokens.append(args.pattern)
        tokens.append(self.rel_fn)
        # then execute it ; no shell, as the file name is derived from a URL that a Web page controls
        logger.debug(">> Command: {}".format(tokens))
        p = Popen(tokens, stdout=PIPE, stderr=PIPE, cwd=args.tmp)
        out, err = p.communicate()
        if p.returncode == EXIT_MATCH:
            args.matched = True
        elif p.returncode != EXIT_NO_MATCH:
            args.failed = True
        err = err.decode('utf-8', 'replace')
        if err and err not in args.grep_errors:  # e.g. a bad pattern gives the same error for each resource
            args.grep_errors.append(err)
            sys.stderr.write(neutralize(err))
        if len(out) > 0:
            output(out.decode('utf-8', 'replace'))
        return self

    def handle(self):
        """ Handle the downloaded resource according to its type.
        - web page:     search for images (also handle raw images), scripts and style sheets
        - images:       apply multiple tools then only grep on these results
        - scripts:      try to deobfuscate then also grep on these results
        - style sheets: search for image references then download them for normal image handling
        """
        if not self._allowed() or self._error:
            return self
        # check for headers if they are to be included
        if args.inc_headers and hasattr(self, "resp_headers"):  # not set for embedded or cached resources
            with Resource("data:other/headers;none,...", self) as res:
                if not hasattr(res, "content"):  # not in cache
                    with open(res.abs_fn, 'wb') as f:
                        f.write(b('\n'.join(": ".join(item) for item in self.resp_headers.items())))
                res.grep()
        if hasattr(self, "original"):  # with --preprocess=both
            with Resource("data:original/txt;none,...", self) as res:
                res.type = "derived"
                with open(res.abs_fn, 'wb') as f:
                    f.write(self.original)
                res.grep()
        # then, derive new resources by applying available tools as defined in the global constants (see HANDLERS
        #  SECTION above)
        attr = "{}_tools".format(self.type)
        if hasattr(args, attr):
            # create a new resource for each time a tool is executed
            for tool, handler in getattr(args, attr):
                raw = "data:{}/txt;none,...".format(tool)
                with Resource(raw, self) as res:
                    res.type = "derived"
                    if not hasattr(res, "content"):  # not in cache
                        logger.debug("> Deriving {}".format(res.abs_fn))
                        with open(res.abs_fn, 'wb') as f:
                            f.write(b(run_handler(tool, handler, self, b"")))
                    res.grep()
        # now, handle resource for some particular types
        if self.type == "page":
            if not args.inc_local and not args.inc_all:
                return
            if not hasattr(self, "soup"):
                self._parse()
            self._follow(page_links(self.soup))
        elif self.type == "style":
            self._follow(style_links(self.content))

        if args.source_maps and self.type in ["script", "style"]:
            links = SOURCEMAP_REGEX.findall(self.content)[-1:]  # only the last one is valid
            self._follow([link.decode("utf-8", "replace") for link in links], "sourcemap")

    def preprocess(self):
        """ Preprocess the resource according to its type. """
        attr = '{}_preprocessors'.format(self.type)
        original = self.content
        if self.type in ["script", "style"] and args.preprocess == "no":
            self.content = b(original)
        elif hasattr(args, attr):
            for tool, handler in getattr(args, attr):
                logger.debug("> Preprocessing with {}".format(tool))
                self.content = run_handler(tool, handler, self, self.content)
            self.content = b(self.content)
            if self.type in ["script", "style"] and args.preprocess == "both" and self.content != b(original):
                self.original = b(original)

    @staticmethod
    def pprint_req(request):
        """ Pretty print method for debugging HTTP communication. """
        data = "\n\n    {}\n".format(request.body) if request.method == "POST" else "\n"
        logger.debug("Sent request:\n    {} {}\n{}".format(request.method, request.url,
                     '\n'.join('    {}: {}'.format(k, v) for k, v in sorted(request.headers.items()))) + data)

    @staticmethod
    def pprint_resp(response):
        """ Pretty print method for debugging HTTP communication. """
        logger.debug("Received response:\n    {} {}\n{}\n".format(response.status_code, response.reason,
                     '\n'.join('    {}: {}'.format(k, v) for k, v in sorted(response.headers.items()))))


# ----------------------- MAIN SECTION ----------------------
def main():
    global logger, session, args, url
    # bind termination signal (Ctrl+C) to exit handler
    signal.signal(signal.SIGINT, lambda *_: __exit_handler(code=130))
    parser = argparse.ArgumentParser(
        prog="webgrep", description=__doc__, add_help=False,
        usage="%(prog)s [OPTION]... PATTERN [URL]...",
        epilog="Please report bugs on GitHub: {}/issues/new".format(__repository__),
        formatter_class=argparse.RawTextHelpFormatter,
    )
    # argument groups are willingly the same as in grep
    regex = parser.add_argument_group("Regexp selection and interpretation")
    regex_pat = regex.add_mutually_exclusive_group()
    regex_pat.add_argument("-e", "--regexp", action=ArgCollectOption, help="use PATTERN for matching")
    regex_pat.add_argument("-f", "--file", dest="pattern_file", metavar="FILE", help="obtain PATTERN from FILE")
    regex_type = regex.add_mutually_exclusive_group()
    regex_type.add_argument("-E", "--extended-regexp", dest="grep_opts", const="-E", action="append_const",
                            help="PATTERN is an extended regular expression (ERE)")
    regex_type.add_argument("-F", "--fixed-strings", dest="grep_opts", const="-F", action="append_const",
                            help="PATTERN is a set of newline-separated fixed strings")
    regex_type.add_argument("-G", "--basic-regexp", dest="grep_opts", const="-G", action="append_const",
                            help="PATTERN is a basic regular expression (BRE)")
    regex_type.add_argument("-P", "--perl-regexp", dest="grep_opts", const="-P", action="append_const",
                            help="PATTERN is a Perl regular expression")
    regex.add_argument("-i", "--ignore-case", dest="grep_opts", const="-i", action="append_const",
                       help="ignore case distinctions")
    regex.add_argument("-w", "--word-regexp", dest="grep_opts", const="-w", action="append_const",
                       help="force PATTERN to match only whole words")
    regex.add_argument("-x", "--line-regexp", dest="grep_opts", const="-x", action="append_const",
                       help="force PATTERN to match only whole lines")
    regex.add_argument("-z", "--null-data", dest="grep_opts", const="-z", action="append_const",
                       help="a data line ends in 0 byte, not newline")
    misc = parser.add_argument_group("Miscellaneous")
    misc.add_argument("-s", "--no-messages", dest="grep_opts", const="-s", action="append_const",
                      help="suppress error messages")
    misc.add_argument("-v", "--invert-match", dest="grep_opts", const="-v", action="append_const",
                      help="select non-matching lines")
    misc.add_argument("-V", "--version", nargs=0, action=ArgVersion, help="print version information and exit")
    misc.add_argument("--help", action="help", help="display this help and exit")
    # ----- START new arguments -----
    misc.add_argument("--verbose", action="store_true", help="verbose mode")
    misc.add_argument("--keep-files", dest="keep", action="store_true",
                      help="keep temporary files in the temporary directory")
    misc.add_argument("--temp-dir", dest="tmp",
                      help="define the temporary directory (default: a new private one)")
    # ----- END new arguments -----
    output = parser.add_argument_group("Output control")
    output.add_argument("-m", "--max-count", dest="m", metavar="NUM", type=int, action=ArgCollectOption,
                        help="stop after NUM matches")
    output.add_argument("-b", "--byte-offset", dest="grep_opts", const="-b", action="append_const",
                        help="print the byte offset with output lines")
    output.add_argument("-n", "--line-number", dest="grep_opts", const="-n", action="append_const",
                        help="print line number with output lines")
    output.add_argument("--line-buffered", dest="grep_opts", const="--line-buffered", action="append_const",
                        help="flush output on every line")
    output.add_argument("-H", "--with-filename", dest="grep_opts", const="-H", action="append_const",
                        help="print the file name for each match")
    output.add_argument("-h", "--no-filename", dest="grep_opts", const="-h", action="append_const",
                        help="suppress the file name prefix on output")
    output.add_argument("--label", dest="label", metavar="LABEL", type=str, action=ArgCollectOption,
                        help="use LABEL as the standard input filename prefix")
    output.add_argument("-o", "--only-matching", dest="grep_opts", const="-o", action="append_const",
                        help="show only the part of a line matching PATTERN")
    output.add_argument("-q", "--quiet", "--silent", dest="grep_opts", const="-q", action="append_const",
                        help="suppress all normal output")
    output_type = output.add_mutually_exclusive_group()
    output_type.add_argument("--binary-files", dest="binary_files", metavar="TYPE", choices=['binary', 'text',
                             'without-match'], default=None, action=ArgCollectOption,
                             help="assume that binary files are TYPE;\nTYPE is 'binary', 'text', or 'without-match'")
    output_type.add_argument("-a", "--text", dest="grep_opts", const="-a", action="append_const",
                             help="equivalent to --binary-files=text")
    output_type.add_argument("-I", dest="grep_opts", const="-I", action="append_const",
                             help="equivalent to --binary-files=without-match")
    output_match = output.add_mutually_exclusive_group()
    output_match.add_argument("-L", "--files-without-match", dest="grep_opts", const="-L", action="append_const",
                              help="print only names of FILEs containing no match")
    output_match.add_argument("-l", "--files-with-matches", dest="grep_opts", const="-l", action="append_const",
                              help="print only names of FILEs containing matches")
    output.add_argument("-c", "--count", dest="grep_opts", const="-c", action="append_const",
                        help="print only a count of matching lines per FILE")
    output.add_argument("--color", "--colour", dest="color", metavar="WHEN", choices=["always", "never", "auto"],
                        default="auto", help="color the matches ;\nWHEN is 'always', 'never', or 'auto' (default, only "
                        "on a terminal)")
    output.add_argument("-T", "--initial-tab", dest="grep_opts", const="-T", action="append_const",
                        help="make tabs line up (if needed)")
    output.add_argument("-Z", "--null", dest="grep_opts", const="-Z", action="append_const",
                        help="print 0 byte after FILE name")
    context = parser.add_argument_group("Context control")
    context.add_argument("-B", "--before-context", dest="B", metavar="NUM", type=int, action=ArgCollectOption,
                         help="print NUM lines of leading context")
    context.add_argument("-A", "--after-context", dest="A", metavar="NUM", type=int, action=ArgCollectOption,
                         help="print NUM lines of trailing context")
    context.add_argument("-C", "--context", dest="C", metavar="NUM", type=int, action=ArgCollectOption,
                         help="print NUM lines of output context")
    # the first one is PATTERN unless -e or -f is used
    parser.add_argument("url", metavar="PATTERN [URL]", nargs='*', help=argparse.SUPPRESS)
    # ----- START new arguments -----
    web = parser.add_argument_group("Web options")
    web.add_argument("-r", "--local-resources", dest="inc_local", action="store_true",
                     help="also grep local resources (same-origin)")
    web.add_argument("-R", "--all-resources", dest="inc_all", action="store_true",
                     help="also grep all resources (even non-same-origin)")
    web.add_argument("--preprocess", metavar="WHEN", choices=["yes", "no", "both"], default="yes",
                     help="grep the scripts and style sheets once made readable ('yes', default),\n"
                     "as downloaded ('no', faster) or in both forms ('both')")
    web.add_argument("--source-maps", action="store_true",
                     help="also grep the original sources given by the source maps of scripts and style sheets")
    web.add_argument("--include-headers", dest="inc_headers", action="store_true", help="also grep HTTP headers")
    web.add_argument("--include-errors", dest="inc_errors", action="store_true",
                     help="also grep the content of HTTP error pages (e.g. 404)")
    web.add_argument("--cookie", action=GetHeader, help="use a session cookie in the HTTP headers (same-origin only)")
    web.add_argument("--referer", action=GetHeader, help="provide the referer in the HTTP headers")
    web.add_argument("-k", "--insecure", action="store_true", help="do not verify TLS certificates")
    web.add_argument("--timeout", metavar="SECONDS", type=positive_float, default=TIMEOUT,
                     help="give up when a server does not respond for this time (default: {})".format(TIMEOUT))
    web.add_argument("--handler-time", metavar="SECONDS", type=positive_float, default=HANDLER_TIME,
                     help="stop a handler (e.g. OCR) on a resource after this time (default: {})".format(HANDLER_TIME))
    web.add_argument("--max-time", metavar="SECONDS", type=positive_float, default=MAX_TIME,
                     help="give up on a resource not downloaded after this time (default: {})".format(MAX_TIME))
    web.add_argument("--max-size", metavar="MB", type=positive_float, default=MAX_SIZE,
                     help="give up on a resource larger than this size (default: {})".format(MAX_SIZE))
    web.add_argument("--jobs", metavar="NUM", type=positive_int, default=JOBS,
                     help="number of parallel downloads (default: {})".format(JOBS))
    web = parser.add_argument_group("Proxy settings (by default, system proxy settings are used)")
    web.add_argument("-d", "--disable-proxy", dest="proxy", action="store_false", help="manually disable proxy")
    web.add_argument("--http-proxy", dest="http", action=ProxySetting, help="manually set the HTTP proxy")
    web.add_argument("--https-proxy", dest="https", action=ProxySetting, help="manually set the HTTPS proxy")
    # ----- END new arguments -----
    args = parser.parse_intermixed_args()
    args.cache, args.matched, args.failed, args.grep_errors, args.pattern = None, False, False, [], None
    args.grep_opts = getattr(args, "grep_opts", None) or []
    patterns = None
    if args.pattern_file is not None:
        # read it now, as grep is run many times and from another folder
        try:
            with open(0 if args.pattern_file == "-" else args.pattern_file, 'rb') as f:
                patterns = f.read()
        except OSError as e:
            parser.error("{}: {}".format(args.pattern_file, e.strerror))
    elif "--regexp" not in args.grep_opts:
        if len(args.url) == 0:
            parser.error("no pattern provided")
        args.pattern = args.url.pop(0)
    if len(args.url) == 0:
        parser.error("no URL provided")
    try:
        args.tmp = prepare_temp_dir(args.tmp, args.keep)
    except OSError as e:
        parser.error(str(e))
    if patterns is not None:
        with open(join(args.tmp, PATTERN_FILE), 'wb') as f:
            f.write(patterns)
        args.grep_opts += ["--file", PATTERN_FILE]
    if args.keep:
        try:
            args.cache_file = join(args.tmp, CACHE_FILE)
            with open(args.cache_file) as f:
                args.cache = json.load(f)
        except Exception:
            args.cache = {}
    if not hasattr(args, "proxies"):
        args.proxies = {}
    if not hasattr(args, "headers"):
        args.headers = {}
    # verify TLS certificates by default ; prepared requests ignore the CA bundle variables, hence reading them here
    args.verify = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or True
    if args.insecure:
        args.verify = False
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    # configure logging and get the root logger
    args.verbose = [logging.INFO, logging.DEBUG][args.verbose]
    logging.basicConfig(format=LOG_FORMAT, datefmt=DATE_FORMAT, level=args.verbose)
    logger = logging.getLogger()
    coloredlogs.DEFAULT_LOG_FORMAT = LOG_FORMAT
    coloredlogs.DEFAULT_DATE_FORMAT = DATE_FORMAT
    coloredlogs.install(args.verbose)
    logger.addFilter(neutralize_record)
    # attach tools and preprocessors to args
    installed = {}
    for item in ['tools', 'preprocessors']:
        for res in RESOURCE_TYPES:
            a = '{}_{}'.format(res, item).upper()
            if a in globals():
                for k, v in globals()[a].items():
                    if k not in installed:  # a tool can apply to several types, but warn only once
                        installed[k] = __installed(k, v[0], None if "-s" in args.grep_opts else v[2])
                setattr(args, a.lower(), [(k, v[1]) for k, v in globals()[a].items() if installed[k]])
    # running the main stuff ;
    done = []
    try:
        session = Session()
        session.mount("file://", LocalFileAdapter())
        logger.debug("Using temporary folder {}".format(args.tmp))
        logger.debug("Cache {}".format(["enabled", "disabled"][args.cache is None]))
        for url in args.url:
            if url in done:
                continue
            done.append(url)
            args.seen = {urldefrag(url).url}
            #  if --keep-files is used and the URL is in the cache, use it
            if args.cache and url in args.cache:
                logger.debug("Using cache for page {} and its associated resources".format(url))
                for rel_fn in list(args.cache[url]):
                    # force an empty scheme and host, otherwise "host:port/..." is parsed with "host" as the scheme
                    with Resource("///" + rel_fn) as res:
                        res.grep()
                continue
            #  otherwise, download the page and its resources
            logger.debug("Downloading page {} and its associated resources".format(url))
            try:
                with Resource(url) as page:
                    page.grep().handle()
                    if page.failed:
                        args.failed = True
            except Exception as e:  # go on with the next URL
                logger.error("Failed to process {} ({})".format(url, e))
                logger.debug("Traceback:", exc_info=True)
                args.failed = True
    except Exception as e:
        logger.exception("Unexpected error: {}".format(str(e)))
        __exit_handler(code=EXIT_ERROR)
    # gracefully close after running the main stuff
    if args.failed and not (args.matched and "-q" in args.grep_opts):
        __exit_handler(code=EXIT_ERROR)
    __exit_handler(code=EXIT_MATCH if args.matched else EXIT_NO_MATCH)


if __name__ == '__main__':
    main()
