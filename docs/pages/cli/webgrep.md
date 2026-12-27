# `webgrep`

```console
$ webgrep [OPTION]... PATTERN [URL]...
```

`webgrep` downloads each URL, saves it to a temporary folder (a new private one by default, see `--temp-dir`) and greps it with the `grep` tool. With `-r` or `-R`, it also downloads and greps the [resources of the page](../handlers.md#web-pages), after preprocessing them (see [How it works](../internals.md)).

The options are the ones of `grep`, except for these:

| Option                                | Description                                                                                |
|---------------------------------------|--------------------------------------------------------------------------------------------|
| `-r`                                  | also grep the resources of the [same origin](../internals.md#same-origin)                  |
| `-R`                                  | also grep all the resources, including those of other sites                                |
| `--include-headers`                   | also grep the HTTP response headers                                                        |
| `--include-errors`                    | also grep the content of HTTP error pages, such as a 404                                   |
| `--preprocess`                        | grep the scripts and style sheets once [made readable](../handlers.md#scripts), as downloaded or both |
| `--source-maps`                       | also grep the original sources of the scripts and style sheets                             |
| `--jobs`                              | number of parallel downloads                                                               |
| `--cookie`, `--referer`               | set these request headers                                                                  |
| `-k`                                  | do not verify TLS certificates                                                             |
| `--timeout`                           | time to wait for a server that does not respond, in seconds                                |
| `--max-time`, `--max-size`            | limits for the download of each resource, in seconds and in megabytes                      |
| `--handler-time`                      | limit for each [handler](../handlers.md) on each resource, in seconds                      |
| `-d`, `--http-proxy`, `--https-proxy` | ignore or set the [proxy](#proxy)                                                          |
| `--keep-files`, `--temp-dir`          | keep the downloaded files for another search, and choose where                             |
| `--verbose`                           | show the requests, the handlers and the `grep` commands                                    |

## Methodology

1. Only grep the Web page:

    ```console
    $ webgrep keyword http://example.com
    ```

2. Then grep the Web page and its same-origin resources:

    ```console
    $ webgrep -r keyword http://example.com
    ```

3. Now grep the Web page with all its related resources:

    ```console
    $ webgrep -R keyword http://example.com
    ```

4. If relevant, also grep the HTTP headers (e.g. for inspecting a cookie):

    ```console
    $ webgrep cookie http://example.com --include-headers
    ```

!!! tip "Re-grepping without downloading again"
    With `--keep-files`, the downloaded resources are kept in the temporary folder (`/tmp/webgrep-<uid>` by default, where `<uid>` is your user ID) with a cache, so that a next run with `--keep-files` greps them for another pattern without downloading them again. A folder that belongs to another user, or that any user can write to, is refused.

!!! warning "TLS certificates"
    TLS certificates are verified by default. A resource whose certificate is not valid is reported and skipped. To trust a private certificate authority, set `REQUESTS_CA_BUNDLE` to its certificate file. With `-k` (`--insecure`), certificates are not verified: anyone on the network path can then read the requests, including the cookie given with `--cookie`, and alter the responses.

## Examples

Show which resource each match comes from, and only the match:

```console
$ webgrep -r -H -o 'FLAG{[^}]*}' http://example.com
```

Search for several patterns, from a file or from the standard input:

```console
$ webgrep -r -f patterns.txt http://example.com
$ printf 'password\nsecret\n' | webgrep -r -i -f - http://example.com
```

Search in several pages:

```console
$ webgrep -H keyword http://example.com http://example.com/about
```

Grep a page that requires a session:

```console
$ webgrep -r --cookie 'session=0123456789abcdef' keyword https://example.com/account
```

Look for comments left in the original sources of the scripts:

```console
$ webgrep -r --source-maps -i -E 'todo|fixme|password' https://example.com
```

Quickly search large scripts, without beautifying them:

```console
$ webgrep -R --preprocess no -o 'api_key.\{0,50\}' https://example.com
```

Download once, then search for other patterns:

```console
$ webgrep -r --keep-files keyword http://example.com
$ webgrep --keep-files other http://example.com
```

A URL that is already in the cache is not downloaded again, even with other options. In particular, adding `-r` or `-R` to the second command has no effect. Remove the temporary folder to start over.

See [Resource handlers](../handlers.md) for examples on scripts, style sheets and images.

## Exit code

The exit codes are those of `grep`:

| Code | Meaning                                                                                                |
|------|--------------------------------------------------------------------------------------------------------|
| `0`  | at least one match                                                                                     |
| `1`  | no match                                                                                               |
| `2`  | error, e.g. a bad pattern or a given URL that cannot be retrieved (`0` with `-q` if there is a match) ; with `--include-errors`, an HTTP error page counts as retrieved |

A resource of the page that cannot be retrieved is reported on the standard error but does not change the exit code. This allows, for example:

```console
$ webgrep -q 'Maintenance' https://example.com && echo "The site is down"
```

## Proxy

The proxy settings of the system are used by default (`HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY` environment variables). Set another proxy with `--http-proxy` and `--https-proxy`, for example for looking at the requests in an intercepting proxy, or ignore it with `-d`:

```console
$ webgrep -k --http-proxy http://127.0.0.1:8080 --https-proxy http://127.0.0.1:8080 keyword https://example.com
$ webgrep -d keyword http://intranet.example.com
```

If the proxy cannot be reached, the resource is reported and skipped: WebGrep never falls back to a direct connection. `NO_PROXY` applies to the proxies of the system, not to the ones set with `--http-proxy` and `--https-proxy`.

!!! warning "One proxy per scheme"
    `--http-proxy` only applies to `http://` URLs and `--https-proxy` to `https://` ones. Set both if no request may be sent directly, as a page can refer to resources with either scheme.

## Local files

A local file can be grepped with a `file://` URL and an absolute path:

```console
$ webgrep keyword file:///home/user/page.html
```

The type of a local file comes from its extension (e.g. `.html`, `.js`, `.css` or `.png`), so that the [handlers](../handlers.md) also apply. A file of another type is grepped as is.

This also works for a page saved with its resources. With `-r`, the local files that it refers to are grepped, wherever they are, and `-R` also downloads the remote ones:

```console
$ webgrep -r keyword file:///home/user/saved/page.html
```

A page from a Web site cannot refer to local files.

## Options

```console
$ webgrep --help
usage: webgrep [OPTION]... PATTERN [URL]...

Search for PATTERN in each input URL and its related resources (images, scripts and style sheets).
By default,
 - resources are NOT downloaded
 - response HTTP headers are NOT included in grepping ; use '--include-headers'
 - PATTERN is a basic regular expression (BRE) ; use '-E' for extended (ERE)
Important note: webgrep does not handle recursion (in other words, it does not spider additional web pages).
Examples:
  webgrep example http://www.example.com     # will only grep on HTML code
  webgrep -r example http://www.example.com  # will only grep on LOCAL images, ...
  webgrep -R example http://www.example.com  # will only grep on ALL images, ...

Regexp selection and interpretation:
  -e REGEXP, --regexp REGEXP
                        use PATTERN for matching
  -f FILE, --file FILE  obtain PATTERN from FILE
  -E, --extended-regexp
                        PATTERN is an extended regular expression (ERE)
  -F, --fixed-strings   PATTERN is a set of newline-separated fixed strings
  -G, --basic-regexp    PATTERN is a basic regular expression (BRE)
  -P, --perl-regexp     PATTERN is a Perl regular expression
  -i, --ignore-case     ignore case distinctions
  -w, --word-regexp     force PATTERN to match only whole words
  -x, --line-regexp     force PATTERN to match only whole lines
  -z, --null-data       a data line ends in 0 byte, not newline

Miscellaneous:
  -s, --no-messages     suppress error messages
  -v, --invert-match    select non-matching lines
  -V, --version         print version information and exit
  --help                display this help and exit
  --verbose             verbose mode
  --keep-files          keep temporary files in the temporary directory
  --temp-dir TMP        define the temporary directory (default: a new private one)

Output control:
  -m NUM, --max-count NUM
                        stop after NUM matches
  -b, --byte-offset     print the byte offset with output lines
  -n, --line-number     print line number with output lines
  --line-buffered       flush output on every line
  -H, --with-filename   print the file name for each match
  -h, --no-filename     suppress the file name prefix on output
  --label LABEL         use LABEL as the standard input filename prefix
  -o, --only-matching   show only the part of a line matching PATTERN
  -q, --quiet, --silent
                        suppress all normal output
  --binary-files TYPE   assume that binary files are TYPE;
                        TYPE is 'binary', 'text', or 'without-match'
  -a, --text            equivalent to --binary-files=text
  -I                    equivalent to --binary-files=without-match
  -L, --files-without-match
                        print only names of FILEs containing no match
  -l, --files-with-matches
                        print only names of FILEs containing matches
  -c, --count           print only a count of matching lines per FILE
  --color WHEN, --colour WHEN
                        color the matches ;
                        WHEN is 'always', 'never', or 'auto' (default, only on a terminal)
  -T, --initial-tab     make tabs line up (if needed)
  -Z, --null            print 0 byte after FILE name

Context control:
  -B NUM, --before-context NUM
                        print NUM lines of leading context
  -A NUM, --after-context NUM
                        print NUM lines of trailing context
  -C NUM, --context NUM
                        print NUM lines of output context

Web options:
  -r, --local-resources
                        also grep local resources (same-origin)
  -R, --all-resources   also grep all resources (even non-same-origin)
  --preprocess WHEN     grep the scripts and style sheets once made readable ('yes', default),
                        as downloaded ('no', faster) or in both forms ('both')
  --source-maps         also grep the original sources given by the source maps of scripts and style sheets
  --include-headers     also grep HTTP headers
  --include-errors      also grep the content of HTTP error pages (e.g. 404)
  --cookie COOKIE       use a session cookie in the HTTP headers (same-origin only)
  --referer REFERER     provide the referer in the HTTP headers
  -k, --insecure        do not verify TLS certificates
  --timeout SECONDS     give up when a server does not respond for this time (default: 30)
  --handler-time SECONDS
                        stop a handler (e.g. OCR) on a resource after this time (default: 60)
  --max-time SECONDS    give up on a resource not downloaded after this time (default: 300)
  --max-size MB         give up on a resource larger than this size (default: 100)
  --jobs NUM            number of parallel downloads (default: 4)

Proxy settings (by default, system proxy settings are used):
  -d, --disable-proxy   manually disable proxy
  --http-proxy HTTP     manually set the HTTP proxy
  --https-proxy HTTPS   manually set the HTTPS proxy

Please report bugs on GitHub: https://github.com/dhondta/webgrep/issues/new
```
