import socket
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import offline_guard  # noqa: E402


class GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        offline_guard.install()

    def test_external_connect_blocked(self):
        s = socket.socket()
        with self.assertRaises(offline_guard.OfflineViolation):
            s.connect(("1.1.1.1", 443))
        s.close()

    def test_external_connect_ex_returns_error(self):
        s = socket.socket()
        self.assertEqual(s.connect_ex(("8.8.8.8", 443)), 101)
        s.close()

    def test_dns_lookup_blocked(self):
        with self.assertRaises(offline_guard.OfflineViolation):
            socket.getaddrinfo("api.bitunix.com", 443)

    def test_create_connection_blocked(self):
        with self.assertRaises(OSError):
            socket.create_connection(("fstream.hyperliquid.xyz", 443), timeout=2)

    def test_loopback_allowed(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        cli = socket.socket()
        cli.connect(("127.0.0.1", port))  # must not raise
        cli.close()
        srv.close()

    def test_loopback_dns_allowed(self):
        self.assertTrue(socket.getaddrinfo("localhost", 80))


if __name__ == "__main__":
    unittest.main()
