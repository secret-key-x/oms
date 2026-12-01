"""Перевірка адреси webhook і захист від SSRF: заборона внутрішніх мереж, якщо це явно не дозволено."""
import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit


def is_blocked_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (not addr.is_global) or addr.is_multicast


def validate_url_syntax(url: str) -> str:
    """Повертає нормалізований URL або кидає ValueError з коротким описом українською."""
    url = (url or "").strip()
    if len(url) > 500:
        raise ValueError("Адреса задовга")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("Адреса має починатися з http:// або https://")
    if not parts.hostname:
        raise ValueError("У адресі немає хоста")
    if parts.username or parts.password:
        raise ValueError("Логін і пароль в адресі не підтримуються")
    try:
        parts.port
    except ValueError:
        raise ValueError("Некоректний порт")
    return url


async def check_destination(url: str, allow_private: bool) -> None:
    """Розв'язує ім'я хоста й відхиляє внутрішні адреси. Перевірка виконується при створенні й перед кожною доставкою."""
    validate_url_syntax(url)
    if allow_private:
        return
    parts = urlsplit(url)
    host = parts.hostname
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError("Не вдалося визначити адресу хоста")
    for info in infos:
        if is_blocked_ip(info[4][0]):
            raise ValueError("Адреса веде у внутрішню мережу, це заборонено")
