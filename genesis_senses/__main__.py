"""Command-line transport for the standalone Senses API."""

import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import json
from math import isfinite
from os import devnull
from pathlib import Path
import sys

from . import __version__, run


SCHEMA = "senses.v1"
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_SETTINGS_BYTES = 64 * 1024
COMMANDS = ("passport", "discover", "inspect", "extract", "compare")


class UsageError(ValueError):
    """An invalid invocation without an argument echo."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError("Invalid arguments")


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            raise UsageError("Duplicate option")
        setattr(namespace, self.dest, values)


class OnceFlag(Once):
    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        super().__call__(parser, namespace, True, option_string)


def parser():
    cli = Parser(prog="genesis-senses", allow_abbrev=False,
                 description="Return revision-bound observations from caller-authorized sources.",
                 epilog="Read one UTF-8 JSON object from stdin. Only trusted flags grant access or set local resources.")
    cli.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    cli.add_argument("command", choices=COMMANDS)
    cli.add_argument("--root", action=Once, metavar="DIR", help="authorized root for relative source paths")
    cli.add_argument("--agent", action=Once, metavar="ID", help="caller label for the passport, default local")
    cli.add_argument("--allow-host", action="append", default=[], metavar="HOST",
                     help="authorize an HTTPS host, repeatable")
    cli.add_argument("--settings", action=Once, metavar="FILE", help="trusted local JSON settings file")
    cli.add_argument("--provider-config", action=Once, metavar="FILE", help="trusted JSON transcriber settings file")
    cli.add_argument("--trust-provider-code", action=OnceFlag, help="allow loading an installed transcriber plugin")
    cli.add_argument("--allow-provider-network", action=OnceFlag, help="allow the configured transcriber to use its HTTP endpoint")
    return cli


def _unique(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("Duplicate key")
        values[key] = value
    return values


def _invalid_number(_):
    raise ValueError("Nonfinite number")


def _float(raw):
    value = float(raw)
    if not isfinite(value):
        _invalid_number(raw)
    return value


def _validate_unicode(value):
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, list):
        for item in value:
            _validate_unicode(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _validate_unicode(item)


def _read_json(stream, limit):
    raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("JSON input exceeds size limit")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                       parse_float=_float, parse_constant=_invalid_number)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    _validate_unicode(value)
    return value


def _read_settings(filename):
    if filename is None:
        return None
    path = Path(filename)
    if not path.is_file():
        raise ValueError("Expected a settings file")
    with path.open("rb") as stream:
        return _read_json(stream, MAX_SETTINGS_BYTES)


def _failure(code, message):
    return {"schema": SCHEMA, "ok": False, "error": {"code": code, "message": message}}


def _encode(response):
    return (json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")


def main(argv=None):
    try:
        args = parser().parse_args(argv)
        if "" in (args.root, args.agent, *args.allow_host):
            raise UsageError("Empty option")
        settings = _read_settings(args.settings)
        provider_config = _read_settings(args.provider_config)
        data = _read_json(sys.stdin.buffer, MAX_REQUEST_BYTES)
    except (OSError, ValueError, RecursionError):
        encoded = _encode(_failure("invalid_request", "Invalid command, arguments, or JSON input."))
        status = 2
    else:
        try:
            with ExitStack() as streams:
                if provider_config is not None:
                    quiet = streams.enter_context(open(devnull, "w", encoding="utf-8"))
                    streams.enter_context(redirect_stdout(quiet))
                    streams.enter_context(redirect_stderr(quiet))
                response = run(args.command, data, root=args.root, agent=args.agent or "local",
                               allow_hosts=tuple(args.allow_host), settings=settings, provider_config=provider_config,
                               trust_provider_code=bool(args.trust_provider_code),
                               allow_provider_network=bool(args.allow_provider_network))
            encoded = _encode(response)
            status = 0 if response["ok"] else 1
        except Exception:
            # Backends can include sensitive source or resource paths in an exception.
            encoded = _encode(_failure("unavailable", "The operation could not be completed."))
            status = 1
    sys.stdout.buffer.write(encoded)
    return status


if __name__ == "__main__":
    sys.exit(main())
