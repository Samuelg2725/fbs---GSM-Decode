#!/usr/bin/env python3
"""Check that the libraries only depend downwards, so each one can be lifted into another project with just the
libraries below it (docs/LIBRARIES.md).

    python3 tools/check_layers.py        prints every import that goes the wrong way; exit 1 if any

Layers (a package may import its own layer's package, and any lower layer):
    0  core                                   shared helpers, frequency tables, file formats
    1  sdr, gps, modems                       hardware: radios, GPS, modems
    2  lte, gsm                               4G (also the shared recording / gain / srsRAN helpers), 2G
    3  nr, umts, wifi                         5G, 3G, Wi-Fi
    4  df                                     direction finding
    5  dashboard, pi, tools, tests            applications: may use everything

Every import in the file counts, including the ones inside functions."""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LAYER = {"core": 0, "sdr": 1, "gps": 1, "modems": 1, "lte": 2, "gsm": 2, "nr": 3, "umts": 3, "wifi": 3, "df": 4,
         "dashboard": 5, "pi": 5, "tools": 5, "tests": 5}

# Programs that live in a library folder but combine it with a higher layer on purpose: file -> allowed packages.
PROGRAMS = {
    "nr/track.py": {"df"},                    # 5G tracking with a bearing per beam
}


def imports(path):
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield node.lineno, a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.lineno, node.module.split(".")[0]


def check(root=ROOT):
    bad = []
    for pkg, layer in LAYER.items():
        if layer >= 5:
            continue
        for dirpath, _dirs, files in os.walk(os.path.join(root, pkg)):
            if "fake_soapy" in dirpath:
                continue
            for f in files:
                if not f.endswith(".py"):
                    continue
                path = os.path.join(dirpath, f)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                ok_extra = PROGRAMS.get(rel, set())
                for line, mod in imports(path):
                    if mod in LAYER and mod != pkg and (LAYER[mod] >= layer and mod not in ok_extra):
                        bad.append("%s:%d imports %s (layer %d) from layer %d" % (rel, line, mod, LAYER[mod],
                                                                                   layer))
    return bad


def main():
    bad = check()
    for b in bad:
        print("  " + b)
    print("layer check %s (%d wrong-way imports)" % ("passed" if not bad else "FAILED", len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
