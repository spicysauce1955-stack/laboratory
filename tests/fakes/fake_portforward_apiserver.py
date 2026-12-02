"""A localhost stand-in for the Kubernetes API server, just enough for the *real*
``kubernetes.stream.portforward`` to run against: ``GET .../pods`` answers one Running+Ready pod,
and ``GET .../pods/<name>/portforward`` upgrades to a websocket speaking the port-forward channel
protocol (v4: a 3-byte port frame on channels 0 and 1, then channel-0 data both ways), relaying
channel 0 to a TCP ``target`` -- the test's in-process controller server.

Plain ``ws://`` on 127.0.0.1 only; nothing here reaches a cluster.
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading

_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _recv_exact(s: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


def _frame(payload: bytes, opcode: int = 0x2) -> bytes:
    """A server frame (unmasked)."""
    n = len(payload)
    if n < 126:
        head = bytes([0x80 | opcode, n])
    elif n < 1 << 16:
        head = bytes([0x80 | opcode, 126]) + struct.pack(">H", n)
    else:
        head = bytes([0x80 | opcode, 127]) + struct.pack(">Q", n)
    return head + payload


def _read_frame(s: socket.socket) -> tuple[int, bytes]:
    """A client frame (masked) -> (opcode, payload)."""
    b0, b1 = _recv_exact(s, 2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack(">H", _recv_exact(s, 2))[0]
    elif n == 127:
        n = struct.unpack(">Q", _recv_exact(s, 8))[0]
    mask = _recv_exact(s, 4) if b1 & 0x80 else b"\0\0\0\0"
    data = bytearray(_recv_exact(s, n))
    for i in range(n):
        data[i] ^= mask[i % 4]
    return b0 & 0x0F, bytes(data)


class FakePortForwardApiServer:
    def __init__(self, target: tuple[str, int], *, pod: str, port: int = 8080) -> None:
        self.target = target
        self.pod = pod
        self.forward_port = port
        #: When set, the port-forward upgrade is refused with this HTTP status.
        self.refuse: int | None = None
        #: When set, the pod listing is answered with this HTTP status (a Status body).
        self.fail_list: int | None = None
        self.requests: list[str] = []  # request targets, in order
        self._lsock = socket.create_server(("127.0.0.1", 0))
        self.port = self._lsock.getsockname()[1]
        self._threads: list[threading.Thread] = []
        self._spawn(self._accept)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _spawn(self, target: object, *args: object) -> None:
        t = threading.Thread(target=target, args=args, daemon=True)  # type: ignore[arg-type]
        self._threads.append(t)
        t.start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._lsock.accept()
            except OSError:
                return
            self._spawn(self._handle, conn)

    def _reply(self, conn: socket.socket, status: int, obj: object) -> None:
        body = json.dumps(obj).encode()
        conn.sendall(b"HTTP/1.1 %d X\r\nContent-Type: application/json\r\nConnection: close\r\n"
                     b"Content-Length: %d\r\n\r\n" % (status, len(body)) + body)

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                head += chunk
            lines = head.split(b"\r\n\r\n")[0].decode().split("\r\n")
            path = lines[0].split()[1]
            self.requests.append(path)
            headers = {k.strip().lower(): v.strip()
                       for k, _, v in (line.partition(":") for line in lines[1:])}
            if "/portforward" not in path and self.fail_list is not None:
                self._reply(conn, self.fail_list, {"kind": "Status", "code": self.fail_list,
                                                   "message": "the API server is unwell"})
                return
            if "/portforward" not in path:
                container = {"name": "controller", "ready": True, "restartCount": 0,
                             "image": "img", "imageID": ""}
                self._reply(conn, 200, {"kind": "PodList", "apiVersion": "v1", "metadata": {},
                                        "items": [{"metadata": {"name": self.pod},
                                                   "status": {"phase": "Running",
                                                              "containerStatuses": [container]}}]})
                return
            if self.refuse is not None:
                self._reply(conn, self.refuse, {"kind": "Status", "code": self.refuse,
                                                "message": "port-forward refused"})
                return
            key = headers["sec-websocket-key"].encode()
            accept = base64.b64encode(hashlib.sha1(key + _GUID).digest())  # noqa: S324
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                         b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept +
                         b"\r\nSec-WebSocket-Protocol: v4.channel.k8s.io\r\n\r\n")
            port = struct.pack("<H", self.forward_port)
            conn.sendall(_frame(b"\x00" + port) + _frame(b"\x01" + port))
            self._relay(conn, socket.create_connection(self.target))

    def _relay(self, conn: socket.socket, tcp: socket.socket) -> None:
        lock = threading.Lock()

        def up() -> None:  # client -> controller; ends on the client's close frame or EOF
            try:
                while True:
                    opcode, data = _read_frame(conn)
                    if opcode == 0x8:
                        break
                    if opcode == 0x2 and data[:1] == b"\x00":
                        tcp.sendall(data[1:])
            except (EOFError, OSError):
                pass
            try:
                tcp.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        def down() -> None:  # controller -> client; a close frame when the controller is done
            try:
                while data := tcp.recv(1 << 16):
                    with lock:
                        conn.sendall(_frame(b"\x00" + data))
                with lock:
                    conn.sendall(_frame(b"\x03\xe8", opcode=0x8))
            except OSError:
                pass

        threads = [threading.Thread(target=up, daemon=True),
                   threading.Thread(target=down, daemon=True)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        tcp.close()

    def close(self) -> bool:
        """Stop accepting; True when every connection's threads have ended."""
        try:
            self._lsock.shutdown(socket.SHUT_RDWR)  # wakes the blocked accept()
        except OSError:
            pass
        self._lsock.close()
        for t in self._threads:
            t.join(10)
        return not any(t.is_alive() for t in self._threads)
