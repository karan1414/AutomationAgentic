"""Check the shipped agent image, not just the in-process Python adapter."""

import json
import os

import pytest

from packages.core import Scenario, Snapshot
from packages.runtime.intelligence import IsolatedAgent
from packages.runtime.sandbox import AGENT, sandbox, upload

pytestmark = pytest.mark.skipif(not os.getenv("CHECK_IMAGE"), reason="requires built agent image")
PROJECT = dict(
    provider="playwright",
    language="typescript",
    staging_url="https://example.org",
    mcp_config={"profile": "managed-playwright"},
)


def test_snapshot_retrieval_in_image(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_API_KEY", "synthetic")
    monkeypatch.setenv("HERMES_MODEL", "mock")
    (tmp_path / "login.ts").write_text("export function signIn() {}")
    result = IsolatedAgent(PROJECT, {}).retrieve(
        Snapshot(tmp_path, "a" * 40), "reuse helpers", Scenario("test_case", "Sign in")
    )
    assert "function signIn" in result


def test_image_runs_hermes_with_a_local_provider():
    with sandbox(AGENT, []) as box:
        # Provider binds only to this container's loopback. No public listener.
        server = """
from http.server import BaseHTTPRequestHandler,HTTPServer
import json
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert not req.get('tools')
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.end_headers()
        delta={'role':'assistant','content':json.dumps({
            'text':'Create a new suite.', 'framework':'No framework found',
            'test_folders':[], 'reusable_helpers':[], 'conflicts':[],
        })}
        chunk={'id':'mock','model':'mock','created':12,'object':'chat.completion.chunk',
               'choices':[{'index':0,'delta':delta,'finish_reason':'stop'}]}
        self.wfile.write(('data: '+json.dumps(chunk)+'\\n\\ndata: [DONE]\\n\\n').encode())
HTTPServer(('127.0.0.1',8543),Handler).serve_forever()
"""
        box.container.exec_run(["python", "-c", server], detach=True)
        model = dict(
            HERMES_API_KEY="synthetic",
            HERMES_MODEL="mock",
            HERMES_BASE_URL="http://127.0.0.1:8543/v1",
        )
        payload = dict(model=model, project=PROJECT, credentials={}, sha="b" * 40, action="analyse")
        upload(box.container, {"input.json": json.dumps(payload), "repo/README.md": "New project"})
        assert box.execute(["python", "-m", "packages.runtime.bridge"], cwd="/app") == 0
        response = json.loads(box.run(["cat", "/tmp/result.json"], cwd="/app"))
        assert "Create a new suite." in response["result"]["proposed_rules"]
        assert response["result"]["findings"]["framework"] == "No framework found"
