from __future__ import annotations

import unittest
from unittest.mock import patch

import run as gradeforge_run


class _ProbeSocket:
    def __init__(self, busy_ports: set[int]) -> None:
        self.busy_ports = busy_ports
        self.timeout = None
        self.port = None

    def __enter__(self) -> _ProbeSocket:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def connect_ex(self, address: tuple[str, int]) -> int:
        self.port = address[1]
        return 0 if self.port in self.busy_ports else 111


class RuntimeEntrypointTests(unittest.TestCase):
    def test_parse_port_rejects_invalid_and_out_of_range_values(self) -> None:
        for value in ("not-a-port", "0", "65536", -1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                gradeforge_run._parse_port(value)

    def test_parse_port_accepts_valid_integer_or_environment_value(self) -> None:
        self.assertEqual(gradeforge_run._parse_port(3000), 3000)
        self.assertEqual(gradeforge_run._parse_port("65535"), 65535)

    def test_available_port_uses_next_free_port_without_overflow(self) -> None:
        probed: list[int] = []

        def make_probe_socket(_family: int, _socket_type: int) -> _ProbeSocket:
            probe = _ProbeSocket({65534})
            original_connect_ex = probe.connect_ex

            def record(address: tuple[str, int]) -> int:
                probed.append(address[1])
                return original_connect_ex(address)

            probe.connect_ex = record  # type: ignore[method-assign]
            return probe

        with patch("run.socket.socket", side_effect=make_probe_socket):
            self.assertEqual(gradeforge_run._available_port("127.0.0.1", 65534), 65535)
        self.assertEqual(probed, [65534, 65535])

    def test_available_port_reports_exhausted_search_window(self) -> None:
        with patch("run.socket.socket", side_effect=lambda *_args: _ProbeSocket(set(range(9000, 9020)))):
            with self.assertRaisesRegex(OSError, "No free port found between 9000 and 9019"):
                gradeforge_run._available_port("127.0.0.1", 9000)

    def test_available_port_rejects_invalid_port_before_socket_probe(self) -> None:
        with patch("run.socket.socket") as make_socket:
            with self.assertRaisesRegex(ValueError, "between 1 and 65535"):
                gradeforge_run._available_port("127.0.0.1", 0)
        make_socket.assert_not_called()


if __name__ == "__main__":
    unittest.main()
