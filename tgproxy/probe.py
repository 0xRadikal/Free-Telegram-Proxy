"""End-to-end MTProxy prober.

A proxy is only called *working* if it relays a real MTProto request to a real
Telegram datacenter and the datacenter's reply echoes a 128-bit nonce that we
generated a microsecond earlier. That cannot be faked by a generic TLS server,
an HTTP server, a port that merely accepts connections, or a proxy whose
secret we got wrong (each of these is an explicit negative control in tests/).

Proof levels (monotonic):
  tcp   TCP connection accepted
  tls   FakeTLS only: ServerHello HMAC verified with our secret
  dc    req_pq_multi relayed to DC, resPQ received with our nonce

Protocol ground truth:
  core.telegram.org/mtproto/mtproto-transports  (obfuscation, padded intermediate)
  tdlib  td/mtproto/TcpTransport.cpp            (init header, TLS record framing)
  tdlib  td/mtproto/TlsInit.cpp                 (ClientHello, HMAC check)
  alexbers/mtprotoproxy                          (server side, used in tests)
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import random
import struct
import time
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .secret import Secret

REQ_PQ_MULTI = 0xBE7E8EF1
RES_PQ = 0x05162463
LEVELS = ("none", "tcp", "tls", "dc")

# First 4 bytes the obfuscated header must never start with (TcpTransport.cpp)
_BAD_FIRST_INT = {0x44414548, 0x54534F50, 0x20544547, 0x4954504F, 0xDDDDDDDD, 0xEEEEEEEE, 0x02010316}


def _ctr(key: bytes, iv: bytes):
    return Cipher(algorithms.AES(key), modes.CTR(iv)).encryptor()


def build_obfuscated_header(key16: bytes, padded: bool, dc: int, rnd=os.urandom):
    """Return (64-byte header, encryptor, decryptor) — TcpTransport.cpp init()."""
    while True:
        h = bytearray(rnd(64))
        if h[0] == 0xEF:
            continue
        if struct.unpack("<I", h[0:4])[0] in _BAD_FIRST_INT:
            continue
        if h[4:8] == b"\0\0\0\0":
            continue
        break
    h[56:60] = b"\xdd" * 4 if padded else b"\xee" * 4
    h[60:62] = struct.pack("<h", dc)
    rev = bytes(h[::-1])
    enc = _ctr(hashlib.sha256(bytes(h[8:40]) + key16).digest(), bytes(h[40:56]))
    dec = _ctr(hashlib.sha256(rev[8:40] + key16).digest(), rev[40:56])
    encrypted = enc.update(bytes(h))
    return bytes(h[:56]) + encrypted[56:64], enc, dec


def _grease(rnd) -> list[bytes]:
    """Seven GREASE values (RFC 8701), neighbours different - TlsInit.cpp Grease::init."""
    g = [(b & 0xF0) + 0x0A for b in rnd(7)]
    for i in range(1, 7, 2):
        if g[i] == g[i - 1]:
            g[i] ^= 0x10
    return [bytes((v, v)) for v in g]


def _x25519_key(rnd) -> bytes:
    return X25519PrivateKey.from_private_bytes(rnd(32)).public_key().public_bytes_raw()


def _ml_kem_768_key(rnd) -> bytes:
    """Random but well formed: 768 coefficients mod 3329 in 12 bits each, then 32 bytes."""
    c = [v % 3329 for v in struct.unpack("<768I", rnd(3072))]
    packed = bytearray()
    for a, b in zip(c[::2], c[1::2]):
        packed += bytes((a & 255, a >> 8 | (b & 15) << 4, b >> 4))
    return bytes(packed) + rnd(32)


def build_client_hello(key16: bytes, domain: bytes, unix_time: int | None = None, rnd=os.urandom):
    """FakeTLS ClientHello; random field = HMAC(secret, hello) ^ timestamp.

    The hello of TDLib since 2026-08-15 (TlsInit.cpp, non-Darwin): the shape of
    today's Chrome, about 1.7 KB with its ML-KEM-768 key share, extensions in
    random order. It must stay the client's own: a server that wants the
    current hello refuses an older one, and we would call it dead.
    tests/test_client_hello.py compares it with the installed TDLib.
    """
    def ext(t: int, data: bytes) -> bytes:
        return struct.pack(">HH", t, len(data)) + data

    g = _grease(rnd)
    ech_payload = rnd(144 + 32 * (rnd(1)[0] % 4))
    exts = [
        ext(0x0000, struct.pack(">HBH", len(domain) + 3, 0, len(domain)) + domain),          # SNI
        ext(0x0005, bytes.fromhex("0100000000")),                                           # status_request
        ext(0x000A, b"\x00\x0a" + g[4] + bytes.fromhex("11ec001d00170018")),                # groups
        ext(0x000B, b"\x01\x00"),                                                           # point formats
        ext(0x000D, bytes.fromhex("001609040905090604030804040105030805050108060601")),   # signatures
        ext(0x0010, bytes.fromhex("000c02683208687474702f312e31")),                         # ALPN h2, http/1.1
        ext(0x0012, b""),                                                                   # SCT
        ext(0x0017, b""),                                                                   # extended master secret
        ext(0x001B, bytes.fromhex("020002")),                                               # certificate compression
        ext(0x0023, b""),                                                                   # session ticket
        ext(0x002B, b"\x06" + g[6] + bytes.fromhex("03040303")),                            # versions
        ext(0x002D, b"\x01\x01"),                                                           # PSK modes
        ext(0x0033, b"\x04\xed" + g[4] + b"\x00\x01\x00"                                    # key shares
            + bytes.fromhex("11ec04c0") + _ml_kem_768_key(rnd) + _x25519_key(rnd)
            + bytes.fromhex("001d0020") + _x25519_key(rnd)),
        ext(0x44CD, bytes.fromhex("0003026832")),                                           # ALPS
        ext(0xFE0D, bytes.fromhex("0000010001") + rnd(1) + b"\x00\x20" + _x25519_key(rnd)    # ECH GREASE
            + struct.pack(">H", len(ech_payload)) + ech_payload),
        ext(0xFF01, b"\x00"),                                                               # renegotiation
    ]
    random.Random(rnd(16)).shuffle(exts)
    body = g[2] + b"\x00\x00" + b"".join(exts) + g[3] + b"\x00\x01\x00"
    ciphers = g[0] + bytes.fromhex("130113021303c02bc02fc02cc030cca9cca8c013c014009c009d002f0035")
    head = b"\x03\x03" + b"\0" * 32 + b"\x20" + rnd(32) + struct.pack(">H", len(ciphers)) + ciphers + b"\x01\x00"
    hs = head + struct.pack(">H", len(body)) + body
    hs = b"\x01" + len(hs).to_bytes(3, "big") + hs
    rec = b"\x16\x03\x01" + struct.pack(">H", len(hs)) + hs
    digest = bytearray(hmac.new(key16, rec, hashlib.sha256).digest())
    ts = struct.pack("<I", (int(time.time()) if unix_time is None else unix_time) & 0xFFFFFFFF)
    for i in range(4):
        digest[28 + i] ^= ts[i]
    return rec[:11] + bytes(digest) + rec[43:], bytes(digest)


def req_pq_multi(nonce: bytes) -> bytes:
    body = struct.pack("<I", REQ_PQ_MULTI) + nonce
    msg_id = (int(time.time() * 2**32) // 4) * 4
    return struct.pack("<qqi", 0, msg_id, len(body)) + body


@dataclass
class ProbeResult:
    level: str = "none"
    error: str | None = None
    tcp_ms: int | None = None
    rtt_ms: int | None = None  # request → resPQ through the proxy
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.level == "dc"


class _Fail(Exception):
    pass


async def _read_record(r: asyncio.StreamReader):
    hdr = await r.readexactly(5)
    return hdr, await r.readexactly(struct.unpack(">H", hdr[3:5])[0])


async def probe(host: str, port: int, secret: Secret, *, dc: int = 2, timeout: float = 8.0,
                connect_host: str | None = None) -> ProbeResult:
    """Probe one proxy. `connect_host` lets callers dial a pre-resolved IP."""
    res = ProbeResult()
    key = secret.key
    t0 = time.monotonic()
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(connect_host or host, port), timeout)
    except asyncio.TimeoutError:
        res.error = "tcp:timeout"
        return res
    except OSError as e:
        res.error = "tcp:" + (type(e).__name__)
        return res
    res.level = "tcp"
    res.tcp_ms = round((time.monotonic() - t0) * 1000)
    try:
        await asyncio.wait_for(_session(r, w, secret, key, dc, res), timeout)
    except asyncio.TimeoutError:
        res.error = f"timeout@{res.level}"
    except asyncio.IncompleteReadError:
        res.error = f"eof@{res.level}"
    except _Fail as e:
        res.error = str(e)
    except OSError as e:
        res.error = f"{type(e).__name__}@{res.level}"
    finally:
        w.close()
        try:
            await asyncio.wait_for(w.wait_closed(), 1)
        except Exception:  # noqa: BLE001 — closing is best-effort
            pass
    return res


async def _session(r, w, secret: Secret, key: bytes, dc: int, res: ProbeResult) -> None:
    tls = secret.emulate_tls
    if tls:
        hello, cdigest = build_client_hello(key, secret.domain)
        w.write(hello)
        await w.drain()
        # TlsInit::wait_hello_response — exact prefixes, then HMAC over all of it
        h1, p1 = await _read_record(r)
        if h1[:3] != b"\x16\x03\x03":
            raise _Fail("tls:bad-hello")
        h2, p2 = await _read_record(r)
        h3, p3 = await _read_record(r)
        if h2 + p2 != b"\x14\x03\x03\x00\x01\x01" or h3[:3] != b"\x17\x03\x03":
            raise _Fail("tls:bad-hello")
        resp = h1 + p1 + h2 + p2 + h3 + p3
        zeroed = resp[:11] + b"\0" * 32 + resp[43:]
        if not hmac.compare_digest(hmac.new(key, cdigest + zeroed, hashlib.sha256).digest(), resp[11:43]):
            raise _Fail("tls:hmac-mismatch")
        res.level = "tls"
    padded = secret.use_random_padding
    header, enc, dec = build_obfuscated_header(key, padded, dc)
    nonce = os.urandom(16)
    msg = req_pq_multi(nonce)
    pad = os.urandom(os.urandom(1)[0] % 16) if padded else b""
    payload = header + enc.update(struct.pack("<I", len(msg) + len(pad)) + msg + pad)
    if tls:
        w.write(b"\x14\x03\x03\x00\x01\x01\x17\x03\x03" + struct.pack(">H", len(payload)) + payload)
    else:
        w.write(payload)
    await w.drain()
    t1 = time.monotonic()
    buf = bytearray()

    async def need(n: int) -> bytes:
        nonlocal buf
        while len(buf) < n:
            if tls:
                h, p = await _read_record(r)
                if h[0] == 0x14:
                    continue
                if h[0] != 0x17:
                    raise _Fail("tls:unexpected-record")
                buf += dec.update(p)
            else:
                chunk = await r.read(4096)
                if not chunk:
                    raise asyncio.IncompleteReadError(b"", n)
                buf += dec.update(chunk)
        out, buf = bytes(buf[:n]), buf[n:]
        return out

    ln = struct.unpack("<I", await need(4))[0]
    if ln & 0x80000000 or ln < 4 or ln > 4096:
        raise _Fail("dc:bad-frame")
    data = await need(ln)
    if len(data) == 4:
        raise _Fail(f"dc:transport-error-{-struct.unpack('<i', data)[0]}")
    if len(data) < 40 or struct.unpack("<I", data[20:24])[0] != RES_PQ:
        raise _Fail("dc:unexpected-reply")
    if data[24:40] != nonce:
        raise _Fail("dc:nonce-mismatch")
    res.level = "dc"
    res.rtt_ms = round((time.monotonic() - t1) * 1000)
