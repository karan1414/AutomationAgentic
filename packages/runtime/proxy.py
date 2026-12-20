"""One ephemeral HTTPS CONNECT gateway per sandbox. No user-supplied DNS targets."""

import ipaddress
import select
import socket
import socketserver
import time
from pathlib import Path


def resolve(host, allowed):
    if host not in allowed:
        raise ValueError
    ips = [row[4][0] for row in socket.getaddrinfo(host, 443, socket.AF_INET)]
    if not ips or not all(
        ipaddress.ip_address(ip).is_global and not ipaddress.ip_address(ip).is_multicast
        for ip in ips
    ):
        raise ValueError
    return ips[0]


class Tunnel(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(10)
        try:
            line = self.rfile.readline(2048).decode("ascii").split()
            if len(line) != 3 or line[0] != "CONNECT" or not line[1].endswith(":443"):
                raise ValueError
            for _ in range(60):
                if self.rfile.readline(4096) == b"\r\n":
                    break
            else:
                raise ValueError
            ip = resolve(line[1][:-4].lower(), Path("/tmp/allow").read_text().split(","))
            upstream = socket.create_connection((ip, 443), 12)
        except (OSError, ValueError):
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            return
        with upstream:
            self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            peers = [upstream, self.connection]
            until = time.monotonic() + 300
            try:
                while time.monotonic() < until:
                    ready, _, _ = select.select(peers, [], [], 120)
                    if not ready:
                        break
                    for src in ready:
                        data = src.recv(65536)
                        if not data:
                            return
                        (upstream if src is self.connection else self.connection).sendall(data)
            except OSError:
                return


if __name__ == "__main__":
    while not Path("/tmp/listen").exists():
        time.sleep(0.02)
    with socketserver.ThreadingTCPServer((Path("/tmp/listen").read_text(), 3128), Tunnel) as server:
        server.daemon_threads = True
        server.serve_forever(poll_interval=0.5)
