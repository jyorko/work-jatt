"""Offline KVM contracts; these do not establish real VM availability."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from devcontainer_config import compose_config

ROOT = Path(__file__).resolve().parents[1]


class KvmRuntimeTests(unittest.TestCase):
    def test_devsy_requests_device_without_host_specific_gid(self):
        config = json.loads((ROOT / '.devcontainer/devcontainer.json').read_text())
        services = compose_config()['services']
        primary = services[config['service']]
        self.assertTrue(any(device['source'] == '/dev/kvm' and device['target'] == '/dev/kvm'
                            for device in primary['devices']))
        self.assertNotIn('group_add', primary)
        self.assertTrue(primary['privileged'])

    def test_desktop_is_opt_in_and_shares_primary_checkout(self):
        config = json.loads((ROOT / '.devcontainer/devcontainer.json').read_text())
        self.assertEqual(set(compose_config()['services']), {'work-jatt'})
        services = compose_config(desktop=True)['services']
        self.assertEqual(config['service'], 'work-jatt')
        desktop_config = json.loads((ROOT / '.devcontainer/webtop/devcontainer.json').read_text())
        self.assertEqual(config['workspaceMount'], '')
        self.assertEqual(desktop_config['workspaceMount'], '')
        self.assertEqual(desktop_config['workspaceFolder'], config['workspaceFolder'])
        self.assertEqual(config['runServices'], ['work-jatt'])
        self.assertIn('webtop:3000', config['forwardPorts'])
        for name in ('work-jatt', 'webtop'):
            self.assertTrue(any(volume.get('source') == str(ROOT)
                                and volume['target'] == config['workspaceFolder']
                                for volume in services[name]['volumes']))
        self.assertTrue(any(volume['target'] == '/webtop-extensions'
                            for volume in services['webtop']['volumes']))

    def test_webtop_device_mapping_defaults_to_cpu_and_accepts_drm(self):
        profile = ROOT / '.devcontainer/webtop'
        environment = dict(os.environ, WEBTOP_PROJECT_NAME='work-jatt-test',
                           WEBTOP_WORKSPACE_DIR=str(ROOT))
        for mapping in ('', '/dev/dri:/dev/dri'):
            with self.subTest(mapping=mapping):
                output = subprocess.check_output(
                    ['docker', 'compose', '--env-file', '/dev/null',
                     '-f', str(profile / 'compose.yaml'), 'config', '--format', 'json'],
                    env=dict(environment, WEBTOP_DRM_DEVICE=mapping), text=True)
                webtop = json.loads(output)['services']['webtop']
                device = '/dev/dri' if mapping else '/dev/null'
                self.assertEqual([item['source'] for item in webtop['devices']], [device])

    def probe(self, device='ready', runtime='krun'):
        with tempfile.TemporaryDirectory() as directory:
            guard = Path(directory) / 'guard.sh'
            guard.write_text('''[() {
  if [[ "$1" == '!' ]]; then shift; ! [ "$@"; return; fi
  if [[ "${2:-}" == /dev/kvm ]]; then
    case "$1:$DEVICE" in
      -c:missing|-c:regular|-r:denied|-w:denied) return 1 ;;
      *) return 0 ;;
    esac
  fi
  builtin [ "$@"
}
podman() {
  if [[ "$1" == info && "$*" != *--runtime=krun* ]]; then
    [[ "$RUNTIME" != unreachable ]]
  elif [[ "$RUNTIME" == missing ]]; then return 1
  else printf '%s\\n' "$RUNTIME"; fi
}
''')
            return subprocess.run(['bash', str(ROOT / '.devcontainer/scripts/check-kvm-runtime.sh')],
                                  env=dict(os.environ, BASH_ENV=str(guard), DEVICE=device, RUNTIME=runtime),
                                  text=True, capture_output=True)

    def test_ready_does_not_claim_vm_verified(self):
        result = self.probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('readable/writable character device', result.stdout)
        self.assertIn('krun: registered', result.stdout)
        self.assertIn('VM launch remains unverified', result.stdout)

    def test_device_failures_are_actionable_and_allow_fallback(self):
        for device, diagnostic in [('missing', 'Compose /dev/kvm device mapping'),
                                   ('regular', 'Compose /dev/kvm device mapping'), ('denied', 'group')]:
            with self.subTest(device=device):
                result = self.probe(device=device)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(diagnostic, result.stdout)
                self.assertNotIn('/dev/kvm: readable/writable', result.stdout)

    def test_runtime_failures_allow_fallback_without_claiming_ready(self):
        for runtime in ('missing', 'crun', 'unreachable'):
            with self.subTest(runtime=runtime):
                result = self.probe(runtime=runtime)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('WARNING', result.stdout)
                self.assertNotIn('krun: registered', result.stdout)

    def test_startup_calls_diagnostics(self):
        script = (ROOT / '.devcontainer/scripts/check-review-runtime.sh').read_text()
        self.assertIn('check-kvm-runtime.sh', script)
        self.assertNotIn("echo '/dev/kvm: READY'", script)
