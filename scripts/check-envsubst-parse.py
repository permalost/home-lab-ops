#!/usr/bin/env python3
"""Fail if a manifest carries a ${...} token drone/envsubst cannot parse.

kustomize-controller runs drone/envsubst over every resource under a
Kustomization with postBuild.substitute/substituteFrom — including ConfigMap
and Secret data. A ${...} whose first inner char is not letter/digit/_/#
(drone/envsubst parse.go:102, acceptIdent) fails the whole build with
"unable to parse variable name". GNU gettext envsubst silently drops those
instead, so local envsubst never surfaces this (LES-0007). Bare $ followed by
a non-name char is literal text to drone/envsubst (only ${ starts a parse).

Usage: check-envsubst-parse.py FILE [FILE ...]
Exits 1 printing the offending token and file on any hit.
"""
import re
import sys

# ${...} whose first char is not nameable — the exact drone/envsubst error.
BAD = re.compile(r"\$\{([^}]*)\}")

# GitHub Actions ${{ expr }} — parsed by Actions, never by envsubst. `${`
# followed by `{` is also literal text to drone/envsubst (scanLbrack requires
# exactly one `{`), so both the nested and single-brace forms are skipped.
ACTIONS = re.compile(r"\$\{\{")


def scan(path: str) -> int:
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    rc = 0
    for lineno, line in enumerate(lines, 1):
        # Skip comments and doc text — only values envsubst actually rewrites.
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        line = ACTIONS.sub("", line)
        for m in BAD.finditer(line):
            inner = m.group(1)
            if not inner or not (inner[0].isalnum() or inner[0] in "_#"):
                print(f"{path}:{lineno}: envsubst-unparseable ${{{inner[:40]}}}")
                rc = 1
    return rc


def main() -> int:
    return max((scan(p) for p in sys.argv[1:] if not p.endswith(".sops.yaml")), default=0)


if __name__ == "__main__":
    sys.exit(main())
