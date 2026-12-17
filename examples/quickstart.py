"""Check the standalone API and both CLI entry points on one synthetic source."""

from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from genesis_senses import __version__, run


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def cli(arguments, request, cwd):
    result = subprocess.run(arguments, input=json.dumps(request).encode(), cwd=cwd,
                            capture_output=True, check=False, timeout=15)
    require(not result.stderr, "Unexpected CLI diagnostics")
    return result.returncode, json.loads(result.stdout)


def main():
    content = b"Pump readings\nFlow: 12 litres per minute\n"
    request = {"source": {"id": "pump", "path": "pump.txt"}, "selector": {"line": 2}}
    revision = sha256(content).hexdigest()
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "pump.txt").write_bytes(content)
        discovery = run("discover", {"source": request["source"]}, root=root)
        require(discovery["ok"] and discovery["source"]["revision"] == revision, "Discovery revision mismatch")
        request["revision"] = revision
        extracted = run("extract", request, root=root)
        require(extracted["ok"] and extracted["source"]["revision"] == revision, "Extraction revision mismatch")
        require(extracted["truncated"] is False, "Incomplete extraction")
        rows = extracted["observations"]
        require(len(rows) == 1 and rows[0]["location"] == request["selector"]
                and rows[0]["value"] == "Flow: 12 litres per minute", "Expected line not extracted")

        try:
            installed_version = version("genesis-senses")
        except PackageNotFoundError:
            installed_version = None
        if installed_version is not None:
            require(installed_version == __version__, "Installed metadata version mismatch")
            executable = shutil.which("genesis-senses", path=str(Path(sys.executable).parent))
            require(executable is not None, "Console entry point is missing")
            for entry in ([sys.executable, "-I", "-m", "genesis_senses"], [executable]):
                status, found = cli([*entry, "extract", "--root", str(root)], request, root)
                require(status == 0 and found["ok"] and found["source"] == extracted["source"]
                        and found["truncated"] is False and len(found["observations"]) == 1
                        and found["observations"][0]["id"] == rows[0]["id"],
                        "Installed entry point returned different evidence")
                status, denial = cli([*entry, "extract"], request, root)
                require(status == 1 and denial["error"]["code"] == "denied", "Request without root was not denied")

        (root / "pump.txt").write_bytes(content.replace(b"12", b"14"))
        stale = run("extract", request, root=root)
        require(not stale["ok"] and stale["error"]["code"] == "stale" and "observations" not in stale,
                "Expected the changed source to reject the pinned revision")
        print(f"pump.txt line 2 at {revision}: {rows[0]['value']} (after edit: stale)")

    print(f"Senses {__version__}: exact line, matching source revision, and installed access boundary verified."
          if installed_version is not None else
          f"Senses {__version__}: exact line and matching source revision verified.")


if __name__ == "__main__":
    main()
