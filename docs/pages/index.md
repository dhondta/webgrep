# Introduction

[![PyPi](https://img.shields.io/pypi/v/webgrep-tool.svg)](https://pypi.python.org/pypi/webgrep-tool/)
[![Python Versions](https://img.shields.io/pypi/pyversions/webgrep-tool.svg)](https://pypi.python.org/pypi/webgrep-tool/)
[![Build Status](https://github.com/dhondta/webgrep/actions/workflows/python-package.yml/badge.svg)](https://github.com/dhondta/webgrep/actions/workflows/python-package.yml)
[![Security](https://github.com/dhondta/webgrep/actions/workflows/security.yml/badge.svg)](https://github.com/dhondta/webgrep/actions/workflows/security.yml)
[![Coverage Status](https://raw.githubusercontent.com/dhondta/webgrep/coverage-badge/docs/coverage.svg)](https://github.com/dhondta/webgrep/actions/workflows/python-package.yml)
[![License](https://img.shields.io/pypi/l/webgrep-tool.svg)](https://pypi.python.org/pypi/webgrep-tool/)

The WebGrep tool aims to grep a Web page and, if required, its related resources but with some additional features for preprocessing and deriving new resources.

For this purpose, WebGrep :

- Relies on the common `grep` tool.
- Supports most of its options. `-r` and `-R` have another meaning, though: they include the resources of the page as, by design, WebGrep is not aimed to crawl Web pages.
- Gets page-related resources like images, scripts and style sheets.
- Holds extra features for applying transformations on these resources in order to get more relevant results.

Quick example:

```console
$ pip install webgrep-tool
$ webgrep -o 'Example [A-Z][a-z]*' https://example.com
Example Domain
```

See [Installation](installation.md) for the system requirements [Command-line tool](cli/webgrep.md) for the options and [Resource handlers](handlers.md) for what can be found in scripts, style sheets and images.

-----

## What it finds

On a page with a flag hidden in each of its resources, `curl` and `grep` only find the one of the page itself:

```console
$ curl -s http://localhost:8000 | grep -o 'FLAG{[a-z_]*}'
FLAG{html_comment}
```

WebGrep also finds the ones in the scripts, the style sheets and the images:

```console
$ webgrep -r -H -o 'FLAG{[a-z_]*}' http://localhost:8000
localhost:8000/index.html:FLAG{html_comment}
localhost:8000/photo.jpg_exiftool-000.txt:FLAG{exif_comment}
localhost:8000/photo.jpg_strings-001.txt:FLAG{exif_comment}
localhost:8000/holiday.jpg_steghide-002.txt:FLAG{hidden_with_steghide}
localhost:8000/app.js:FLAG{in_the_script}
localhost:8000/style.css:FLAG{css_comment}
localhost:8000/logo.png_strings-001.txt:FLAG{after_the_end}
```

The [walkthrough](handlers.md#walkthrough) explains each of them.

-----

## Rationale

During multiple scenario's in my professional life, I required to search for keywords in the sources of various Web pages but also in the related resources like scripts and images. After parsing some projects on GitHub, I realized there was no consistent tool for handling Grep-like functionality for the Web pages.

Moreover, taking into account that there can be hidden/obfuscated data/stuffs in Web pages or their related resources (e.g. an obfuscated JavaScript), I wanted a tool that could integrate such features extensively while keeping a self-contained characteristic for easy integration into the operating system.

It can easily be shown that lots of Web servers are using minified CSS or obfuscated minified JavaScripts and that grepping such resources would be useless because of their nature. Therefore, the required tool has to be able to transform resources as much as possible in order to make them greppable.

-----

## Definitions

In the remainder of this documentation, the following terms are used:

- **Resource**: The main entity ; can be a Web page, an image, a script, a style sheet or anything else.

- **Preprocessors**: These are transformations applied based on the resource type ; can be a JavaScript deobfuscator, a CSS unminifier, ...

- **Tools**: These are alternative tools that can be used to derive new resources based on the resource type ; can be `exiftool` or `tesseract-ocr` for an image, ...
