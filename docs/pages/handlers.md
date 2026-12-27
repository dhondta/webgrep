# Resource handlers

Handlers transform the downloaded resources, or derive new ones from them, so that `grep` can find what it would otherwise miss.

| Resource type | Handler                                        | Kind         | Requires    |
|---------------|------------------------------------------------|--------------|-------------|
| Web page      | inline scripts and styles extraction           | preprocessor | -           |
| Script        | beautifying and deobfuscation (`jsbeautifier`) | preprocessor | -           |
| Style sheet   | unminifying (regular expressions)              | preprocessor | -           |
| Image         | EXIF metadata                                  | tool         | `exiftool`  |
| Image         | printable strings                              | tool         | `strings`   |
| Image         | steganography, empty passphrase                | tool         | `steghide`  |
| Image         | OCR                                            | tool         | `tesseract` |
| PDF           | text                                           | tool         | `pdftotext` |
| PDF           | metadata                                       | tool         | `exiftool`  |
| PDF           | printable strings                              | tool         | `strings`   |
| Source map    | original sources (with `--source-maps`)        | preprocessor | -           |

- A **preprocessor** *replaces* the content of the resource before it is grepped.
- A **tool** *derives* a new resource, which is grepped in addition to the original one.

A tool that is not installed is skipped with a warning (see [Installation](installation.md#optional-tools)). A handler that fails or takes more than 60 seconds (see `--handler-time`) on a resource is reported, and the other resources are still processed.

The type of a resource comes from the `Content-Type` header of the response, not from its file name (except for [local files](cli/webgrep.md#local-files)). If this header is missing or too generic, such as `application/octet-stream`, common image formats and PDF are recognized from their first bytes and scripts from the `.js` extension. Handlers also apply when the URL given to `webgrep` is itself a script, a style sheet, an image or a PDF.

-----

## Walkthrough

The examples below use this Web page, served on `http://localhost:8000`, with a flag hidden in each resource:

```html
<html>
<head>
  <link rel="stylesheet" href="style.css">
  <script src="app.js"></script>
</head>
<body>
  <p>Welcome!</p>
  <!-- TODO: remove FLAG{html_comment} -->
  <img src="photo.jpg">
  <img src="holiday.jpg">
</body>
</html>
```

By default, only the page is grepped, including its comments:

```console
$ webgrep FLAG http://localhost:8000
<!-- TODO: remove FLAG{html_comment} -->
```

With `-r`, the resources are also downloaded and handled. `-H` shows which one each match comes from, and `-o` only prints the match:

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

`logo.png` does not appear in the page: it is the background image of `style.css`.

### Names of the resources

| Name                        | Resource                                                                         |
|-----------------------------|----------------------------------------------------------------------------------|
| `host/index.html`           | the page, when its URL ends with a host or a folder                              |
| `host/app.js_055e0114`      | a URL with a query (e.g. `app.js?v=1`), which is replaced by a hash              |
| `host/photo.jpg_strings-001.txt` | the output of the `strings` tool on `photo.jpg`                             |
| `host/index.html_inline-000.script` | the first inline script or style of the page                             |
| `host/index.html_image-001.png` | an image embedded in the page as a `data:` URL                               |
| `host/app.js_original-000.txt` | the script before preprocessing (with `--preprocess both`)                       |
| `host/index.html_other-000.headers` | the HTTP headers of the response (with `--include-headers`)              |

The number counts all the resources derived from the same parent.

-----

## Web pages

The inline scripts and styles are taken out of the page and handled as separate resources, with the preprocessors for scripts and style sheets. They are extracted even without `-r` or `-R`, as they do not need any download.

With `-r` or `-R`, WebGrep then follows:

- the images: `<img>` and `<picture>`, with every size of `srcset`, `<input type="image">`, the poster of `<video>`, and the images of `style` attributes;
- the scripts: `<script src="...">`;
- the style sheets: `<link rel="stylesheet">`;
- the icons (`<link rel="icon">`, `<link rel="apple-touch-icon">`, ...) and preloaded images, scripts and style sheets;
- the embedded documents: `<embed>` and `<object>`.

Those embedded in the page as `data:` URLs are handled in the same way.

Relative links are resolved from `<base href="...">` if there is one, and from the final URL after a redirection. Other links are not followed.

-----

## Scripts

[`jsbeautifier`](https://pypi.org/project/jsbeautifier/) puts each statement on its own line and unpacks the output of popular obfuscators. `app.js` is a single line:

```js
function check(p){var k="FLAG{in_the_script}";if(p==k){alert("ok")}else{alert("no")}}
```

Without preprocessing, any match would return the whole script. Here, only the relevant line is output:

```console
$ webgrep FLAG http://localhost:8000/app.js
    var k = "FLAG{in_the_script}";
```

!!! warning "Patterns with spaces"
    The beautified script is grepped, not the original one. For example, `k="FLAG` does not match anymore, as it became `k = "FLAG`. Use `k *= *"FLAG` instead, or `--preprocess both`.

Beautifying is slow for large scripts: about 8 seconds for 1 MB. If it takes more than `--handler-time`, the original script is grepped. With `--preprocess no`, scripts and style sheets are grepped as downloaded, and with `--preprocess both`, in both forms:

```console
$ webgrep -H --preprocess both FLAG http://localhost:8000/app.js
localhost:8000/app.js:    var k = "FLAG{in_the_script}";
localhost:8000/app.js_original-000.txt:function check(p){var k="FLAG{in_the_script}";if(p==k){alert("ok")}else{alert("no")}}
```

### Source maps

Built scripts and style sheets can refer to a source map, which often holds the original files with their comments. As browsers only load it in their developer tools, it is only downloaded with `--source-maps`. Each original file is preceded by its name:

```console
$ webgrep -r -H --source-maps FLAG http://localhost:8000/min.js
localhost:8000/min.js.map:// FLAG{source_comment}
```

Like for the other resources, `-r` or `-R` is needed, unless the source map is embedded.

-----

## Style sheets

When a line is longer than 256 characters, the style sheet is considered as minified, and each rule and property is put on its own line:

```css
.a {
  color:red
}
.b {
  background:url("logo.png")
}
/* FLAG{css_comment} */
```

With `-r` or `-R`, the images referenced with `url(...)` and the style sheets of `@import` rules are then downloaded and handled.

Comments, strings and URLs are kept as is, for example `/* FLAG{css_comment} */`.

-----

## Images

An image is binary, so it is not grepped itself: **only the output of the tools is**. If none of them is installed, nothing is searched in images.

### EXIF metadata

[`exiftool`](https://exiftool.org) outputs a line per tag, so that the name of a tag can also be used as the pattern:

```console
$ webgrep '^Comment' http://localhost:8000/photo.jpg
Comment                         : FLAG{exif_comment}
```

### Strings

`strings` outputs the sequences of at least 4 printable characters. It finds, for example, data appended after the end of an image (which `exiftool` also warns about):

```console
$ webgrep -H after http://localhost:8000/logo.png
localhost:8000/logo.png_exiftool-000.txt:Warning                         : [minor] Trailer data after PNG IEND chunk
localhost:8000/logo.png_strings-001.txt:FLAG{after_the_end}
```

### Steganography

[`steghide`](https://steghide.sourceforge.net) extracts a file hidden in a JPEG or BMP image. Only an empty passphrase is tried:

```console
$ echo 'FLAG{hidden_with_steghide}' > secret.txt
$ steghide embed -cf holiday.jpg -ef secret.txt -p ''
$ webgrep -H hidden http://localhost:8000/holiday.jpg
localhost:8000/holiday.jpg_steghide-002.txt:FLAG{hidden_with_steghide}
```

If a passphrase is needed, keep the files with `--keep-files` and run `steghide` on the image.

### OCR

[`tesseract`](https://github.com/tesseract-ocr/tesseract) recognizes the text drawn in an image. It runs with 8 page segmentation modes and the distinct lines are merged, which makes it by far the slowest handler. As recognition is not perfect, prefer a short pattern and ignore the case (`-i`).

-----

## PDF

Like for images, only the output of the tools is grepped. The text of a PDF is usually compressed, hence `pdftotext` is needed for finding it, while `exiftool` gives the metadata such as the title or the author:

```console
$ webgrep -H -E 'FLAG|Title' http://localhost:8000/report.pdf
localhost:8000/report.pdf_exiftool-000.txt:Title                           : Quarterly report
localhost:8000/report.pdf_strings-001.txt:<</Title(Quarterly report)>>
localhost:8000/report.pdf_pdftotext-002.txt:FLAG{in_the_pdf}
```

The PDF documents that the page links to with `<a>` are not followed: give their URLs explicitly.
