# How it works

## Overall design

WebGrep processes the input resource by resource, meaning that it first greps the Web page, then downloads and greps resource by resource, so that it behaves just like the normal `grep` tool. For this purpose, files are downloaded and saved to a temporary folder (a new private one by default, see `--temp-dir`).

In terms of a class diagram, it gives a `Resource` class that recursively composes other instances, as depicted in the following figure:

![Resource class](img/webgrep-resource.png)

-----

## Understanding the workflow

When entering the workflow, WebGrep creates a new `Resource` instance with the input URL. Note that this URL can be this of a Web page, an image or whatever.

This then implies two processes:

1. **Create**: Creating and grepping the resource.

    ![Create process](img/webgrep-create.png)

2. **Handle**: Handling the content of the resource instance, that is, deriving new resources from raw data inside the content and parsing it for links to other resources.

    ![Handle process](img/webgrep-handle.png)

Thanks to the first process, **Create**, the resource is downloaded or loaded from cache, preprocessed and then grepped before giving the hand to the second process. In the *Create* process, *Preprocessors* are functions that transform the content of the resource before it is grepped. It makes the grepping process more consistent as, for example, if an obfuscated minified JavaScript is grepped on a given keyword, it is less likely to find matches or, if so, due to the minification, it returns the entire script.

A resource that is used several times in a page is only processed once. While one is handled, the next ones are downloaded in the background (see `--jobs`), but the output always follows the order of the page.

Thanks to the second process, **Handle**, the recursion is achieved as, after having been grepped, the content of the resource is parsed for discovering new resources and handling them one at a time.

-----

## Resource handlers

In the *Create* process, **preprocessors** replace the content of a resource. In the *Handle* process, **tools** derive new resources from it. See [Resource handlers](handlers.md) for the available ones, with examples, and [Extending WebGrep](extending.md) for adding some.

-----

## Same origin

With `-r`, only the resources of the same origin as the page are downloaded: the scheme, the host and the port must all be the same. For example, for `https://example.com`:

| Resource                           | With `-r` | With `-R` |
|------------------------------------|-----------|-----------|
| `https://example.com/img/logo.png` | yes       | yes       |
| `http://example.com/logo.png`      | no        | yes       |
| `https://static.example.com/a.js`  | no        | yes       |
| `https://example.com:8443/a.js`    | no        | yes       |
| `data:image/png;base64,...`        | yes       | yes       |

If the page redirects to another site, this other site is the origin. The cookie given with `--cookie` is more restricted: it is only sent to the origin of the URL given in the command line, also with `-R`.

-----

## Grepping

Text resources are converted to UTF-8 when they are downloaded, so that a pattern matches whatever the original charset. The charset comes from the byte order mark, the `Content-Type` header, then the resource itself (`<meta>` tag or `@charset` rule). Without a valid one, UTF-8 is tried first. Images and other binary files are kept as is.

Each resource is grepped by running `grep` with the options given to `webgrep`, in the temporary folder. The pattern and the file name are passed to `grep` as separate arguments, never through a shell: the file names are derived from URLs that the Web page controls.

The errors of `grep` go to the standard error, only once, as a bad pattern gives the same error for each resource.
