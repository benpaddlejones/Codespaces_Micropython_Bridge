"""API completeness test: the emulator must cover the documented MicroPython API.

Compares the running emulator against ``api_manifest_<version>.json`` (generated
from the official docs by ``test/tools/gen_api_manifest.py``) and fails when a
documented module, class, function, method or constant is missing.

Every deliberate omission must be listed in ``api_allowlist.json`` with a
reason, so nothing is skipped silently:

* ``out_of_scope_modules``: whole modules the emulator does not target
  (other boards, hardware the emulator cannot model).
* ``gaps``: individual names. A reason starting with ``TODO`` is a known gap
  still to implement; any other reason is a permanent, explained skip.

The allowlist is also checked for stale entries: once something is
implemented its entry must be removed.

Run through the emulator runner so the MicroPython module aliases are active:

    python3 .extension/emulator/mock/runner.py test/test_api_completeness.py

Environment:
    API_REPORT=1   Print every gap as JSON and exit 0 (for triage).
    API_STRICT=1   Also fail while any ``TODO`` entry remains.
"""

import importlib
import inspect
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_MANIFEST = os.path.join(_HERE, "api_manifest_1_29_0.json")
_ALLOWLIST = os.path.join(_HERE, "api_allowlist.json")


def load_json(path):
    """Load a JSON file.

    Args:
        path (str): File to read.

    Returns:
        dict: Parsed contents.
    """
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def import_module(name):
    """Import an emulator module by its documented name.

    Args:
        name (str): Module name as written in the MicroPython docs.

    Returns:
        module | None: The module, or None if it cannot be imported.
    """
    try:
        return importlib.import_module(name)
    except Exception:  # noqa: BLE001 - any import failure is a gap
        return None


def lookup(obj, dotted):
    """Resolve a possibly dotted attribute name on ``obj``.

    Args:
        obj (object): Module or class to start from.
        dotted (str): Name such as ``"mem8"`` or ``"sub.thing"``.

    Returns:
        object | None: The attribute, or None if any step is missing.
    """
    for part in dotted.split("."):
        if not hasattr(obj, part):
            return None
        obj = getattr(obj, part)
    return obj


def has_instance_attribute(cls, name):
    """Whether instances of ``cls`` set attribute ``name`` in ``__init__``.

    Documented attributes such as ``I2CTarget.memaddr`` are assigned on the
    instance, so they are not visible on the class itself.

    Args:
        cls (type): Class to inspect.
        name (str): Attribute name.

    Returns:
        bool: True if a plain-Python ``__init__`` or ``__new__`` references it.
    """
    for hook in ("__init__", "__new__", "init"):
        code = getattr(getattr(cls, hook, None), "__code__", None)
        if code is not None and name in code.co_names:
            return True
    return False


def accepts_keyword(func, name):
    """Whether a callable accepts keyword argument ``name``.

    Args:
        func (callable): Function or method to inspect.
        name (str): Keyword name to look for.

    Returns:
        bool | None: True/False, or None when the signature cannot be read
        (for example built-in functions).
    """
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return None
    if name in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def kwonly_names(signature):
    """Return keyword-only parameter names from a documented signature.

    Args:
        signature (str): Documented signature including parentheses.

    Returns:
        list[str]: Names that follow a bare ``*``.
    """
    sys.path.insert(0, os.path.join(_HERE, "tools"))
    try:
        import gen_api_manifest
    finally:
        sys.path.pop(0)
    return gen_api_manifest.keyword_only_names(signature)


def collect_gaps(manifest, out_of_scope):
    """Find every documented API the emulator does not provide.

    Args:
        manifest (dict): Loaded API manifest.
        out_of_scope (dict): Module name to reason, skipped entirely.

    Returns:
        tuple[list[str], dict]: Sorted gap keys, and statistics with the
        counts ``checked``, ``unverifiable_kwargs`` and ``skipped_modules``.
    """
    gaps = []
    stats = {"checked": 0, "unverifiable_kwargs": 0,
             "skipped_modules": len(out_of_scope)}

    def check_kwargs(key, func, signature):
        """Record keyword-only parameters the callable does not accept."""
        for name in kwonly_names(signature):
            stats["checked"] += 1
            verdict = accepts_keyword(func, name)
            if verdict is None:
                stats["unverifiable_kwargs"] += 1
            elif not verdict:
                gaps.append("{}({})".format(key, name))

    for mod_name, record in manifest["modules"].items():
        if mod_name in out_of_scope:
            continue
        stats["checked"] += 1
        module = import_module(mod_name)
        if module is None:
            gaps.append(mod_name)
            continue
        for name, signature in record["functions"].items():
            stats["checked"] += 1
            func = lookup(module, name)
            key = "{}.{}".format(mod_name, name)
            if func is None:
                gaps.append(key)
            else:
                check_kwargs(key, func, signature)
        for name in record["data"]:
            stats["checked"] += 1
            if lookup(module, name) is None:
                gaps.append("{}.{}".format(mod_name, name))
        for name in record["exceptions"]:
            stats["checked"] += 1
            exc = lookup(module, name)
            if not (inspect.isclass(exc) and issubclass(exc, BaseException)):
                gaps.append("{}.{}".format(mod_name, name))
        for cname, crec in record["classes"].items():
            stats["checked"] += 1
            cls = getattr(module, cname, None)
            ckey = "{}.{}".format(mod_name, cname)
            if callable(cls) and not inspect.isclass(cls):
                # Documented as a class but provided as a factory function
                # (e.g. hashlib.md5): the class exists for scripts; its
                # methods cannot be checked without constructing it.
                stats["factory_classes"] = stats.get("factory_classes", 0) + 1
                continue
            if not inspect.isclass(cls):
                gaps.append(ckey)
                continue
            for mname, signature in crec["methods"].items():
                stats["checked"] += 1
                member = getattr(cls, mname, None)
                if member is None:
                    gaps.append("{}.{}".format(ckey, mname))
                else:
                    check_kwargs("{}.{}".format(ckey, mname), member, signature)
            for aname in crec["attributes"]:
                stats["checked"] += 1
                if not (hasattr(cls, aname) or has_instance_attribute(cls, aname)):
                    gaps.append("{}.{}".format(ckey, aname))
    return sorted(set(gaps)), stats


def main():
    """Run the completeness check and report the result.

    Returns:
        int: 0 on success, 1 if any gap is unexplained or any allowlist entry
        is stale (or, with ``API_STRICT=1``, any ``TODO`` remains).
    """
    manifest = load_json(_MANIFEST)
    allow = load_json(_ALLOWLIST) if os.path.exists(_ALLOWLIST) else {}
    out_of_scope = allow.get("out_of_scope_modules", {})
    explained = allow.get("gaps", {})

    gaps, stats = collect_gaps(manifest, out_of_scope)
    if os.environ.get("API_REPORT"):
        print(json.dumps(gaps, indent=1))
        return 0

    gap_set = set(gaps)
    unexplained = [g for g in gaps if g not in explained]
    stale = [k for k in explained if k not in gap_set]
    stale_scope = [m for m in out_of_scope if m not in manifest["modules"]]
    todo = [k for k, why in explained.items() if k in gap_set and why.startswith("TODO")]

    print("MicroPython v{} API completeness".format(manifest["micropython_version"]))
    print("  checked entries        : {}".format(stats["checked"]))
    print("  out-of-scope modules   : {}".format(stats["skipped_modules"]))
    print("  explained skips        : {}".format(len(gap_set) - len(unexplained) - len(todo)))
    print("  TODO (known gaps)      : {}".format(len(todo)))
    print("  unverifiable kw params : {}".format(stats["unverifiable_kwargs"]))
    print("  factory-function classes: {} (class names only)".format(
        stats.get("factory_classes", 0)))

    failed = False
    if unexplained:
        failed = True
        print("\nMISSING from the emulator and not in api_allowlist.json:")
        for key in unexplained:
            print("  - " + key)
    if stale:
        failed = True
        print("\nStale api_allowlist.json entries (now implemented, remove them):")
        for key in stale:
            print("  - " + key)
    if stale_scope:
        failed = True
        print("\nout_of_scope_modules not in the manifest (remove them):")
        for key in stale_scope:
            print("  - " + key)
    if os.environ.get("API_STRICT") and todo:
        failed = True
        print("\nAPI_STRICT: TODO gaps remain:")
        for key in todo:
            print("  - {}  ({})".format(key, explained[key]))
    print("\nRESULT: " + ("FAILED" if failed else "OK"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
