# SPDX-FileCopyrightText: 2026 Genesis Cortex Contributors
# SPDX-License-Identifier: MIT
"""Check a Git index or an extracted release directory for publication hazards."""

import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


MAX_BYTES = 8 * 1024 * 1024
PUBLIC_DOT_FILES = {
    ".dockerignore", ".editorconfig", ".gitattributes", ".gitignore", ".gitlab-ci.yml",
    ".pre-commit-config.yaml", ".python-version", ".readthedocs.yaml",
}
PRIVATE_PATH = re.compile(
    r"(?:^|/)(?:\.env(?:rc)?(?:[._-][^/]*)?|private|secrets?|vault|sessions?|traces?"
    r"|(?:real|raw|live|personal)[-_](?:data|notes|records)"
    r"|(?:auth|credentials?|private|secrets?|vault|traces?|history|transcripts?|sessions?"
    r"|(?:real|raw|live|personal)[-_](?:data|notes|records))"
    r"[-_.][^/]+)(?:/|$)", re.IGNORECASE,
)
ARTIFACT = re.compile(
    r"(?:^|/)(?:__pycache__|\.venv|venv|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.tox|\.nox"
    r"|\.coverage(?:\..+)?|htmlcov|coverage\.xml|\.ds_store|node_modules|build|dist|[^/]+\.egg-info)"
    r"(?:/|$)|\.(?:py[co]|log|whl|sqlite3?|db|gguf|safetensors|pkl|pickle|zip|tar|gz|7z"
    r"|pem|key|p12|pfx|so|dll|exe|dylib)$", re.IGNORECASE,
)
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
HOME_PATH = re.compile(
    r"""(?<![\w./-])/(?:home|users|root)/[^/\s"'<>]+"""
    r"""|(?<!\w)[a-z]:[\\/]+users[\\/]+[^\\/\s"'<>]+""", re.IGNORECASE,
)
EMAIL = re.compile(r"(?<![\w.+-])[a-z0-9_+.!%-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,63}(?![\w-])", re.I)
CREDENTIAL = re.compile(
    r"-{5}BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-{5}"
    r"|(?<![\w-])(?:sk-[\w-]{20,}|gh[pousr]_[a-z0-9]{24,}|github_pat_[a-z0-9_]{24,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[a-z0-9_-]{35}|xox[baprs]-[a-z0-9-]{16,})(?![\w-])"
    r"|(?<!\w)(?:bearer|basic)[ \t]+[a-z0-9._~+/-]{20,}={0,2}"
    r"|(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://[^:/@\s]+:[^/@\s]+@", re.IGNORECASE,
)
SECRET_ASSIGNMENT = re.compile(
    r"""(?<![\w-])(?:[\w-]+[_-])?(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret"""
    r"""|secret[_-]?key|refresh[_-]?token|password|passwd)["']?[ \t]*[:=][ \t]*"""
    r"""(?:"([^"\r\n]{8,})"|'([^'\r\n]{8,})'|([a-z0-9][a-z0-9_./+~!-]{7,})(?=[ \t]*(?:$|[,}\r\n#])))""",
    re.IGNORECASE | re.MULTILINE,
)
PLACEHOLDER = re.compile(
    r"(?:example|placeholder|redacted|changeme|dummy|your|insert|replace)(?:[-_][a-z0-9_-]+)?"
    r"|\$(?:[a-z_]\w*|\{[a-z_]\w*\})|<[a-z][a-z0-9_ -]+>",
    re.IGNORECASE,
)
HEX_OBJECT = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def text_issue(text):
    if CREDENTIAL.search(text) or any(
        not PLACEHOLDER.fullmatch(next(value for value in match.groups() if value is not None))
        for match in SECRET_ASSIGNMENT.finditer(text)
    ):
        return "possible credential"
    if HOME_PATH.search(text):
        return "absolute user path"
    if EMAIL.search(text):
        return "email address"
    return None


def path_issue(path):
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return "unsafe path"
    parts = path.split("/")
    if (CONTROL.search(path) or "\\" in path
            or any(part in {"", ".", ".."} for part in parts)):
        return "unsafe path"
    if issue := text_issue(path):
        return issue
    if PRIVATE_PATH.search(path):
        return "private data path"
    if ARTIFACT.search(path):
        return "generated artifact or binary path"
    if any(part.startswith(".") and part != ".github"
           and (number != len(parts) - 1 or part not in PUBLIC_DOT_FILES)
           for number, part in enumerate(parts)):
        return "unapproved dot path"
    return None


def git(root, *arguments):
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
                       GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", *arguments], cwd=root, env=environment,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
    ).stdout


def index_entries(root):
    if git(root, "rev-parse", "--show-prefix") != b"\n":
        raise ValueError("Git root does not match the selected root")
    raw = git(root, "ls-files", "--stage", "-z")
    if raw and not raw.endswith(b"\0"):
        raise ValueError("Invalid git index listing")
    for entry in raw.split(b"\0")[:-1]:
        metadata, separator, name = entry.partition(b"\t")
        mode, object_id, stage = metadata.split()
        if not separator or not HEX_OBJECT.fullmatch(object_id):
            raise ValueError("Invalid git index entry")
        try:
            path = name.decode("utf-8")
        except UnicodeDecodeError:
            yield "", "unsafe path", None
            continue
        if stage != b"0":
            yield path, "unmerged index entry", None
        elif mode == b"120000":
            yield path, "symbolic link", None
        elif mode not in {b"100644", b"100755"}:
            yield path, "unsupported index entry", None
        else:
            yield path, None, object_id.decode("ascii")


def directory_entries(root):
    directories = [root]
    while directories:
        directory = directories.pop()
        for entry in sorted(directory.iterdir()):
            name = entry.relative_to(root).as_posix()
            mode = entry.lstat().st_mode
            if stat.S_ISLNK(mode):
                yield name, "symbolic link", None
            elif issue := path_issue(name):
                yield name, issue, None
            elif stat.S_ISDIR(mode):
                directories.append(entry)
            elif stat.S_ISREG(mode):
                yield name, None, entry
            else:
                yield name, "unsupported filesystem entry", None


def read_entry(root, source, indexed):
    if indexed:
        size = int(git(root, "cat-file", "-s", source))
        return None if size > MAX_BYTES else git(root, "cat-file", "blob", source)
    with source.open("rb") as stream:
        return stream.read(MAX_BYTES + 1)


def content_issue(raw):
    if raw is None or len(raw) > MAX_BYTES:
        return "file exceeds scan size limit"
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "binary or non-UTF-8 file"
    return "binary or non-UTF-8 file" if CONTROL.search(text) else text_issue(text)


def scan(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid repository root")
    marker = root / ".git"
    if marker.is_symlink() or (marker.exists() and not (marker.is_dir() or marker.is_file())):
        raise ValueError("Invalid git marker")
    indexed = marker.exists()
    entries = index_entries(root) if indexed else directory_entries(root)
    issues = []
    count = 0
    for count, (path, issue, source) in enumerate(entries, 1):
        issue = issue or path_issue(path)
        if not issue:
            issue = content_issue(read_entry(root, source, indexed))
        if issue:
            issues.append((count, issue))
    return indexed, count, issues


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    options = parser.parse_args(argv)
    try:
        indexed, count, issues = scan(options.root)
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Publication check could not inspect the selected root.", file=sys.stderr)
        return 2
    for number, issue in issues:
        print(f"Entry {number}: {issue}", file=sys.stderr)
    scope = "Git index" if indexed else "release directory"
    if not count:
        print(f"No publication entries found in the {scope}.", file=sys.stderr)
        return 2
    if issues:
        print(f"Publication check failed for {len(issues)} of {count} entries in the {scope}.", file=sys.stderr)
        return 1
    print(f"Publication check passed for {count} entries in the {scope}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
