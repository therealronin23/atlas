"""Contrapruebas de la fixture global de DNS determinista (conftest).

Viven fuera de test_ssrf_bridge.py porque ese fichero instala su propio
autouse que enmascararía la fixture global. Sin red: los casos locales
resuelven por el resolver del sistema solo para nombres locales.
"""

from __future__ import annotations

import ipaddress
import socket

import pytest


def test_public_hostname_gets_public_fixture_ip() -> None:
    infos = socket.getaddrinfo("api.github.com", 443)
    ip = ipaddress.ip_address(infos[0][4][0])
    assert ip.is_global
    assert infos[0][4][1] == 443


def test_invalid_tld_fails_closed() -> None:
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("this-domain-genuinely-does-not-exist.invalid", 443)


def test_localhost_variants_keep_real_resolution() -> None:
    for host in ("localhost", "LOCALHOST", "localhost."):
        infos = socket.getaddrinfo(host, 80)
        assert ipaddress.ip_address(infos[0][4][0]).is_loopback, host


def test_service_name_port_resolved() -> None:
    infos = socket.getaddrinfo("api.github.com", "https")
    assert infos[0][4][1] == 443


def test_ipv6_family_returns_ipv6_sockaddr() -> None:
    infos = socket.getaddrinfo("api.github.com", 443, socket.AF_INET6)
    assert infos[0][0] == socket.AF_INET6
    assert ipaddress.ip_address(infos[0][4][0]).is_global


def test_explicit_mock_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.0.0.5", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: sentinel)
    assert socket.getaddrinfo("api.github.com", 443) == sentinel
