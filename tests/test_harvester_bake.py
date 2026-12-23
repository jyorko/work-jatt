import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / ".vscode" / "bake-harvester-image.py"


def load_baker():
    spec = importlib.util.spec_from_file_location("bake_harvester_image", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


baker = load_baker()


def make_image(
    name: str = "image-abc12",
    display_name: str = "ubuntu-noble",
    namespace: str = "default",
    os_type: str = "ubuntu",
    image_type: str = "raw_qcow2",
    storage_class: str = "lh-abc12",
    target_storage_class: str = "longhorn-1",
    size_bytes: int = 700 * 1024**2,
    virtual_size_bytes: int = 4 * 1024**3,
    imported: bool = True,
):
    return baker.HarvesterImage(
        namespace=namespace,
        name=name,
        display_name=display_name,
        os_type=os_type,
        image_type=image_type,
        storage_class=storage_class,
        target_storage_class=target_storage_class,
        storage_class_params={"numberOfReplicas": "1", "migratable": "true"},
        size_bytes=size_bytes,
        virtual_size_bytes=virtual_size_bytes,
        imported=imported,
        age="1d",
    )


class HarvesterBakeTaskTests(unittest.TestCase):
    def test_vscode_task_definition(self):
        config = json.loads((ROOT / ".vscode/tasks.json").read_text())
        task = next(t for t in config["tasks"] if t["label"] == "Harvester: Pre-bake VM image")
        self.assertEqual(task["type"], "process")
        self.assertEqual(task["command"], "/usr/bin/env")
        self.assertEqual(task["args"], ["python3", "${workspaceFolder}/.vscode/bake-harvester-image.py"])
        self.assertEqual(task["problemMatcher"], [])
        self.assertEqual(task["runOptions"].get("instanceLimit"), 1)
        self.assertNotIn("runOn", task["runOptions"])
        self.assertTrue(task["presentation"]["focus"])
        self.assertEqual(task["presentation"]["panel"], "dedicated")
        self.assertTrue(SCRIPT_PATH.is_file())
        self.assertTrue(os.access(SCRIPT_PATH, os.X_OK))

    def test_script_has_no_hardcoded_personal_details(self):
        text = SCRIPT_PATH.read_text().lower()
        for forbidden in ("kdlocpanda", "yorko", "arc-reactor", "id_ed25519_vision", "@gmail.com", "/home/"):
            self.assertNotIn(forbidden, text)

    def test_suggest_output_name_avoids_collisions_and_stacking(self):
        img = make_image(display_name="Rocky_9.9-Prebaked-20260101-v2")
        first = baker.suggest_output_name(img, set())
        self.assertRegex(first, baker.DNS1123_RE)
        self.assertTrue(first.startswith("rocky-9-9-prebaked-"))
        self.assertNotIn("20260101", first)

        second = baker.suggest_output_name(img, {first})
        self.assertTrue(second.endswith("-v2"))
        self.assertRegex(second, baker.DNS1123_RE)

    def test_min_disk_gib_respects_virtual_size(self):
        small = make_image(virtual_size_bytes=3 * 1024**3)
        self.assertEqual(baker.min_disk_gib(small), 10)

        rocky = make_image(virtual_size_bytes=10 * 1024**3)
        self.assertEqual(baker.min_disk_gib(rocky), 12)

    def test_choose_base_image_skips_isos_and_matches_display_name(self):
        iso = make_image(name="img-iso", display_name="installer.iso", image_type="iso")
        unready = make_image(name="img-importing", display_name="importing", imported=False)
        rocky = make_image(name="img-rocky", display_name="rocky-10.2", os_type="rocky")
        ubuntu = make_image(name="img-ubuntu", display_name="ubuntu-noble")

        args = baker.parse_args(["--base-image", "rocky-10.2"])
        picked = baker.choose_base_image(args, [iso, unready, rocky, ubuntu], "")
        self.assertEqual(picked.name, "img-rocky")

        args_yes = baker.parse_args(["--yes"])
        picked_current = baker.choose_base_image(args_yes, [iso, rocky, ubuntu], "default/img-ubuntu")
        self.assertEqual(picked_current.name, "img-ubuntu")

        args_iso = baker.parse_args(["--base-image", "installer.iso"])
        with self.assertRaises(RuntimeError):
            baker.choose_base_image(args_iso, [iso, rocky], "")

    def test_manifest_builders_and_large_cloud_init_secret_fallback(self):
        img = make_image()
        plan = baker.BakePlan(
            kubectl_bin="kubectl",
            kubeconfig="/tmp/kube.yaml",
            kube_context="cluster-a",
            vm_namespace="default",
            image_namespace="default",
            base_image=img,
            output_image_name="ubuntu-noble-prebaked",
            output_storage_class="longhorn-1",
            output_storage_params={"numberOfReplicas": "1", "migratable": "true"},
            cloud_init_template="default/custom-cloudinit",
            network="default/mgmt-untagged",
            cpu=4,
            memory="8Gi",
            disk="10Gi",
            ssh_user="ubuntu",
            ssh_port="22",
            ssh_flags=[],
            ssh_public_key="",
            builder_vm_name="devsy-bake-123456",
        )
        pvc = baker.build_pvc_manifest(plan)
        self.assertEqual(pvc["metadata"]["annotations"]["harvesterhci.io/imageId"], "default/image-abc12")
        self.assertEqual(pvc["spec"]["storageClassName"], "lh-abc12")
        self.assertEqual(pvc["spec"]["volumeMode"], "Block")

        vm_inline = baker.build_vm_manifest(plan, "#cloud-config\n", use_secret=False)
        ci_vol = next(v for v in vm_inline["spec"]["template"]["spec"]["volumes"] if v["name"] == "cloudinit")
        self.assertIn("userData", ci_vol["cloudInitNoCloud"])

        vm_secret = baker.build_vm_manifest(plan, "x" * 3000, use_secret=True)
        ci_vol_secret = next(v for v in vm_secret["spec"]["template"]["spec"]["volumes"] if v["name"] == "cloudinit")
        self.assertEqual(ci_vol_secret["cloudInitNoCloud"]["secretRef"]["name"], "devsy-bake-123456-cloudinit")

        export = baker.build_export_image_manifest(plan)
        self.assertEqual(export["spec"]["sourceType"], "export-from-volume")
        self.assertEqual(export["spec"]["pvcName"], "devsy-bake-123456-rootdisk")
        self.assertEqual(export["spec"]["targetStorageClassName"], "longhorn-1")
        self.assertEqual(export["metadata"]["labels"]["harvesterhci.io/os-type"], "ubuntu")

    def test_guest_seal_script_syntax_and_distro_support(self):
        script = baker.build_guest_seal_script()
        subprocess.run(["sh", "-n"], input=script, text=True, check=True)
        for token in ("apt-get", "dnf", "yum", "zypper", "cloud-init clean", "/etc/machine-id", "$HOME/.ssh/authorized_keys"):
            self.assertIn(token, script)

    def test_update_devsy_contexts_preserves_single_machine_flag(self):
        img = make_image()
        ctx_single = baker.DevsyHarvesterContext(
            name="work", is_default=True, single_machine=True, kubeconfig="/k", kube_context="c",
            vm_namespace="default", image_namespace="default", network="", cloud_init_template="",
            cloud_init_profile="", ssh_user="ubuntu", ssh_port="22", ssh_flags="", ssh_public_key="",
            current_image="", kubectl_path="", storage_class="",
        )
        ctx_multi = baker.DevsyHarvesterContext(
            name="lab", is_default=False, single_machine=False, kubeconfig="/k", kube_context="c",
            vm_namespace="default", image_namespace="default", network="", cloud_init_template="",
            cloud_init_profile="", ssh_user="ubuntu", ssh_port="22", ssh_flags="", ssh_public_key="",
            current_image="", kubectl_path="", storage_class="",
        )
        plan = baker.BakePlan(
            kubectl_bin="kubectl", kubeconfig="/k", kube_context="c", vm_namespace="default",
            image_namespace="default", base_image=img, output_image_name="new-img",
            output_storage_class="longhorn-1", output_storage_params={}, cloud_init_template="",
            network="", cpu=4, memory="8Gi", disk="10Gi", ssh_user="ubuntu", ssh_port="22",
            ssh_flags=[], ssh_public_key="", builder_vm_name="devsy-bake-abc123",
            update_devsy_contexts=[ctx_single, ctx_multi],
        )
        with mock.patch.object(baker, "run_cmd") as mocked:
            baker.update_devsy_contexts(plan, original_default_context="work")
        calls = [call.args[0] for call in mocked.call_args_list]
        self.assertIn("--single-machine", calls[0])
        self.assertNotIn("--single-machine", calls[1])
        self.assertIn("HARVESTER_IMAGE_CHOICE=default/new-img", calls[0])
        self.assertIn("HARVESTER_IMAGE_CHOICE=default/new-img", calls[1])
        self.assertEqual(calls[2], ["devsy", "context", "use", "work"])


if __name__ == "__main__":
    unittest.main()
