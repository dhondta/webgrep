# -*- coding: UTF-8 -*-
""" Handlers applied to the resources, according to their type.

Categories:
- preprocessors: applied on downloaded resources ; these REPLACE the resource
- tools: applied after resource download and processing ; these DERIVE new resources
Naming convention:
  [resource type]_[preprocessors|tools]
  e.g. STYLE_TOOLS, IMAGE_PREPROCESSORS
Structure: dictionary with
- key: the name of the binary or module
- value: tuple of the form (type, handler, message if not exists)
   NB: the handler always takes a Resource object in argument
Handlers are automatically set as attributes in 'args'
"""
import jsbeautifier
import json
import os
import re
from contextlib import nullcontext
from os.path import join, realpath
from subprocess import run, DEVNULL, PIPE

from .common import args, b, logger, s, time_limit, LimitExceeded


# comments, strings and URLs come first, so that their braces and semicolons are not considered as separators ; when
#  unterminated, they extend to the end (of the line for strings), which also keeps the matching time linear
CSS_TOKEN_REGEX = re.compile(rb"""/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|"""
                             rb"""url\((?!\s*["'])[^)]*(?:\)|\Z)|\{\s*|;[\s}]*|\}[\s}]*""", re.S | re.I)


# -------------------- HELPERS SECTION ---------------------
get_cmd = lambda t: lambda r: run_tool(t, r.rel_fn).stdout


def run_tool(*cmd):
    """ Run a tool in the temporary folder. Unlike with Popen, it is killed if the handler reaches its time limit. """
    return run(cmd, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, cwd=args.tmp)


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


# -------------------- FUNCTIONS SECTION --------------------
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
            with page.__class__(inline, page) as res:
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


# -------------------- REGISTRY SECTION ---------------------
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
