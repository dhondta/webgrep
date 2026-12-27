# Extending WebGrep

The handlers are defined in [`src/webgrep/handlers.py`](https://github.com/dhondta/webgrep/blob/main/src/webgrep/handlers.py) and registered at the end of this module. There are two kinds of handlers:

- **Preprocessors**, applied on downloaded resources ; these *replace* the content of the resource.
- **Tools**, applied after the resource is downloaded and processed ; these *derive* new resources.

See [Resource handlers](handlers.md) for what the existing ones do.

-----

## The `Resource` instance

A handler gets a single argument, the `Resource` instance to be handled, with the following attributes:

| Attribute | Description                                                                                             |
|-----------|---------------------------------------------------------------------------------------------------------|
| `content` | content, as UTF-8 bytes for text resources ; **empty for images and PDF**, whose content is only in the file |
| `type`    | `page`, `image`, `script`, `style`, `pdf` or `sourcemap`                                                |
| `url`     | URL of the resource                                                                                     |
| `rel_fn`  | file name, relative to the temporary folder ; this is what `-H` displays                                |
| `abs_fn`  | path to the file ; **not written yet** when the preprocessors run                                       |
| `soup`    | parsed page ([`BeautifulSoup`](https://www.crummy.com/software/BeautifulSoup/bs4/doc/)), for pages only |

It returns the new content, as bytes or text, or `None` if it does not apply: a preprocessor then keeps the content unchanged and a tool derives an empty resource. If it raises an exception, the error is reported and the result is the same as with `None`.

The following helpers are available in this module:

- `b(content)` and `s(content)`: conversion to bytes and to text (UTF-8).
- `get_cmd("tool")`: handler that runs `tool FILE` in the temporary folder and returns its standard output. For other arguments, write a function that calls `run_tool`, like `steghide` and `tesseract`.
- `run_tool("tool", "argument", ...)`: runs a tool in the temporary folder and returns its result, with the `stdout`, `stderr` and `returncode` attributes. The tool is killed when the time limit of the handler (`--handler-time`) is reached.

-----

## Adding preprocessors

The preprocessors are defined in constants (always named in uppercase), according to the following convention:

```
[RESOURCE TYPE]_PREPROCESSORS
```

The related constant is a dictionary with the following structure:

- **Key** = Preprocessor name
- **Value** = tuple(*type*, *triggering function*, *unavailability error message*)

The following types are valid:

- `binary`: the binary is searched in the `PATH` ; if it does not exist, the *unavailability error message* is displayed.
- `function`: no check ; the function is to be embedded in WebGrep's code (as no check is performed, the *unavailability error message* can simply be `None`).
- `module`: an import is performed to check for its existence ; if it fails, the *unavailability error message* is displayed.

The *triggering function* has to take a `Resource` instance in input and to return a resource content (NOT the `Resource` instance !). This overwrites the content of the base resource, but this design is made to comply with this of the tools (see next section).

!!! note "Example: JSBeautifier"
    This applies to scripts ; we are therefore working on the `SCRIPT_PREPROCESSORS` and the key for the dictionary is `jsbeautifier`.

    [`jsbeautifier`](https://pypi.org/project/jsbeautifier/) is a Python module that *beautifies, unpacks or deobfuscates JavaScript*, *handling popular online obfuscators*. This is thus a `module` and the *unavailability error message* can simply be "*Python library required for deobfuscating Javascript ; consider running 'pip install jsbeautifier'*".

    The *triggering function* is then simply a lambda calling `jsbeautifier`. As the content is made of bytes while `jsbeautifier` works on text, it is converted with the `s` (to string) and `b` (to bytes) helpers:

    ```python
    lambda r: b(jsbeautifier.beautify(s(r.content)))
    ```

    The resulting tuple to be set as the value of the `jsbeautifier` key in the `SCRIPT_PREPROCESSORS` dictionary is thus:

    ```python
    ('module', lambda r: b(jsbeautifier.beautify(s(r.content))),
        "Python library required for deobfuscating...")
    ```

-----

## Adding tools

Just like the preprocessors, tools are defined in constants (always named in uppercase), according to the following convention:

```
[RESOURCE TYPE]_TOOLS
```

Once again, just like for the preprocessors, the related constant is a dictionary with the following structure:

- **Key** = Tool name
- **Value** = tuple(*type*, *triggering function*, *unavailability error message*)

The types are exactly the same as for the preprocessors (see before).

The *triggering function* has to take a `Resource` instance in input and to return a resource content (NOT the `Resource` instance !), as this sets the content of the NEW resource created by the tool, named after the base resource with the name of the tool appended.

!!! note "Example: Strings"
    This applies to images ; we are therefore working on the `IMAGE_TOOLS` and the key for the dictionary is `strings` (which is appended to the filename of the resulting resource when written to the temporary folder for grepping).

    The well-known `strings` tool does not need any introduction. This is a `binary` and the *unavailability error message* can simply be "*Binary required for getting strings from downloaded files ; consider running 'sudo apt-get install binutils'*".

    The *triggering function* can be `get_cmd("strings")`, which runs the tool on the resource in a subprocess.

    The resulting tuple to be set as the value of the `strings` key in the `IMAGE_TOOLS` dictionary is thus:

    ```python
    ('binary', get_cmd("strings"),
        "Binary required for getting strings from downloaded files ; ...")
    ```

!!! warning "Running external tools"
    Use `get_cmd` or `run_tool`, never a shell (`shell=True`): the file names are derived from URLs that the Web page controls.

-----

## Complete example

Let us add a tool that decodes the Base64 strings of the scripts, such as:

```js
var t="RkxBR3tiYXNlNjRfc3RyaW5nfQ==";
```

1. Write the handler in `src/webgrep/handlers.py`, among the other functions:

    ```python
    def base64_strings(res):
        """ Decode the Base64 strings of a script. """
        output = []
        for match in re.findall(rb"""["']([A-Za-z0-9+/]{8,}={0,2})["']""", res.content):
            try:
                output.append(base64.b64decode(match, validate=True))
            except ValueError:  # not Base64
                continue
        return b"\n".join(output)
    ```

    Add `import base64` at the top of the module. Inside this function, do not name a variable `b` or `s`, as this would hide the helpers.

2. Register it at the end of the module. There is no tool for scripts yet, hence the constant is to be created. It is found from its name, so nothing else has to be changed:

    ```python
    SCRIPT_TOOLS = {
        "base64": ('function', base64_strings, None),
    }
    ```

3. Try it:

    ```console
    $ webgrep -H FLAG http://localhost:8000/token.js
    localhost:8000/token.js_base64-000.txt:FLAG{base64_string}
    ```

4. Add a test in `tests/test_webgrep.py`. The `web` fixture serves the given responses and `run` returns the exit code and the output:

    ```python
    def test_base64_strings(web, monkeypatch, capsys, tmp_path):
        url = web({"/token.js": ("text/javascript", 'var t="RkxBR3tiYXNlNjRfc3RyaW5nfQ==";')})
        code, out = run(monkeypatch, capsys, tmp_path, "FLAG", url + "/token.js")
        assert code == 0
        assert "FLAG{base64_string}" in out
    ```

5. Add it to the table of [Resource handlers](handlers.md), with an example and, for a `binary`, to the [optional tools](installation.md#optional-tools).
