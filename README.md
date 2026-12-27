<p align="center"><img src="https://github.com/dhondta/webgrep/raw/main/docs/pages/img/logo.png"></p>
<h1 align="center">WebGrep <a href="https://twitter.com/intent/tweet?text=WebGrep%20-%20Grep%20Web%20pages%20and%20their%20resources%20using%20JS%20deobfuscation,%20CSS%20unminifying%20and%20image%20OCR.%0D%0Ahttps%3a%2f%2fgithub%2ecom%2fdhondta%2fwebgrep%0D%0A&hashtags=python,grep,webpage,ocr,tesseract,cssunminifier,jsdeobfuscation,jsbeautifier,ctftools"><img src="https://img.shields.io/badge/Tweet--lightgrey?logo=twitter&style=social" alt="Tweet" height="20"/></a></h1>
<h3 align="center">Grep Web pages and their resources.</h3>

[![PyPi](https://img.shields.io/pypi/v/webgrep-tool.svg)](https://pypi.python.org/pypi/webgrep-tool/)
[![Python Versions](https://img.shields.io/pypi/pyversions/webgrep-tool.svg)](https://pypi.python.org/pypi/webgrep-tool/)
[![Read The Docs](https://readthedocs.org/projects/webgrep/badge/?version=latest)](https://webgrep.readthedocs.io/en/latest/?badge=latest)
[![Build Status](https://github.com/dhondta/webgrep/actions/workflows/python-package.yml/badge.svg)](https://github.com/dhondta/webgrep/actions/workflows/python-package.yml)
[![Security](https://github.com/dhondta/webgrep/actions/workflows/security.yml/badge.svg)](https://github.com/dhondta/webgrep/actions/workflows/security.yml)
[![Coverage Status](https://raw.githubusercontent.com/dhondta/webgrep/coverage-badge/docs/coverage.svg)](https://github.com/dhondta/webgrep/actions/workflows/python-package.yml)
[![License](https://img.shields.io/pypi/l/webgrep-tool.svg)](https://pypi.python.org/pypi/webgrep-tool/)

WebGrep searches for a pattern in a Web page **and in what the page loads**: scripts, style sheets, images and more. It relies on the well-known [`grep`](https://linux.die.net/man/1/grep) tool and supports most of its options, but first makes the resources greppable: it beautifies JavaScript, unminifies CSS and extracts the text, metadata and hidden data of images and PDF documents.

It is handy for CTF challenges, Web application assessments, or simply for finding where something comes from in a page.

## :floppy_disk: Installation

```session
$ pip install webgrep-tool
```

:warning: The package is `webgrep-tool`, not `webgrep`, which is another project.

The image and PDF handlers rely on optional tools ; those that are missing are skipped with a warning:

```session
$ sudo apt-get install libimage-exiftool-perl steghide binutils tesseract-ocr poppler-utils
```

## :fast_forward: Quick Start

Search in the page only, like `curl ... | grep ...` would do:

```session
$ webgrep FLAG http://localhost:8000
<!-- TODO: remove FLAG{html_comment} -->
```

Also search in its resources (`-r`), showing where each match comes from (`-H`) and only the match (`-o`):

```session
$ webgrep -r -H -o 'FLAG{[a-z_]*}' http://localhost:8000
localhost:8000/index.html:FLAG{html_comment}
localhost:8000/photo.jpg_exiftool-000.txt:FLAG{exif_comment}
localhost:8000/photo.jpg_strings-001.txt:FLAG{exif_comment}
localhost:8000/holiday.jpg_steghide-002.txt:FLAG{hidden_with_steghide}
localhost:8000/app.js:FLAG{in_the_script}
localhost:8000/style.css:FLAG{css_comment}
localhost:8000/logo.png_strings-001.txt:FLAG{after_the_end}
```

See the [walkthrough](https://webgrep.readthedocs.io/en/latest/handlers.html#walkthrough) for how each of these flags is hidden and found.

## :mag: Options

In addition to the ones of `grep` (`-i`, `-E`, `-o`, `-H`, `-c`, `-A`, `-f`, ...):

Option | Description
--- | ---
`-r` | also search in the resources of the **same origin** (scheme, host and port)
`-R` | also search in **all** the resources, including those of other sites
`--include-headers` | also search in the HTTP response headers
`--include-errors` | also search in HTTP error pages (e.g. 404)
`--preprocess` | search in the scripts and style sheets once made readable (`yes`), as downloaded (`no`, faster) or `both`
`--source-maps` | also search in the original sources of the scripts and style sheets
`--jobs` | number of parallel downloads
`--cookie`, `--referer` | set these request headers ; the cookie is only sent to the origin of the given URL
`--keep-files` | keep the downloaded files, for searching for another pattern without downloading again
`-k` | do not verify TLS certificates
`--timeout` | time to wait for a server that does not respond
`--max-time`, `--max-size` | limits for the download of each resource
`-d`, `--http-proxy`, `--https-proxy` | ignore or set the proxy

The exit code is the one of `grep`: `0` for a match, `1` for no match and `2` for an error. WebGrep does not crawl: it does not follow the links to other pages.

See `webgrep --help` or the [documentation](https://webgrep.readthedocs.io/en/latest/cli/webgrep.html) for all the options, with examples.

## :pushpin: Resource Handlers

Resource | What is done | With
--- | --- | ---
Web page | inline scripts and styles are extracted and handled like the ones below | -
Script | beautifying and deobfuscation | `jsbeautifier`
Style sheet | unminifying ; the images and style sheets it refers to are also handled | -
Source map | original sources, with `--source-maps` | -
Image | EXIF metadata | `exiftool`
Image | printable strings | `strings`
Image | steganography, with an empty passphrase | `steghide`
Image | OCR | `tesseract`
PDF | text | `pdftotext`
PDF | metadata and printable strings | `exiftool`, `strings`

The handlers are in [`handlers.py`](https://github.com/dhondta/webgrep/blob/main/src/webgrep/handlers.py). Adding one takes a function and a line in a dictionary: see [Extending WebGrep](https://webgrep.readthedocs.io/en/latest/extending.html).

## :gear: How It Works

Each resource goes through two processes. First, **Create** gets a resource, makes it readable and greps it:

```mermaid
flowchart LR
    resource["<b>Resource</b><br/>(represented by URL)"] --> cached{"In cache?"}
    cached -- Yes --> load["<b>Load</b> from cache"]
    cached -- No --> wanted{"Download?"}
    wanted -- No --> stop(["<b>Stop</b><br/>(dispose resource)"])
    wanted -- Yes --> download["<b>Download</b><br/>and cache"]
    download --> preprocess["<b>Preprocess</b><br/>(based on resource type)"]
    preprocess --> grep["<b>Grep</b><br/>(using OS tool)"]
    load -- "no need to download again<br/>for another pattern" --> grep
    grep --> handle[["<b>Handle</b><br/>resource"]]
```

Then, **Handle** derives new resources from it, with tools and by following its links. Each of them goes through *Create* in turn:

```mermaid
flowchart LR
    resource["<b>Resource</b><br/>(with its content)"] --> headers{"Include HTTP<br/>headers?"}
    headers -- Yes --> create1[["<b>Create</b><br/>resource with headers"]]
    headers -- No --> tool["<b>Apply tool</b><br/>(based on resource type)"]
    create1 --> tool
    tool --> create2[["<b>Create</b><br/>resource with tool result"]]
    create2 --> othertool{"Other tool?"}
    othertool -- Yes --> tool
    othertool -- No --> parse["<b>Parse</b><br/>(based on resource type)"]
    parse --> create3[["<b>Create</b><br/>resource with found item"]]
    create3 --> otheritem{"Other item?"}
    otheritem -- Yes --> parse
    otheritem -- No --> stop(["<b>Stop</b>"])
```

See [How it works](https://webgrep.readthedocs.io/en/latest/internals.html) for the details.

## :books: Documentation

- [Command-line tool](https://webgrep.readthedocs.io/en/latest/cli/webgrep.html): options, examples, exit codes, proxies and local files
- [Resource handlers](https://webgrep.readthedocs.io/en/latest/handlers.html): what is found in each type of resource
- [Troubleshooting](https://webgrep.readthedocs.io/en/latest/troubleshooting.html): why a pattern is not found, common errors and limitations
- [Changelog](https://webgrep.readthedocs.io/en/latest/changelog.html)
- [Contributing](https://webgrep.readthedocs.io/en/latest/contributing.html): contributions are welcome, especially new handlers

Please report vulnerabilities [privately](https://github.com/dhondta/webgrep/blob/main/SECURITY.md), not in public issues.


<p align="center"><a href="#"><img src="https://img.shields.io/badge/Back%20to%20top--lightgrey?style=social" alt="Back to top" height="20"/></a></p>
