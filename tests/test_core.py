import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO

from peeklink import metadata
from peeklink.cleanup import clean, remove
from peeklink.publisher import publish
from peeklink.tailscale import InfrastructureError, inspect, make_url
from peeklink.cli import main


class PeekLinkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.source = self.base / "report.html"
        self.source.write_text("<html><h1>first</h1></html>")
        self.root = self.base / "published"
        self.config = {"published_directory": str(self.root), "maximum_file_size_mb": 1,
                       "default_ttl": "24h", "verify_https": False, "port": 8443, "mount_path": "/artifacts"}

    def tearDown(self):
        self.temp.cleanup()

    def test_republish_updates_same_preview_and_keeps_url(self):
        first = publish(str(self.source), self.config, "host.ts.net", None, False, None)
        (self.root / first["id"] / "report.html").write_text("old copied content")
        self.source.write_text("<html><h1>updated</h1></html>")
        second = publish(str(self.source), self.config, "host.ts.net", None, False, None)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["url"], second["url"])
        self.assertTrue(second["updated_existing"])
        self.assertIn("updated", (self.root / first["id"] / "report.html").read_text())

    def test_name_override_keeps_identity_and_replaces_old_copy(self):
        first = publish(str(self.source), self.config, "host.ts.net", None, False, None)
        second = publish(str(self.source), self.config, "host.ts.net", "2h", False, "shared.html")
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["url"].endswith("/shared.html"))
        self.assertFalse((self.root / first["id"] / "report.html").exists())

    def test_retention_options_and_unique_sources(self):
        first = publish(str(self.source), self.config, "host.ts.net", "2h", False, None)
        self.assertEqual(7200, metadata.read(self.root.parent / "metadata.json")["artifacts"][first["id"]]["ttl_seconds"])
        kept = publish(str(self.source), self.config, "host.ts.net", None, True, None)
        self.assertTrue(kept["permanent"])
        other_dir = self.base / "other"
        other_dir.mkdir()
        other = other_dir / self.source.name
        other.write_text("<html>different source</html>")
        second = publish(str(other), self.config, "host.ts.net", None, False, None)
        self.assertNotEqual(kept["id"], second["id"])

    def test_expired_cleanup_removes_metadata_and_copy(self):
        result = publish(str(self.source), self.config, "host.ts.net", None, False, None)
        with metadata.locked(self.config) as path:
            data = metadata.read(path)
            data["artifacts"][result["id"]]["expires_at"] = "2000-01-01T00:00:00Z"
            metadata.write(path, data)
        removed = clean(self.config)
        self.assertEqual([result["id"]], [item["id"] for item in removed])
        self.assertFalse((self.root / result["id"] / "report.html").exists())

    def test_metadata_lock_serializes_threads(self):
        entered = threading.Event()
        release = threading.Event()
        second_entered = threading.Event()

        def first():
            with metadata.locked(self.config):
                entered.set()
                release.wait(2)

        def second():
            entered.wait(2)
            with metadata.locked(self.config):
                second_entered.set()

        one = threading.Thread(target=first)
        two = threading.Thread(target=second)
        one.start()
        two.start()
        self.assertTrue(entered.wait(2))
        time.sleep(0.05)
        self.assertFalse(second_entered.is_set())
        release.set()
        self.assertTrue(second_entered.wait(2))
        one.join()
        two.join()

    def test_clean_all_removes_managed_copy_and_preserves_unmanaged(self):
        result = publish(str(self.source), self.config, "host.ts.net", None, False, None)
        unmanaged = self.root / "unmanaged.txt"
        unmanaged.write_text("leave me")
        removed = clean(self.config, all_items=True)
        self.assertEqual(len(removed), 1)
        self.assertFalse((self.root / result["id"] / "report.html").exists())
        self.assertTrue(unmanaged.exists())

    def test_corrupt_metadata_is_preserved_and_rejected(self):
        path = self.root.parent / "metadata.json"
        self.root.mkdir(parents=True)
        path.write_text("not json")
        with self.assertRaises(ValueError):
            publish(str(self.source), self.config, "host.ts.net", None, False, None)
        self.assertEqual(path.read_text(), "not json")

    def test_remove_removes_entry(self):
        result = publish(str(self.source), self.config, "host.ts.net", None, False, None)
        remove(self.config, result["id"])
        with metadata.locked(self.config) as path:
            self.assertEqual(json.loads(path.read_text())["artifacts"], {})

    def test_original_is_untouched_and_url_encodes_custom_filename(self):
        original = self.source.read_bytes()
        result = publish(str(self.source), self.config, "host.ts.net", None, False, "résumé report.html")
        self.assertEqual(self.source.read_bytes(), original)
        self.assertIn("r%C3%A9sum%C3%A9%20report.html", result["url"])

    def test_https_failure_keeps_published_artifact(self):
        self.config["verify_https"] = True
        with patch("peeklink.publisher.verify", side_effect=OSError("connection refused")):
            result = publish(str(self.source), self.config, "host.ts.net", None, False, None)
        self.assertFalse(result["availability_verified"])
        self.assertTrue((self.root / result["id"] / "report.html").exists())
        self.assertIn("HTTPS verification failed", result["warnings"][0])

    def test_invalid_name_is_rejected(self):
        with self.assertRaises(ValueError):
            publish(str(self.source), self.config, "host.ts.net", None, False, "../outside.html")

    def test_tailscale_route_discovery_and_validation(self):
        config = {"published_directory": str(self.root), "port": 8443, "mount_path": "/artifacts"}
        status = {"BackendState": "Running", "Self": {"Online": True, "DNSName": "host.ts.net."}}
        serve = {"Web": {"host.ts.net:8443": {"Handlers": {"/artifacts/": {"Path": str(self.root)}}}}}
        with patch("peeklink.tailscale.command_json", side_effect=[status, serve]), patch(
            "peeklink.tailscale.subprocess.run", return_value=type("Result", (), {"returncode": 0, "stdout": "https://host.ts.net:8443 (tailnet only)\n", "stderr": ""})()
        ):
            self.assertEqual(inspect(config), ("host.ts.net", "/artifacts/"))
        serve["Web"]["host.ts.net:8443"]["Handlers"]["/artifacts/"]["Path"] = "/other"
        with patch("peeklink.tailscale.command_json", side_effect=[status, serve]):
            with self.assertRaises(InfrastructureError):
                inspect(config)

    def test_publish_json_and_url_only_are_clean(self):
        payload = {"success": True, "id": "abc123", "url": "https://host/preview.html", "warnings": [], "availability_verified": True}
        for option in ("--json", "--url-only"):
            output = StringIO()
            with patch("sys.argv", ["peeklink", str(self.source), option]), \
                 patch("peeklink.cli.load_config", return_value=self.config), \
                 patch("peeklink.cli.inspect", return_value=("host", "/artifacts/")), \
                 patch("peeklink.cli.publish", return_value=payload), redirect_stdout(output):
                with self.assertRaises(SystemExit) as exit_info:
                    main()
            self.assertEqual(exit_info.exception.code, 0)
            rendered = output.getvalue().strip()
            if option == "--json":
                self.assertEqual(json.loads(rendered), payload)
            else:
                self.assertEqual(rendered, payload["url"])


if __name__ == "__main__":
    unittest.main()
