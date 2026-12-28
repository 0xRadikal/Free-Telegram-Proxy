"""The FakeTLS ClientHello must be the one the official client sends today.

Some servers answer only to it: on 2026-12-28 153.121.37.187:443 accepted the
real TDLib 4 times out of 4 and refused our older 517-byte hello 4 out of 4.
The differential test compares ours with the hello of the installed `tdjson`,
so a new TDLib version with a new hello fails CI instead of failing silently.
"""
import asyncio
import hashlib
import hmac
import json
import os
import struct
import threading
import time

import pytest

from tgproxy.probe import build_client_hello, probe
from tgproxy.secret import Secret

KEY = bytes(range(16))
DOMAIN = b"www.google.com"
SECRET = Secret.from_binary(b"\xee" + KEY + DOMAIN)


def _is_grease(v: int) -> bool:
    return v & 0x0F0F == 0x0A0A and v >> 8 == v & 0xFF


def _u16s(b: bytes) -> list:
    return ["GREASE" if _is_grease(v) else v for v in struct.unpack(f">{len(b) // 2}H", b)]


def shape(hello: bytes) -> dict:
    """Everything a server can check, with random bytes, GREASE and order removed."""
    assert hello[:3] == b"\x16\x03\x01" and struct.unpack(">H", hello[3:5])[0] == len(hello) - 5
    assert hello[5] == 1 and int.from_bytes(hello[6:9], "big") == len(hello) - 9
    assert hello[9:11] == b"\x03\x03" and hello[43] == 32
    i = 76
    n = struct.unpack(">H", hello[i:i + 2])[0]
    ciphers = _u16s(hello[i + 2:i + 2 + n])
    i += 2 + n
    assert hello[i:i + 2] == b"\x01\x00"
    assert struct.unpack(">H", hello[i + 2:i + 4])[0] == len(hello) - i - 4
    i += 4
    exts, order = {}, []
    while i < len(hello):
        t, n = struct.unpack(">HH", hello[i:i + 4])
        body = hello[i + 4:i + 4 + n]
        i += 4 + n
        order.append("GREASE" if _is_grease(t) else t)
        if t == 0x0033:                                    # key_share: groups and key lengths
            v, j = [], 2
            while j < len(body):
                g, k = struct.unpack(">HH", body[j:j + 4])
                v.append(("GREASE" if _is_grease(g) else g, k))
                j += 4 + k
        elif t == 0x000A:
            v = _u16s(body[2:])
        elif t == 0x002B:
            v = _u16s(body[1:])
        elif t == 0xFE0D:                                  # ECH: random id, key and payload
            size = struct.unpack(">H", body[40:42])[0]
            assert size == len(body) - 42 and size in (144, 176, 208, 240)
            v = (body[:5], body[6:8])
        else:
            v = body
        exts[order[-1] if order[-1] != "GREASE" else f"GREASE{len(order) == 1}"] = v
    return {"ciphers": ciphers, "ext": exts, "first": order[0], "last": order[-1]}


def test_hello_is_authenticated_and_dated():
    hello, digest = build_client_hello(KEY, DOMAIN, unix_time=1_700_000_000)
    assert hello[11:43] == digest
    mac = hmac.new(KEY, hello[:11] + b"\0" * 32 + hello[43:], hashlib.sha256).digest()
    assert digest[:28] == mac[:28]
    assert struct.unpack("<I", bytes(a ^ b for a, b in zip(digest[28:], mac[28:])))[0] == 1_700_000_000


def test_hello_keys_are_well_formed():
    """X25519 shares are real public keys and every ML-KEM-768 coefficient is < 3329."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    hello, _ = build_client_hello(KEY, DOMAIN)
    i = hello.index(bytes.fromhex("11ec04c0")) + 4
    kem, rest = hello[i:i + 1184], hello[i + 1184:]
    for a, b, c in zip(kem[0:1152:3], kem[1:1152:3], kem[2:1152:3]):
        assert a | (b & 15) << 8 < 3329 and b >> 4 | c << 4 < 3329
    assert rest[32:36] == bytes.fromhex("001d0020")
    for key in (rest[:32], rest[36:68]):
        X25519PrivateKey.generate().exchange(X25519PublicKey.from_public_bytes(key))


def test_hellos_differ_but_keep_their_shape():
    a, b = (build_client_hello(KEY, DOMAIN)[0] for _ in range(2))
    assert a[44:76] != b[44:76] and shape(a) == shape(b)


def test_longest_domain_fits():
    from tgproxy.secret import MAX_DOMAIN_LENGTH
    d = b"a" * MAX_DOMAIN_LENGTH
    assert shape(build_client_hello(KEY, d)[0])["ext"][0].endswith(d)


async def _strict_server(r, w):
    """Knows the secret, but talks only to a client that offers X25519MLKEM768."""
    head = await r.readexactly(5)
    hello = head + await r.readexactly(struct.unpack(">H", head[3:])[0])
    mac = hmac.new(KEY, hello[:11] + b"\0" * 32 + hello[43:], hashlib.sha256).digest()
    if mac[:28] != hello[11:39] or (0x11EC, 1216) not in shape_or_empty(hello):
        w.write(bytes.fromhex("1503010002020a"))           # what the real server sent us
    else:
        reply = (b"\x16\x03\x03\x00\x2a\x02\x00\x00\x26\x03\x03" + b"\0" * 32 + b"\x00\x13\x01\x00"
                 + b"\x14\x03\x03\x00\x01\x01" + b"\x17\x03\x03\x00\x40" + os.urandom(64))
        w.write(reply[:11] + hmac.new(KEY, hello[11:43] + reply, hashlib.sha256).digest() + reply[43:])
    await w.drain()
    await asyncio.sleep(0.2)
    w.close()


def shape_or_empty(hello):
    try:
        return shape(hello)["ext"].get(0x0033, [])
    except (AssertionError, struct.error, IndexError):
        return []


def test_a_server_that_wants_the_current_hello_is_recognised():
    async def main():
        srv = await asyncio.start_server(_strict_server, "127.0.0.1", 0)
        try:
            return await probe("127.0.0.1", srv.sockets[0].getsockname()[1], SECRET, timeout=3)
        finally:
            srv.close()
    res = asyncio.run(main())
    assert res.level == "tls", res                         # the server proved it knows the secret


def test_same_shape_as_the_installed_tdlib():
    tdjson = pytest.importorskip("tdjson", reason="differential test needs the real TDLib")
    from test_secret import _close
    got, ready, port = [], threading.Event(), []

    def listen():
        import socket
        with socket.create_server(("127.0.0.1", 0)) as s:
            s.settimeout(20)
            port.append(s.getsockname()[1])
            ready.set()
            c, _ = s.accept()
            with c:
                c.settimeout(10)
                b = b""
                while len(b) < 5 or len(b) < 5 + struct.unpack(">H", b[3:5])[0]:
                    d = c.recv(65536)
                    if not d:
                        break
                    b += d
                got.append(b)
    th = threading.Thread(target=listen, daemon=True)
    th.start()
    ready.wait(10)
    tdjson.td_execute(json.dumps({"@type": "setLogVerbosityLevel", "new_verbosity_level": 0}).encode())
    cid = tdjson.td_create_client_id()
    try:
        tdjson.td_send(cid, json.dumps({
            "@type": "testProxy", "dc_id": 2, "timeout": 5,
            "proxy": {"@type": "proxy", "server": "127.0.0.1", "port": port[0],
                      "type": {"@type": "proxyTypeMtproto", "secret": SECRET.hex()}}}).encode())
        t0 = time.time()
        while not got and time.time() - t0 < 20:
            tdjson.td_receive(0.2)
        th.join(1)
    finally:
        assert _close(cid)
    assert got, "TDLib sent no hello"
    assert shape(build_client_hello(KEY, DOMAIN)[0]) == shape(got[0])
