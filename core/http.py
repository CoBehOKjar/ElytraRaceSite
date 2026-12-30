"""Проверка адреса назначения перед исходящим HTTP-запросом."""

import socket
from ipaddress import ip_address

import httpx


def public_target(url: httpx.URL) -> httpx.URL:
    if url.scheme not in ("http", "https") or url.port is not None or url.userinfo:
        raise ValueError
    host = url.raw_host.decode("ascii")
    if not host or "%" in host:
        raise ValueError
    records = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    for record in records:
        address = ip_address(record[4][0])
        if address.is_global and not address.is_multicast and not address.is_reserved:
            # Соединение идёт с проверенным IP, без повторного разрешения имени.
            return url.copy_with(host=str(address))
    raise ValueError
