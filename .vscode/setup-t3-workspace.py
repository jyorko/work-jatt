"""Noninteractive setup operations for the T3 service."""

import argparse
import base64
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile


THEME = "gainwell-technologies"
T3 = Path.home() / ".local/bin/t3"


def service_is_active():
    if not T3.is_file():
        return False
    environment = os.environ.copy()
    runtime_dir = environment.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    environment["XDG_RUNTIME_DIR"] = runtime_dir
    environment["DBUS_SESSION_BUS_ADDRESS"] = (
        environment.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path={runtime_dir}/bus"
    )
    try:
        return subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", "t3code.service"],
            capture_output=True,
            env=environment,
        ).returncode == 0
    except OSError:
        return False


def add_projects(paths):
    if not service_is_active():
        print("Run 'T3: Install and start service' first.", file=sys.stderr)
        return 1

    added = 0
    already_present = 0
    failed = 0

    for raw_path in paths:
        project = Path(raw_path).expanduser().resolve()
        if not project.is_dir():
            print(f"Failed: {project} (directory does not exist)", file=sys.stderr)
            failed += 1
            continue

        try:
            result = subprocess.run(
                [str(T3), "project", "add", str(project)],
                capture_output=True,
                text=True,
            )
        except OSError as error:
            print(f"Failed: {project} ({error})", file=sys.stderr)
            failed += 1
            continue

        output = result.stdout + result.stderr
        if result.returncode == 0:
            print(f"Added: {project}")
            added += 1
        elif f"An active project already exists for '{project}'." in output:
            print(f"Already present: {project}")
            already_present += 1
        else:
            print(f"Failed: {project}", file=sys.stderr)
            detail = output.strip()
            if detail:
                print(detail, file=sys.stderr)
            failed += 1

    print(
        f"Summary: {added} added, {already_present} already present, "
        f"{failed} failed."
    )
    return 1 if failed else 0


def install_theme():
    repo = "repos/jyorko/t3-gainwell-theme"
    gh = Path("/home/linuxbrew/.linuxbrew/bin/gh")
    api = [str(gh) if gh.is_file() else "gh", "api"]
    try:
        asset = json.loads(
            subprocess.check_output(
                [*api, f"{repo}/contents/{THEME}.zip?ref=main"],
                stderr=subprocess.DEVNULL,
            )
        )
        blob = json.loads(
            subprocess.check_output(
                [*api, f"{repo}/git/blobs/{asset['sha']}"],
                stderr=subprocess.DEVNULL,
            )
        )
        archive = base64.b64decode(blob["content"])
        base = Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3")
        themes = base / "userdata/themes"
        themes.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(archive)) as package:
            files = [
                (f"{THEME}.{suffix}", package.read(f"{THEME}.{suffix}"))
                for suffix in ("png", "json")
            ]
        for name, data in files:
            with tempfile.NamedTemporaryFile(dir=themes, delete=False) as staged:
                temporary = Path(staged.name)
                try:
                    staged.write(data)
                    staged.close()
                    temporary.replace(themes / name)
                finally:
                    temporary.unlink(missing_ok=True)
        result = subprocess.run(
            [str(T3), "theme", "set", THEME],
            capture_output=True,
            text=True,
        )
        if result.stdout:
            print(result.stdout, end="")
        if result.returncode:
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr)
            return False
        return True
    except (
        OSError,
        subprocess.CalledProcessError,
        zipfile.BadZipFile,
        KeyError,
        ValueError,
    ):
        print(
            "Could not install Gainwell Nightly. "
            "Check that gh can read jyorko/t3-gainwell-theme.",
            file=sys.stderr,
        )
        return False


def create_pairing():
    try:
        response = subprocess.check_output(
            [str(T3), "auth", "pairing", "create", "--json"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        pairing = json.loads(response)
        credential = pairing["credential"]
        expires = pairing["expiresAt"]
        if (
            not isinstance(credential, str)
            or not re.fullmatch(r"[!-~]+", credential)
            or not isinstance(expires, str)
        ):
            raise ValueError
    except (
        OSError,
        subprocess.CalledProcessError,
        json.JSONDecodeError,
        ValueError,
        KeyError,
        TypeError,
    ):
        print("Could not create a T3 pairing response.", file=sys.stderr)
        return 1

    print(json.dumps(pairing, separators=(",", ":")))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("status", help="check whether the T3 service is active")
    add_parser = commands.add_parser("add", help="add one or more project folders")
    add_parser.add_argument("paths", nargs="+", metavar="PATH")
    commands.add_parser("theme", help="download and set the Gainwell Nightly theme")
    commands.add_parser("pair", help="create a T3 pairing response as JSON")

    args = parser.parse_args(argv)
    if args.command == "status":
        return 0 if service_is_active() else 1
    if args.command == "add":
        return add_projects(args.paths)
    if args.command == "theme":
        if install_theme():
            return 0
        return 1
    if args.command == "pair":
        return create_pairing()
    parser.error("unknown command")


if __name__ == "__main__":
    sys.exit(main())
