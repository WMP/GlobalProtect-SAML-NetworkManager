#!/usr/bin/env python3
"""Load check of the installed Plasma connection editor plugin.

    gui_smoke_plasma.py --plugin <plasmanetworkmanagement_gpclientui.so> --name-file <...name>

Run by .github/scripts/gui-smoke.sh. The plugin must have no missing library
(ldd), carry the metadata of our service and load with QPluginLoader (PyQt5 for
a qt5 plugin, PyQt6 for qt6; a missing PyQt fails the check). PyQt5 cannot read
the metadata of a loaded plugin: the JSON file next to the plugin is checked
then. There is no screenshot: showing the editor needs a C++ harness against
plasma-nm. Exit status: 0 = fine, 1 = a check
failed, 2 = bad arguments. The decisions are in gui_smoke_lib.py.
"""

import argparse
import glob
import importlib
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gui_smoke_lib as lib  # noqa: E402


def fail(message):
    print(f"FAIL: {message}", file=sys.stderr)
    sys.exit(1)


def import_qt_core(major):
    module_name = f"PyQt{major}.QtCore"
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name != module_name:
            raise

    package = importlib.import_module(f"PyQt{major}")
    # Neon publishes QtCore with a CPython+abi3 suffix Python does not recognize.
    extensions = sorted({
        extension
        for directory in getattr(package, "__path__", ())
        for extension in glob.glob(os.path.join(directory, "QtCore.cpython-*-abi3-*.so"))
    })
    if len(extensions) != 1:
        raise ModuleNotFoundError(f"No module named {module_name}", name=module_name)

    extension = extensions[0]
    loader = importlib.machinery.ExtensionFileLoader(module_name, extension)
    spec = importlib.util.spec_from_file_location(module_name, extension, loader=loader)
    if spec is None or spec.loader is None:
        raise ModuleNotFoundError(f"No module named {module_name}", name=module_name)

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    package.QtCore = module
    return module


def load_with_qt(path, major):
    """Load the plugin with QPluginLoader and return its metadata dict. PyQt5
    has no QPluginLoader.metaData() (it does not wrap QJsonObject): the result
    is None then, the plugin is still loaded. A missing PyQt or a plugin that
    does not load fails."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        core = import_qt_core(major)
    except ImportError as error:
        fail(f"PyQt{major} is not available: {error}")
    loader = core.QPluginLoader(path)
    meta = loader.metaData() if hasattr(loader, "metaData") else None
    if not loader.load():
        fail(f"QPluginLoader cannot load {path}: {loader.errorString()}")
    print(f"OK: QPluginLoader loads {path}")
    return meta


def read_json_metadata(plugin):
    """The JSON file installed next to the plugin, as a dict"""
    json_file = os.path.splitext(plugin)[0] + ".json"
    try:
        with open(json_file, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as error:
        fail(f"{json_file}: {error}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--plugin", required=True)
    parser.add_argument("--name-file", required=True)
    args = parser.parse_args(argv)

    try:
        with open(args.name_file, encoding="utf-8") as handle:
            service = lib.parse_name_file(handle.read())["service"]
    except (OSError, ValueError) as error:
        fail(f"{args.name_file}: {error}")
    if not os.path.isfile(args.plugin):
        fail(f"{args.plugin} does not exist")

    ldd = subprocess.run(["ldd", args.plugin], capture_output=True, text=True)
    problems = lib.ldd_problems(ldd.returncode, ldd.stdout + ldd.stderr)
    if problems:
        fail("; ".join(problems))
    print(f"OK: ldd finds every library of {args.plugin}")

    major = lib.qt_major(args.plugin)
    if major is None:
        fail(f"cannot tell Qt 5 from Qt 6 by the path {args.plugin}")
    meta = load_with_qt(args.plugin, major)
    if meta is None:
        meta = read_json_metadata(args.plugin)
    problems = lib.check_plasma_metadata(meta, service)
    if problems:
        fail("; ".join(problems))
    print(f"OK: Qt{major} plugin metadata matches {service}")


if __name__ == "__main__":
    main()
