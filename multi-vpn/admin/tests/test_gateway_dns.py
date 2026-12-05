import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import airports
import clash
from server import Admin


INSTANCES = [{"gateway": "https://VPN.Example.Test.:8443/login"}]
GATEWAY = "vpn.example.test"


class GatewayDNS(unittest.TestCase):
    def test_only_gateway_domains_are_used(self):
        instances = INSTANCES + [
            {"gateway": GATEWAY},
            {"gateway": "192.0.2.10:8443"},
            {"gateway": "https://[2001:db8::1]/"},
            {"gateway": "https://.example.test/"},
            {"gateway": "https://[invalid/"},
            {"gateway": "https://网关.example.test"},
            {},
        ]
        domains = airports.gateway_domains(instances)
        self.assertEqual(domains, [GATEWAY, "xn--d6q013i.example.test"])
        self.assertIn("IP-CIDR,192.0.2.10/32,DIRECT,no-resolve", airports.gateway_rules(instances))

    def test_blacklist_keeps_existing_settings(self):
        original = {"dns": {"enable": False, "fake-ip-filter": ["+.lan", GATEWAY]}}
        updated = airports.add_gateway_dns_exceptions(original, [GATEWAY, "other.example.test"])
        self.assertEqual(updated, {"dns": {
            "enable": False, "fake-ip-filter": ["+.lan", GATEWAY, "other.example.test"],
        }})
        self.assertEqual(original["dns"]["fake-ip-filter"], ["+.lan", GATEWAY])
        default = airports.add_gateway_dns_exceptions({}, [GATEWAY])
        self.assertEqual(default["dns"]["fake-ip-filter"], [*airports.DEFAULT_FAKE_IP_FILTER, GATEWAY])

    def test_rule_mode_puts_gateway_before_wildcard(self):
        bypass = f"DOMAIN,{GATEWAY},real-ip"
        original = {"dns": {"fake-ip-filter-mode": "rule", "fake-ip-filter": ["MATCH,fake-ip", bypass]}}
        updated = airports.add_gateway_dns_exceptions(original, [GATEWAY])
        self.assertEqual(updated["dns"]["fake-ip-filter"], [bypass, "MATCH,fake-ip"])
        self.assertEqual(airports.add_gateway_dns_exceptions(updated, [GATEWAY]), updated)

    def test_whitelist_preserves_domain_patterns_and_rule_sets(self):
        patterns = ["*.example.test", ".only-subdomains.test", "rule-set:existing"]
        existing = {"existing": {"type": "inline", "behavior": "domain", "payload": ["rules.test"]}}
        original = {"dns": {"fake-ip-filter-mode": "whitelist", "fake-ip-filter": patterns},
                    "rule-providers": existing}
        updated = airports.add_gateway_dns_exceptions(original, [GATEWAY])
        self.assertEqual(updated["dns"], {"fake-ip-filter-mode": "rule", "fake-ip-filter": [
            f"DOMAIN,{GATEWAY},real-ip", "RULE-SET,existing,fake-ip",
            "RULE-SET,vpn-admin-fake-ip-whitelist,fake-ip", "MATCH,real-ip",
        ]})
        self.assertEqual(updated["rule-providers"]["existing"], existing["existing"])
        self.assertEqual(updated["rule-providers"]["vpn-admin-fake-ip-whitelist"]["payload"], patterns[:2])
        self.assertEqual(set(original["rule-providers"]), {"existing"})

    def test_whitelist_preserves_implicit_fallback_names(self):
        original = {"dns": {
            "fake-ip-filter-mode": "whitelist", "fake-ip-filter": [],
            "fallback": ["rcode://name_error", "dhcp://en0", "dhcp://system", "https://dns.example.test/dns-query"],
        }}
        updated = airports.add_gateway_dns_exceptions(original, [GATEWAY])
        self.assertEqual(updated["rule-providers"]["vpn-admin-fake-ip-whitelist"]["payload"], ["name_error", "en0"])
        self.assertEqual(updated["dns"]["fallback"], original["dns"]["fallback"])

    def test_dns_only_sync_preserves_routes_and_avoids_reloading_twice(self):
        original = {"dns": {"fake-ip-filter": []}, "tun": {"enable": True}, "rules": ["MATCH,DT521"]}
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            profile, runtime, workspace = (base / name for name in ("profile.yaml", "clash-verge.yaml", "workspace.yaml"))
            for path in (profile, runtime, workspace):
                path.write_text(json.dumps(original), encoding="utf-8")
            with patch.multiple(clash, CLASH_DIR=base, WORKSPACE_PROFILE=workspace,
                                _profile=Mock(return_value=(profile, True)), _mihomo=Mock(), _check=Mock(),
                                _decode=json.loads, _encode=lambda value: json.dumps(value).encode()):
                with patch.object(clash, "controller") as reload:
                    clash.sync_gateway_dns(INSTANCES)
                    clash.sync_gateway_dns(INSTANCES)
                    reload.assert_called_with(original, "/configs?force=true", "PUT", {"path": str(runtime)})
                    self.assertEqual(reload.call_count, 2)  # preflight and one reload
            expected = {**original, "dns": {"fake-ip-filter": [GATEWAY]}}
            for path in (profile, runtime, workspace):
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), expected)

    def test_embedded_desktop_syncs_before_returning_and_legacy_get_does_not(self):
        with tempfile.TemporaryDirectory() as directory:
            admin = Admin(Path(directory))
        admin.instances = Mock()
        admin.instances.desktop.return_value = {"url": "http://127.0.0.1:18080/vnc.html"}
        admin.instances.list_instances.return_value = INSTANCES
        with patch.object(clash, "sync_gateway_dns") as sync:
            admin.desktop("vpn-example")
            sync.assert_not_called()
            admin.desktop("vpn-example", embedded=True)
            sync.assert_called_once_with(INSTANCES)


if __name__ == "__main__":
    unittest.main()
