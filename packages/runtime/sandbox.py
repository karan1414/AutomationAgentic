"""The trusted worker controls Docker; no jobs can reach its socket or shared network."""

import io
import socket
import tarfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

import docker
from docker.types import LogConfig

from packages.core import Failure
from packages.core.safety import safe_path

RUNNER = "mcr.microsoft.com/playwright:v1.56.1-noble"
AGENT = "aa-agent:local"
PROXY = "python:3.12-slim"
LIMITS = dict(
    cap_drop=["ALL"],
    security_opt=["no-new-privileges"],
    read_only=True,
    log_config=LogConfig(type="none"),
    pids_limit=256,
    nano_cpus=2_000_000_000,
)


def upload(container, files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, value in files.items():
            entry = tarfile.TarInfo(str(safe_path(name)))
            data = value if isinstance(value, bytes) else value.encode()
            entry.size = len(data)
            entry.uid = entry.gid = 1001
            entry.mode = 0o600
            archive.addfile(entry, io.BytesIO(data))
    result = container.exec_run(["tar", "-xf", "-", "-C", "/tmp"], stdin=True, socket=True)
    stream = result.output
    try:
        sock = getattr(stream, "_sock", stream)
        sock.sendall(buffer.getvalue())
        sock.shutdown(socket.SHUT_WR)
        if sock.recv(1024):
            raise Failure("unsafe_change", "Unable to load isolated workspace.")
    finally:
        stream.close()


class Box:
    def __init__(self, container, gateway, proxy):
        self.container = container
        self.gateway = gateway
        self.proxy = proxy

    def allow(self, hosts):
        _set_hosts(self.proxy, hosts)

    def load(self, root, files=None):
        data = {}
        if root:
            for path in root.rglob("*"):
                if path.is_symlink():
                    raise Failure("unsafe_change", "Symlink in snapshot.")
                if path.is_file():
                    data["repo/" + path.relative_to(root).as_posix()] = path.read_bytes()
        for name, value in (files or {}).items():
            data["repo/" + str(safe_path(name))] = value
        upload(self.container, data)

    def run(self, command, env=None, timeout=150, cwd="/tmp/repo", limit=100000):
        # Fixed commands only. Cap both wall time and bytes read back by the worker.
        result = self.container.exec_run(
            ["timeout", "-k", "3", str(timeout), *command],
            environment=env or {},
            workdir=cwd,
            socket=False,
            stream=True,
            demux=False,
        )
        output = bytearray()
        for chunk in result.output:
            if len(output) + len(chunk) > limit:
                raise Failure("verification_failed", "Sandbox exceeded output limit.")
            output.extend(chunk)
        return output.decode(errors="replace")

    def execute(self, command, env=None, timeout=150, cwd="/tmp/repo"):
        # stdout is captured on tmpfs, never streamed unbounded to the host.
        result = self.container.exec_run(
            [
                "timeout",
                "-k",
                "3",
                str(timeout),
                "sh",
                "-c",
                '"$@" >/tmp/aa-log 2>&1',
                "aa",
                *command,
            ],
            environment=env or {},
            workdir=cwd,
        )
        if result.exit_code in (124, 137):
            raise Failure("timeout", "Sandbox time limit exceeded.")
        return result.exit_code


def _set_hosts(proxy, hosts):
    status, _ = proxy.exec_run(
        ["sh", "-c", 'printf %s "$1" > /tmp/allow', "proxy", ",".join(hosts)]
    )
    if status:
        raise Failure("internal_error", "Cannot set network policy.")


@contextmanager
def sandbox(image, hosts, lifetime=900):
    with ExitStack() as stack:
        client = docker.from_env(timeout=600)
        stack.callback(client.close)
        labels = {"aa.sandbox": "1", "aa.expires": str(int(time.time()) + lifetime + 60)}
        net = client.networks.create("aa-" + uuid4().hex, internal=True, labels=labels)
        stack.callback(net.remove)
        proxy = client.containers.create(
            PROXY,
            ["python", "-c", Path(__file__).with_name("proxy.py").read_text()],
            tmpfs={"/tmp": "rw,size=1m,mode=1777"},
            user="65534",
            labels=labels,
            network=net.name,
            mem_limit="96m",
            **LIMITS,
        )
        stack.callback(proxy.remove, force=True)
        proxy.start()
        proxy.reload()
        ip = proxy.attrs["NetworkSettings"]["Networks"][net.name]["IPAddress"]
        client.networks.get("bridge").connect(proxy)
        _set_hosts(proxy, hosts)
        proxy.exec_run(
            ["sh", "-c", 'printf %s "$1" > /tmp/ip && mv /tmp/ip /tmp/listen', "proxy", ip]
        )
        gateway = "http://" + ip + ":3128"
        env = {
            "HOME": "/tmp",
            "HTTPS_PROXY": gateway,
            "https_proxy": gateway,
            "PLAYWRIGHT_PROXY": gateway,
            "NO_PROXY": "localhost,127.0.0.1",
        }
        container = client.containers.run(
            image,
            ["sleep", str(lifetime)],
            network=net.name,
            detach=True,
            user="1001:1001",
            labels=labels,
            mem_limit="3g",
            shm_size="512m",
            tmpfs={"/tmp": "rw,exec,nosuid,size=2g,mode=1777"},
            environment=env,
            **LIMITS,
        )
        stack.callback(container.remove, force=True, v=True)
        yield Box(container, gateway, proxy)


def reap():
    client = docker.from_env()
    try:
        for is_container, resource in ((True, client.containers), (False, client.networks)):
            params = {"all": True} if is_container else {}
            for item in resource.list(filters={"label": "aa.sandbox=1"}, **params):
                labels = item.attrs.get("Labels") or getattr(item, "labels", {})
                if int(labels.get("aa.expires", "9999999999")) < time.time():
                    if is_container:
                        item.remove(force=True, v=True)
                    else:
                        item.remove()
    finally:
        client.close()
