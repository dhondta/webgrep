# Changelog

Only the main changes are listed. See the [commits](https://github.com/dhondta/webgrep/commits/main) for the details.

## 1.24

- More resources are followed: `srcset`, `<picture>`, icons, preloads, image inputs, video posters, `<embed>`, `<object>`, `style` attributes and the CSS `@import` rule.
- PDF documents are handled: text, metadata and strings. This requires `pdftotext` (`poppler-utils`).
- Resources are downloaded in parallel. Use `--jobs 1` for the previous behavior.
- Scripts and style sheets embedded as `data:` URLs are made readable too.
- New options: `--preprocess`, `--source-maps`, `--include-errors` and `--jobs`.

## 1.23

**Security**

- An unreachable proxy is reported. The requests were sent directly before, which could reveal the IP address of the user.
- `--disable-proxy` also applies to redirections, and `NO_PROXY` is honored.
- A remote page cannot refer or redirect to local files.
- A page cannot send escape sequences to the terminal.

**To check when upgrading**

- The exit code is the one of `grep`: `1` without any match and `2` for an error, instead of `0`.
- The output is only colored on a terminal. Use `--color=always` for the previous behavior.
- The errors of `grep` go to the standard error, and there are no more blank lines between the resources.

**Improvements**

- A resource or handler that fails does not stop the processing anymore.
- Relative links are resolved correctly for URLs without a trailing slash, redirected pages and `<base href>`.
- Handlers apply to local files (`file://`).
- Comments, strings and embedded images are kept intact in minified style sheets.
- A resource used several times in a page is only processed once.
- More scripts are recognized (e.g. `application/x-javascript`), and so are images served with a generic type.
- Handlers have a time limit, and the start is faster.
- URLs that only differ by their query are handled separately.
- New options: `--timeout`, `--max-time`, `--max-size`, `--handler-time` and `--color`. `-f` supports relative paths and the standard input.
- Options can be given between the pattern and the URLs, and several URLs with `-e` or `-f`.

## 1.22

**Security**

- TLS certificates are verified. Use `-k` for a site with a self-signed or expired certificate.
- The value of `--cookie` is only sent to the origin of the given URL.

**Improvements**

- The charset of the resources is taken into account ([#2](https://github.com/dhondta/webgrep/issues/2)).

## 1.21

**Security**

- A page cannot write files outside of the temporary folder anymore (path traversal).
- The temporary folder is private and has an unpredictable name.

**Improvements**

- `--keep-files` supports several URLs, and hosts with a port.
