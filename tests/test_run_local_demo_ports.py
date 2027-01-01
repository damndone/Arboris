import socket

import pytest

from run_local_demo import require_free_port


def _listener():
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen()
    return server, server.getsockname()[1]


def test_a_port_in_use_is_refused_by_number():
    server, port = _listener()
    with server, pytest.raises(OSError, match=f"Port {port} is already in use"):
        require_free_port(port)


def test_a_port_whose_last_connections_are_closing_can_be_used_again():
    server, port = _listener()
    client = socket.create_connection(("127.0.0.1", port))
    accepted, _ = server.accept()
    accepted.close()
    client.close()
    server.close()
    with socket.socket() as plain, pytest.raises(OSError):
        plain.bind(("127.0.0.1", port))
    require_free_port(port)
