import unittest

import airports


class MainlandRouting(unittest.TestCase):
    def test_mainland_rules_follow_vpn_routes_and_precede_the_airport(self):
        entry = {"id": "test", "name": "Test", "url": "https://example.test/subscribe"}
        subscriptions = {"entries": [entry], "default": "test"}
        instances = [{"gateway": "https://vpn.example.test/"}]
        vpn_rule = "IP-CIDR,203.0.113.7/32,VPN-EasyConnect,no-resolve"
        source = {"rules": [vpn_rule, "MATCH,DIRECT"]}

        config = airports.overlay(source, subscriptions, instances)
        rules = config["rules"]

        self.assertEqual(rules[0], vpn_rule)
        self.assertIn("DOMAIN,vpn.example.test,DIRECT", rules)
        self.assertEqual(rules[-3:], [
            "GEOSITE,CN,DIRECT", "GEOIP,CN,DIRECT", f"MATCH,{airports.group_name(entry)}",
        ])
        self.assertEqual(airports.overlay(config, subscriptions, instances), config)
        self.assertEqual(airports.overlay(source, {**subscriptions, "default": "direct"}, instances)["rules"],
                         source["rules"])
