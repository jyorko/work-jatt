"""Set up the running T3 service from the Work JATT terminal."""

import base64
import io
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import tempfile
import termios
import tty
import zipfile


THEME = "gainwell-technologies"
T3 = Path.home() / ".local/bin/t3"


def pick_project(folders):
    if len(folders) == 1:
        return folders[0]
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("Run this task in a terminal to choose a JATT folder.")

    print("Choose a JATT folder with Up/Down and Enter.")
    selected = 0
    count = min(len(folders), 10)
    fd = sys.stdin.fileno()
    settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            start = min(max(0, selected - count + 1), len(folders) - count)
            for index in range(start, start + count):
                marker = ">" if index == selected else " "
                print(f"\033[2K{marker} {ascii(folders[index].parent.name)}")
            sys.stdout.flush()
            key = os.read(fd, 1)
            if key in (b"\r", b"\n"):
                return folders[selected]
            if not key:
                sys.exit("The terminal closed before a folder was selected.")
            if key == b"\x1b" and select.select([fd], [], [], 0.1)[0]:
                prefix = os.read(fd, 1)
                arrow = os.read(fd, 1) if select.select([fd], [], [], 0.1)[0] else b""
                if prefix in (b"[", b"O") and arrow == b"A":
                    selected = (selected - 1) % len(folders)
                elif prefix in (b"[", b"O") and arrow == b"B":
                    selected = (selected + 1) % len(folders)
            print(f"\033[{count}A", end="")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, settings)


def add_project(root):
    folders = sorted(
        folder / "icc-ai"
        for folder in root.iterdir()
        if (folder / "icc-ai").is_dir()
    )
    if not folders:
        print(f"No projects yet. Put your checkout at {root}/<folder>/icc-ai and rerun.")
        return True
    selected = pick_project(folders)
    project = selected.resolve()
    result = subprocess.run(
        [T3, "project", "add", str(project), "--title", selected.parent.name],
        capture_output=True, text=True,
    )
    output = result.stdout + result.stderr
    print(output, end="")
    return result.returncode == 0 or f"An active project already exists for '{project}'." in output


def install_theme():
    repo = "repos/jyorko/t3-gainwell-theme"
    gh = Path("/home/linuxbrew/.linuxbrew/bin/gh")
    api = [gh if gh.is_file() else "gh", "api"]
    try:
        asset = json.loads(subprocess.check_output([*api, f"{repo}/contents/{THEME}.zip?ref=main"]))
        blob = json.loads(subprocess.check_output([*api, f"{repo}/git/blobs/{asset['sha']}"]))
        archive = base64.b64decode(blob["content"])
        base = Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3")
        themes = base / "userdata/themes"
        themes.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(archive)) as package:
            files = [(f"{THEME}.{suffix}", package.read(f"{THEME}.{suffix}"))
                     for suffix in ("png", "json")]
        for name, data in files:
            with tempfile.NamedTemporaryFile(dir=themes, delete=False) as staged:
                temporary = Path(staged.name)
                try:
                    staged.write(data)
                    staged.close()
                    temporary.replace(themes / name)
                finally:
                    temporary.unlink(missing_ok=True)
        return subprocess.run([T3, "theme", "set", THEME]).returncode == 0
    except (OSError, subprocess.CalledProcessError, zipfile.BadZipFile, KeyError, ValueError):
        print("Could not install Gainwell Nightly. Check that gh can read jyorko/t3-gainwell-theme.",
              file=sys.stderr)
        return False


def create_pairing_token():
    response = subprocess.check_output([T3, "auth", "pairing", "create", "--json"])
    try:
        pairing = json.loads(response)
        token = pairing["credential"]
        expires = pairing["expiresAt"]
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        sys.exit("T3 returned an unexpected pairing response.")

    if sys.stdout.isatty():
        encoded = base64.b64encode(token.encode()).decode()
        print(f"\033]52;c;{encoded}\a", end="")
    print(f"T3 pairing token (expires {expires})\n{token}")


def main():
    root = Path(os.environ.get("JATTS_DIR") or Path.home() / "jatts").expanduser().resolve()
    if not root.is_dir():
        print(f"Skipping setup. No JATT directory at {root}.")
        return 0

    if not T3.is_file() or subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", "t3code.service"]
    ).returncode:
        sys.exit("Run 'T3: Install and start service' first.")

    project_ok = add_project(root)
    theme_ok = install_theme()
    create_pairing_token()
    return 0 if project_ok and theme_ok else 1


if __name__ == "__main__":
    sys.exit(main())
