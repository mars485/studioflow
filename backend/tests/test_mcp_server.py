"""Тесты MCP-сервера StudioFlow: протокол, инструменты, read-only, без утечки токена."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

import pytest

SERVER = Path(__file__).resolve().parent.parents[1] / "mcp-server" / "studioflow_mcp.py"
TOKEN = "sf_tok_test-secret-value"


class StubCRM(BaseHTTPRequestHandler):
    seen_headers = {}

    def do_GET(self):
        type(self).seen_headers = dict(self.headers)
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            self.send_response(401)
            self.end_headers()
            return
        if self.path.startswith("/api/v1/machine/deals/"):
            # A hostile redirect must not carry the Bearer token anywhere.
            self.send_response(302)
            self.send_header("Location", "/stolen")
            self.end_headers()
            return
        if self.path.startswith("/api/v1/machine/summary"):
            body = json.dumps({"detail": "boom"}).encode()
            self.send_response(500)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = json.dumps({"ok": True, "path": self.path, "items": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def stub_url():
    server = HTTPServer(("127.0.0.1", 0), StubCRM)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def proc(stub_url):
    process = subprocess.Popen([sys.executable, str(SERVER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env={"STUDIOFLOW_URL": stub_url, "STUDIOFLOW_TOKEN": TOKEN, "PATH": "/usr/bin:/bin"})
    yield process
    process.stdin.close()
    process.terminate()


def rpc(proc, **message):
    proc.stdin.write((json.dumps(message) + "\n").encode())
    proc.stdin.flush()


def response(proc):
    return json.loads(proc.stdout.readline().decode())


def test_initialize_and_tools_list(proc):
    rpc(proc, jsonrpc="2.0", id=1, method="initialize", params={})
    result = response(proc)["result"]
    assert result["protocolVersion"] and result["serverInfo"]["name"] == "studioflow-mcp"
    rpc(proc, jsonrpc="2.0", method="notifications/initialized", params={})
    rpc(proc, jsonrpc="2.0", id=3, method="tools/list")
    tools = response(proc)["result"]["tools"]
    assert {t["name"] for t in tools} >= {"studioflow_deals", "studioflow_deal", "studioflow_clients",
                                          "studioflow_contacts", "studioflow_summary"}
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"


def test_tool_call_reads_crm_with_bearer_token(proc, stub_url):
    rpc(proc, jsonrpc="2.0", id=4, method="tools/call",
        params={"name": "studioflow_deals", "arguments": {"search": "сайт", "limit": 10}})
    result = response(proc)["result"]
    data = json.loads(result["content"][0]["text"])
    assert data["ok"] and "machine/deals" in data["path"] and "search=" in data["path"]
    assert StubCRM.seen_headers["Authorization"] == "Bearer " + TOKEN


def test_unknown_tool_is_error(proc):
    rpc(proc, jsonrpc="2.0", id=5, method="tools/call", params={"name": "studioflow_write_deals", "arguments": {}})
    error = response(proc)["error"]
    assert error["code"] == -32602


def test_api_error_is_tool_error_without_token(proc):
    rpc(proc, jsonrpc="2.0", id=6, method="tools/call", params={"name": "studioflow_summary", "arguments": {}})
    result = response(proc)["result"]
    assert result["isError"] and "boom" not in result["content"][0]["text"]
    assert TOKEN not in json.dumps(result)


def test_redirect_never_carries_the_secret(proc):
    rpc(proc, jsonrpc="2.0", id=7, method="tools/call", params={
        "name": "studioflow_deal", "arguments": {"deal_id": str(uuid4())}})
    result = response(proc)
    assert result["result"]["isError"], result
    text = json.dumps(result)
    assert TOKEN not in text and "перенаправление" in result["result"]["content"][0]["text"]


def test_invalid_token_never_leaks_secret(stub_url):
    process = subprocess.Popen([sys.executable, str(SERVER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE,
                               env={"STUDIOFLOW_URL": stub_url, "STUDIOFLOW_TOKEN": "sf_tok_wrong", "PATH": "/usr/bin:/bin"})
    try:
        process.stdin.write((json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "studioflow_summary", "arguments": {}}}) + "\n").encode())
        process.stdin.flush()
        message = json.loads(process.stdout.readline().decode())
        text = json.dumps(message)
        assert message["result"]["isError"] and "sf_tok_wrong" not in text
    finally:
        process.terminate()


def test_server_requires_environment():
    process = subprocess.run([sys.executable, str(SERVER)], input="", capture_output=True,
                             env={"PATH": "/usr/bin:/bin"})
    assert process.returncode == 2 and b"STUDIOFLOW_URL" in process.stderr
