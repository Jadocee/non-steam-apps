import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _paths  # noqa: F401
from nonsteamapps import route

HEADER = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
LOCAL = "wlan0\t0001A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\t0\t0\t0\n"
DEFAULT = "wlan0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
REJECT6 = f"{'0' * 32} 00 {'0' * 32} 00 {'0' * 32} ffffffff 00000001 00000000 00200200       lo\n"
DEFAULT6 = f"{'0' * 32} 00 {'0' * 32} 00 fe800000000000000000000000000001 00000258 00000001 00000000 00000003    wlan0\n"


class RouteTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ipv4, self.ipv6 = folder / "route", folder / "ipv6_route"
        self.enterContext(mock.patch.multiple(route, IPV4=self.ipv4, IPV6=self.ipv6))
        self.ipv4.write_text(HEADER)
        self.ipv6.write_text(REJECT6)

    def test_a_default_route_of_either_kind_is_a_way_out(self):
        self.assertFalse(route.ready())
        self.ipv4.write_text(HEADER + LOCAL)
        self.assertFalse(route.ready())
        self.ipv4.write_text(HEADER + LOCAL + DEFAULT)
        self.assertTrue(route.ready())
        self.ipv4.write_text(HEADER)
        self.ipv6.write_text(REJECT6 + DEFAULT6)
        self.assertTrue(route.ready())

    def test_where_the_kernel_cannot_be_asked_nothing_waits(self):
        for text in ("garbage\nof some kind\n", None):
            self.ipv4.write_text(text) if text else self.ipv4.unlink()
            self.assertTrue(route.ready())
        self.ipv6.unlink()
        self.ipv4.write_text(HEADER)
        self.assertFalse(route.ready())

    def test_it_waits_until_the_network_is_there_but_not_for_ever(self):
        naps = []

        def nap(seconds):
            naps.append(seconds)
            if len(naps) == 3:
                self.ipv4.write_text(HEADER + DEFAULT)

        with mock.patch("nonsteamapps.route.time.sleep", side_effect=nap):
            route.wait()
        self.assertEqual(len(naps), 3)
        self.ipv4.write_text(HEADER)
        self.assertLess(route.wait(0.05, 0.01), 1)


if __name__ == "__main__":
    unittest.main()
