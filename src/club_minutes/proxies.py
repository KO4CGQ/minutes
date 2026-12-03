"""Which proxies are believed about a visitor: X-Forwarded-For and X-Forwarded-Proto count only from a proxy on this server
(Tailscale serve, Caddy) or one an admin listed (Site → Connections). Whoever is believed can claim any address."""
from __future__ import annotations

import ipaddress

PEER = "club_minutes.peer"  # in the request's scope: the address that really connected
WIDEST = {4: 16, 6: 64}  # a whole tailnet or LAN block isn't a proxy
MOST = 20
Net = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse(entries) -> tuple[Net, ...]:
    """The addresses and ranges as networks, or a ValueError saying which one is wrong."""
    if not isinstance(entries, (list, tuple)) or len(entries) > MOST:
        raise ValueError(f"Trusted proxies: a list of up to {MOST} addresses or ranges.")
    nets: list[Net] = []
    for e in entries:
        try:
            n = ipaddress.ip_network(str(e).strip(), strict=False)
        except ValueError:
            raise ValueError(f"Trusted proxies: “{str(e)[:50]}” isn't an address or a range such as 192.0.2.0/28.") from None
        if n.version == 6 and n.network_address.ipv4_mapped:
            raise ValueError(f"Trusted proxies: write {shown(n)} as an IPv4 address.")
        if n.prefixlen < WIDEST[n.version]:
            raise ValueError(f"Trusted proxies: {n} is too wide. Anyone in it could claim any address: list the proxy's own (at most /{WIDEST[n.version]}).")
        if n.is_unspecified or n.is_multicast:
            raise ValueError(f"Trusted proxies: {shown(n)} can't be a proxy's address.")
        if n not in nets:
            nets.append(n)
    return tuple(nets)


def shown(n: Net) -> str:
    return str(n.network_address) if n.prefixlen == n.max_prefixlen else str(n)


def _address(text: str):
    """An address as a connection or the header has it ("192.0.2.1", "192.0.2.1:443", "[2001:db8::1]:443"), or None."""
    text = text.strip()
    if text.startswith("["):
        text = text[1:].split("]", 1)[0]
    elif text.count(":") == 1:
        text = text.split(":")[0]
    try:
        a = ipaddress.ip_address(text.partition("%")[0])  # without an IPv6 zone, which can be any text
    except ValueError:
        return None
    return getattr(a, "ipv4_mapped", None) or a


def _trusted(a, nets: tuple[Net, ...]) -> bool:
    return a is not None and (a.is_loopback or any(a in n for n in nets))


class Visitor:
    """The request's address and https as its trusted proxy says, else as it really connected. Read for every request, so
    a saved change works at once."""
    def __init__(self, app, trusted):
        self.app, self.trusted = app, trusted

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and scope.get("client"):
            peer, port = scope["client"]
            scope[PEER] = peer
            nets = self.trusted()
            if _trusted(_address(peer), nets):
                heads = [(k, v.decode("latin1")) for k, v in scope["headers"] if k in (b"x-forwarded-for", b"x-forwarded-proto")]
                # each proxy adds to the end: the first one from there that isn't ours is the visitor. What's before it, they could
                # have written themselves. Nothing but ours: what our nearest proxy saw. An unreadable one from it: nobody's
                # address, never the proxy's own (someone in the room, this server).
                seen = ",".join(v for k, v in heads if k == b"x-forwarded-for")
                for i, part in enumerate(reversed(seen.split(",")) if seen.strip() else ()):
                    a = _address(part)
                    if a is None:
                        if i == 0:
                            scope["client"] = None
                        break
                    ours = _trusted(a, nets)
                    if i == 0 or not ours:
                        scope["client"] = (str(a), port)
                    if not ours:
                        break
                proto = ",".join(v for k, v in heads if k == b"x-forwarded-proto").split(",")[-1].strip()  # our nearest proxy's
                ws = scope["type"] == "websocket"
                if proto in ("http", "https") or ws and proto in ("ws", "wss"):
                    scope["scheme"] = proto.replace("http", "ws") if ws else proto
        await self.app(scope, receive, send)
