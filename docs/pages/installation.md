# Installation

## System requirements

- **Platform**: Linux
- **Prerequisite**: the `grep` tool
- **Python**: 3.10 or later

## Installing WebGrep

WebGrep is available on [PyPI](https://pypi.org/project/webgrep-tool/) as `webgrep-tool` (do not confuse it with the [`webgrep`](https://pypi.org/project/webgrep/) package, which has nothing to do with this tool):

```console
$ pip install webgrep-tool
```

This installs the `webgrep` command.

!!! tip "Error: externally-managed-environment"
    Recent Linux distributions do not allow `pip` to install packages for the whole system. Use [`pipx`](https://pipx.pypa.io), which installs the tool in its own environment:

    ```console
    $ sudo apt-get install pipx
    $ pipx install webgrep-tool
    ```

To upgrade, use `pip install --upgrade webgrep-tool` or `pipx upgrade webgrep-tool`, after a look at the [changelog](changelog.md).

## Optional tools

The image and PDF handlers rely on external tools. WebGrep works without them: a missing tool is skipped with a warning (use `-s` to silence it).

| Tool        | Used for                                   | Debian/Ubuntu package    |
|-------------|--------------------------------------------|--------------------------|
| `exiftool`  | getting metadata from images and PDF       | `libimage-exiftool-perl` |
| `steghide`  | extracting hidden data (empty passphrase)  | `steghide`               |
| `strings`   | getting printable strings (images and PDF) | `binutils`               |
| `tesseract` | applying OCR on images                     | `tesseract-ocr`          |
| `pdftotext` | getting the text of PDF documents          | `poppler-utils`          |

```console
$ sudo apt-get install libimage-exiftool-perl steghide binutils tesseract-ocr poppler-utils
```

To see which ones are missing, run `webgrep` without `-s` on any page: a warning is displayed for each of them.
