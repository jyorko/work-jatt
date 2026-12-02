"""Resolve the same Compose files used by the default devcontainer, without starting it."""
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


@lru_cache
def compose_config(*, desktop=False):
    config = json.loads((ROOT / '.devcontainer/devcontainer.json').read_text())
    command = ['docker', 'compose']
    if desktop:
        command.extend(['--profile', 'desktop'])
    for filename in config['dockerComposeFile']:
        command.extend(['-f', str(ROOT / '.devcontainer' / filename)])
    result = subprocess.run(
        command + ['config', '--format', 'json'], check=True, capture_output=True, text=True,
        env=dict(os.environ, WEBTOP_PROJECT_NAME='work-jatt-test', WEBTOP_WORKSPACE_DIR=str(ROOT)))
    return json.loads(result.stdout)
