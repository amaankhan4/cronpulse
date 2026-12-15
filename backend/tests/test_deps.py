from ipaddress import ip_network

from app.api.deps import resolve_client_ip


def test_untrusted_peer_ignores_forwarded_for() -> None:
    assert resolve_client_ip("203.0.113.5", "198.51.100.7", ()) == "203.0.113.5"


def test_trusted_peer_uses_rightmost_untrusted_address() -> None:
    networks = (ip_network("10.0.0.0/8"),)

    assert (
        resolve_client_ip(
            "10.0.0.2",
            "198.51.100.7, 10.0.0.3",
            networks,
        )
        == "198.51.100.7"
    )


def test_leftmost_forwarded_value_cannot_spoof_client_ip() -> None:
    networks = (ip_network("10.0.0.0/8"),)

    assert (
        resolve_client_ip(
            "10.0.0.2",
            "1.2.3.4, 198.51.100.7",
            networks,
        )
        == "198.51.100.7"
    )


def test_all_trusted_forwarded_hops_fall_back_to_peer() -> None:
    networks = (ip_network("10.0.0.0/8"),)

    assert resolve_client_ip("10.0.0.2", "10.0.0.3, 10.0.0.4", networks) == "10.0.0.2"


def test_invalid_forwarded_values_are_skipped() -> None:
    networks = (ip_network("10.0.0.0/8"),)

    assert resolve_client_ip("10.0.0.2", "not-an-ip, 198.51.100.7", networks) == "198.51.100.7"


def test_ipv6_proxy_and_client_are_supported() -> None:
    networks = (ip_network("2001:db8:ffff::/48"),)

    assert (
        resolve_client_ip(
            "2001:db8:ffff::1",
            "2001:db8:1::5",
            networks,
        )
        == "2001:db8:1::5"
    )


def test_non_ip_peer_is_preserved_for_test_clients() -> None:
    assert resolve_client_ip("testclient", "198.51.100.7", ()) == "testclient"
