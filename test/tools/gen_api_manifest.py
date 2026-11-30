"""Generate the MicroPython API manifest from the official docs source.

The manifest is the source of truth for ``test/test_api_completeness.py``: every
module, class, function, method and constant the MicroPython documentation
lists for a release. It is produced from ``docs/library/*.rst`` at a release
tag, so updating the emulator to a new release is:

    python3 test/tools/gen_api_manifest.py 1.30.0
    python3 .extension/emulator/mock/runner.py test/test_api_completeness.py

The downloaded files are untrusted text: they are only parsed with regular
expressions, never executed.

Usage:
    python3 test/tools/gen_api_manifest.py <version> [--rst-dir DIR]

With ``--rst-dir`` the ``.rst`` files are read from DIR instead of GitHub
(useful offline).
"""

import json
import os
import re
import sys

TREE_URL = "https://api.github.com/repos/micropython/micropython/git/trees/v{v}?recursive=1"
RAW_URL = "https://raw.githubusercontent.com/micropython/micropython/v{v}/{path}"

# ".. method:: Pin.value([x])" -> kind="method", rest="Pin.value([x])".
_DIRECTIVE = re.compile(
    r"^\s*\.\. (module|currentmodule|class|method|classmethod|staticmethod|"
    r"function|data|attribute|exception|decorator)::\s*(.+?)\s*$"
)
_PLATFORM = re.compile(r"^\s+:platform:\s*(.+?)\s*$")
_NAME = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*)\s*(\(.*\))?\s*$")


# Words the docs use as pseudo-headings via ``.. data::`` (e.g. in espnow.rst);
# they are formatting, not API.
_NOISE = {"Arguments", "Returns", "Raises", "Options", "etc.", "etc"}


def expand_line(line):
    """Expand a comma-list ``data``/``attribute`` directive into single ones.

    The docs write ``.. data:: EEXIST, EAGAIN, etc.`` to document a family of
    constants; each listed name becomes its own directive. Pseudo-headings
    such as ``Arguments`` are dropped.

    Args:
        line (str): One line of ``.rst`` source.

    Returns:
        list[str]: The original line, several expanded lines, or [] to drop it.
    """
    match = _DIRECTIVE.match(line)
    if not match or match.group(1) not in ("data", "attribute"):
        return [line]
    kind = match.group(1)
    names = [n.strip() for n in match.group(2).split(",")]
    kept = [
        n for n in names
        if n not in _NOISE and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", n)
    ]
    if len(names) == 1 and len(kept) == 1:
        return [line]
    return [".. {}:: {}".format(kind, n) for n in kept]


_CONTINUATION = re.compile(r"^\s+([A-Za-z_][A-Za-z0-9_.]*(?:\(.*\))?)\s*$")


def expand_lines(raw_lines):
    """Pre-process ``.rst`` lines so every documented name is its own directive.

    Handles two layouts the docs use for several names in one directive:
    comma lists (``.. data:: EEXIST, EAGAIN``) and continuation lines::

        .. data:: PIO.JOIN_NONE
                  PIO.JOIN_TX

    Continuation lines are the indented name-only lines that follow the
    directive with no blank line in between.

    Args:
        raw_lines (list[str]): Lines of one ``.rst`` file.

    Returns:
        list[str]: Lines with one directive per documented name.
    """
    out = []
    index = 0
    while index < len(raw_lines):
        line = raw_lines[index]
        index += 1
        match = _DIRECTIVE.match(line)
        if not match or match.group(1) in ("module", "currentmodule", "class", "exception"):
            out.extend(expand_line(line))
            continue
        kind = match.group(1)
        out.extend(expand_line(line))
        while index < len(raw_lines):
            follow = _CONTINUATION.match(raw_lines[index])
            if not follow or raw_lines[index].lstrip().startswith(("..", ":")):
                break
            out.extend(expand_line(".. {}:: {}".format(kind, follow.group(1))))
            index += 1
    return out


def split_params(signature):
    """Split a documented signature into parameter strings.

    Brackets that mark optional parameters (``[x]``) are removed and only
    top-level commas split, so defaults such as ``(A | B)`` stay intact.

    Args:
        signature (str): Text between the outer parentheses, e.g.
            ``"mode=-1, pull=-1, *, value=None"``.

    Returns:
        list[str]: One entry per parameter, in order, with ``*``/``/`` kept.
    """
    text = signature.replace("[", "").replace("]", "")
    params, depth, current = [], 0, ""
    for char in text:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            params.append(current.strip())
            current = ""
        else:
            current += char
    if current.strip():
        params.append(current.strip())
    return [p for p in params if p]


def keyword_only_names(signature):
    """Return the names of keyword-only parameters in a documented signature.

    Args:
        signature (str): Signature including parentheses, or "" for none.

    Returns:
        list[str]: Parameter names that follow a bare ``*`` (or ``*args``).
    """
    if not signature or not signature.startswith("("):
        return []
    inner = signature[1:signature.rfind(")")]
    names, after_star = [], False
    for param in split_params(inner):
        if param == "*" or (param.startswith("*") and not param.startswith("**")):
            after_star = True
            continue
        if param.startswith("**") or param in ("/", "..."):
            continue
        if after_star:
            match = re.match(r"[A-Za-z_][A-Za-z0-9_]*", param)
            if match:
                names.append(match.group(0))
    return names


def parse_rst(text, module_hint=None):
    """Extract documented API entries from one ``.rst`` file.

    Args:
        text (str): File contents.
        module_hint (str | None): Module to use before any ``module`` or
            ``currentmodule`` directive appears.

    Returns:
        dict: ``{module: {"platform": str, "functions": {name: sig},
        "data": [names], "exceptions": [names], "classes": {cls: {...}}}}``.
    """
    modules = {}
    module = module_hint
    last_class = None

    def mod():
        """Return (creating if needed) the record for the current module."""
        return modules.setdefault(module, {
            "platform": "", "functions": {}, "data": [], "exceptions": [],
            "classes": {},
        })

    def cls(name):
        """Return (creating if needed) the record for class ``name``."""
        return mod()["classes"].setdefault(name, {
            "signature": "", "methods": {}, "attributes": [],
        })

    lines = expand_lines(text.splitlines())
    for index, line in enumerate(lines):
        match = _DIRECTIVE.match(line)
        if not match:
            continue
        kind, rest = match.groups()
        if kind in ("module", "currentmodule"):
            module = rest.split()[0]
            mod()
            if kind == "module":
                for follow in lines[index + 1:index + 6]:
                    platform = _PLATFORM.match(follow)
                    if platform:
                        modules[module]["platform"] = platform.group(1)
            continue
        if module is None:
            continue
        parsed = _NAME.match(rest)
        if not parsed:
            continue
        dotted, signature = parsed.group(1), parsed.group(2) or ""
        parts = dotted.split(".")
        # Drop a leading module qualifier ("machine.reset" -> "reset") but keep
        # a bare name that merely equals the module ("array" in module array).
        if len(parts) > 1 and (parts[0] == module.split(".")[-1] or parts[0] == module):
            parts = parts[1:]
        if kind == "class":
            last_class = parts[-1]
            cls(last_class)["signature"] = signature
        elif kind in ("method", "classmethod", "staticmethod"):
            owner = parts[-2] if len(parts) > 1 else last_class
            if owner:
                cls(owner)["methods"][parts[-1]] = signature
        elif kind == "function":
            if len(parts) > 1 and parts[-2] in mod()["classes"]:
                cls(parts[-2])["methods"][parts[-1]] = signature
            elif len(parts) > 1:
                # Dotted into an object we do not model (e.g. a submodule).
                mod()["functions"][".".join(parts)] = signature
            else:
                mod()["functions"][parts[0]] = signature
        elif kind in ("data", "attribute"):
            if len(parts) > 1 and parts[-2] in mod()["classes"]:
                owner_attrs = cls(parts[-2])["attributes"]
                if parts[-1] not in owner_attrs:
                    owner_attrs.append(parts[-1])
            elif kind == "attribute" and last_class and len(parts) == 1:
                if parts[0] not in cls(last_class)["attributes"]:
                    cls(last_class)["attributes"].append(parts[0])
            elif parts[0] not in mod()["data"]:
                mod()["data"].append(".".join(parts))
        elif kind == "exception":
            if parts[-1] not in mod()["exceptions"]:
                mod()["exceptions"].append(parts[-1])
    return modules


def merge(into, extra):
    """Merge the parse result of one file into the combined manifest.

    Args:
        into (dict): Combined ``{module: record}`` mapping (mutated).
        extra (dict): Result of :func:`parse_rst` for one file.
    """
    for name, record in extra.items():
        target = into.setdefault(name, {
            "platform": "", "functions": {}, "data": [], "exceptions": [],
            "classes": {},
        })
        target["platform"] = target["platform"] or record["platform"]
        target["functions"].update(record["functions"])
        for item in record["data"]:
            if item not in target["data"]:
                target["data"].append(item)
        for item in record["exceptions"]:
            if item not in target["exceptions"]:
                target["exceptions"].append(item)
        for cname, crec in record["classes"].items():
            dest = target["classes"].setdefault(cname, {
                "signature": "", "methods": {}, "attributes": [],
            })
            dest["signature"] = dest["signature"] or crec["signature"]
            dest["methods"].update(crec["methods"])
            for attr in crec["attributes"]:
                if attr not in dest["attributes"]:
                    dest["attributes"].append(attr)


def fetch_rst(version):
    """Download every ``docs/library/*.rst`` for a release tag.

    Args:
        version (str): MicroPython version without the ``v`` (e.g. ``"1.29.0"``).

    Returns:
        dict[str, str]: Mapping of file name to text.
    """
    import urllib.request  # lazy: unavailable under the emulator's mock io

    with urllib.request.urlopen(TREE_URL.format(v=version), timeout=60) as resp:
        tree = json.load(resp)
    paths = [
        e["path"] for e in tree["tree"]
        if e["path"].startswith("docs/library/") and e["path"].endswith(".rst")
    ]
    files = {}
    for path in paths:
        url = RAW_URL.format(v=version, path=path)
        with urllib.request.urlopen(url, timeout=60) as resp:
            files[os.path.basename(path)] = resp.read().decode("utf-8")
    return files


def read_rst_dir(directory):
    """Read ``*.rst`` files from a local directory.

    Args:
        directory (str): Directory containing downloaded ``.rst`` files.

    Returns:
        dict[str, str]: Mapping of file name to text.
    """
    files = {}
    for name in sorted(os.listdir(directory)):
        if name.endswith(".rst"):
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                files[name] = handle.read()
    return files


def build_manifest(version, files):
    """Build the manifest dictionary from raw ``.rst`` text.

    Args:
        version (str): Release version recorded in the manifest.
        files (dict[str, str]): File name to ``.rst`` text.

    Returns:
        dict: The manifest, with keys sorted for stable diffs.
    """
    combined = {}
    for name, text in sorted(files.items()):
        if name == "index.rst":
            continue
        stem = name[:-4]
        hint = stem.split(".")[0] if "." not in stem or stem.count(".") == 1 else None
        merge(combined, parse_rst(text, module_hint=hint))
    modules = {}
    for name in sorted(combined):
        record = combined[name]
        if not (record["functions"] or record["data"] or record["exceptions"]
                or record["classes"]):
            continue
        record["data"] = sorted(record["data"])
        record["exceptions"] = sorted(record["exceptions"])
        record["functions"] = dict(sorted(record["functions"].items()))
        for crec in record["classes"].values():
            crec["methods"] = dict(sorted(crec["methods"].items()))
            crec["attributes"] = sorted(crec["attributes"])
        record["classes"] = dict(sorted(record["classes"].items()))
        modules[name] = record
    return {
        "micropython_version": version,
        "source": "docs/library/*.rst at tag v{}".format(version),
        "modules": modules,
    }


def main(argv):
    """Command-line entry point.

    Args:
        argv (list[str]): ``[version]`` or ``[version, "--rst-dir", DIR]``.

    Returns:
        int: Process exit code.
    """
    if not argv:
        print(__doc__)
        return 2
    version = argv[0].lstrip("v")
    if len(argv) >= 3 and argv[1] == "--rst-dir":
        files = read_rst_dir(argv[2])
    else:
        files = fetch_rst(version)
    manifest = build_manifest(version, files)
    out = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "api_manifest_{}.json".format(version.replace(".", "_")),
    )
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=1, sort_keys=False)
        handle.write("\n")
    total = sum(
        len(m["functions"]) + len(m["data"]) + len(m["exceptions"])
        + sum(1 + len(c["methods"]) + len(c["attributes"]) for c in m["classes"].values())
        for m in manifest["modules"].values()
    )
    print("Wrote {} ({} modules, {} entries)".format(
        out, len(manifest["modules"]), total))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
