import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from awx import ReadError, primary_reader
from site_config import SiteError, load_site, patrol_file, ssh_command


class SiteConfigTest(unittest.TestCase):
    def test_site_file_must_be_private_and_regular(self):
        with tempfile.TemporaryDirectory() as temp:
            site = Path(temp) / "site.toml"
            site.write_text('[patrol]\ndirectory = "/example/patrol"\n')
            site.chmod(0o644)
            with self.assertRaisesRegex(SiteError, "site_config_permissions"):
                load_site(site)
            site.chmod(0o600)
            self.assertEqual(load_site(site)["patrol"]["directory"], "/example/patrol")
            alias = site.with_name("alias")
            alias.symlink_to(site)
            with self.assertRaisesRegex(SiteError, "site_config_unavailable"):
                load_site(alias)

    def test_patrol_paths_cannot_escape_the_configured_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "alias").symlink_to(root.parent)
            for value in ("../input.json", str(root / "local.json"), "alias/input.json"):
                with self.subTest(value=value), self.assertRaises(SiteError):
                    patrol_file(root, value)
            self.assertEqual(patrol_file(root, "snapshots/input.json"), root / "snapshots/input.json")

    def test_ssh_pins_both_destinations_and_rejects_untrusted_arguments(self):
        settings = {"host": "source.example.invalid", "user": "reader",
                    "jump_host": "relay.example.invalid", "jump_user": "relay"}
        ssh = ssh_command(settings, jump=True)
        self.assertIn("StrictHostKeyChecking=yes", ssh)
        self.assertEqual(ssh[-2:], ("--", "reader@source.example.invalid"))
        proxy = next(option for option in ssh if option.startswith("ProxyCommand="))
        self.assertIn("StrictHostKeyChecking=yes", proxy)
        self.assertIn("-- relay@relay.example.invalid", proxy)
        for key, value in (("host", "-oProxyCommand=bad"), ("user", "reader@wrong.invalid"),
                           ("jump_host", "%h"), ("jump_user", "relay; command")):
            with self.subTest(key=key), self.assertRaises(SiteError):
                ssh_command({**settings, key: value}, jump=True)

    @patch("awx.get_json", return_value=(200, {"loginState": {
        "status": "logged_in", "loggedInUser": "example_account",
    }}))
    def test_awx_credential_endpoint_must_match_pin_before_network(self, request):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "provider.json"
            settings = {"host": "192.0.2.10", "port": 8080, "credential_file": str(path),
                        "credential_server": "example-awx"}
            env = {"AGENT_WECHAT_URL": "http://192.0.2.11:8080", "AGENT_WECHAT_TOKEN": "example-token"}
            provider = {"mcpServers": {"example-awx": {"env": env}}}
            path.write_text(json.dumps(provider))
            with self.assertRaisesRegex(ReadError, "primary_route_not_allowed"):
                primary_reader(settings)
            request.assert_not_called()
            env["AGENT_WECHAT_URL"] = "http://192.0.2.10:8080/"
            path.write_text(json.dumps(provider))
            reader = primary_reader(settings)
            reader.verify("example_account")
            request.assert_called_once_with("192.0.2.10", 8080, "example-token", "/api/status")
            with self.assertRaisesRegex(ReadError, "account_mismatch"):
                reader.verify("other_account")
