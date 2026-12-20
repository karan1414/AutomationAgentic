"""Local fixtures. Never point these helpers at a user's repository or account."""

import subprocess
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shutil import copy2, copytree
from threading import Thread

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE.parents[1] / "packages" / "generation" / "template"
LOGIN_HTML = (HERE / "login.html").read_text(encoding="utf-8")
USERNAME = "sample-user"
PASSWORD = "sample-pass"


@contextmanager
def login_site(html: str = LOGIN_HTML):
    """Serve a self-contained test page on an ephemeral loopback port."""
    body = html.encode("utf-8")

    class Login(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Login) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def make_repo(root: Path, brownfield: bool) -> Path:
    """Build and commit a test repository in an empty temporary directory."""
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("Fixture requires an empty repository directory")
    (root / "README.md").write_text("# Fixture store\n", encoding="utf-8")
    if brownfield:
        for name in ("package.json", "package-lock.json", "tsconfig.json", "playwright.config.ts"):
            copy2(TEMPLATE / name, root / name)
        copytree(HERE / "brownfield", root, dirs_exist_ok=True)

    def git(*args: str):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Automation fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgSign=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            cwd=root,
            check=True,
            capture_output=True,
        )

    git("init", "-b", "main")
    git("add", ".")
    git("commit", "-m", "Seed test repository")
    return root
