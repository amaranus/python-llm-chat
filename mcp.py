"""MCP (Model Context Protocol) client for chat.py.

Supports stdio and HTTP MCP servers via JSON-RPC 2.0.
Reads server configuration from mcp.json.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import urllib.request


class MCPServer:
    """A single MCP server connection over stdio or HTTP (JSON-RPC 2.0)."""

    def __init__(self, name: str, command: list[str], env: dict[str, str] | None = None,
                 url: str | None = None, headers: dict[str, str] | None = None):
        self.name = name
        self.command = command
        self.env = env or {}
        self.url = url
        self.headers = headers or {}
        self.proc: subprocess.Popen | None = None
        self.tools: list[dict] = []
        self.next_id = 0
        self._lock = threading.Lock()

    def start(self) -> bool:
        if self.url:
            return self._initialize()
        if self.proc and self.proc.poll() is None:
            return True
        try:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env.update(self.env)
            self.proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as e:
            print(f"(mcp: could not start {self.name}: {e})")
            return False
        return self._initialize()

    def _initialize(self) -> bool:
        if self.url:
            init_req = {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "openai-compatible-chat", "version": "1.0"},
                },
            }
            resp, headers = self._http_call(init_req)
            if not resp or "error" in resp:
                return False
            session_id = headers.get("mcp-session-id")
            if session_id:
                self.headers["mcp-session-id"] = session_id
            self._http_call({"jsonrpc": "2.0", "method": "notifications/initialized"})
            return self._list_tools()
        if not self.proc or not self.proc.stdin or not self.proc.stdout:
            return False
        init_req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "openai-compatible-chat", "version": "1.0"},
            },
        }
        if not self._send(init_req):
            return False
        resp = self._recv()
        if not resp or "error" in resp:
            return False
        self._notify({"method": "notifications/initialized"})
        return self._list_tools()

    def _list_tools(self) -> bool:
        req = {"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list", "params": {}}
        if self.url:
            resp, _ = self._http_call(req)
        else:
            if not self._send(req):
                return False
            resp = self._recv()
        if not resp or "error" in resp:
            return False
        self.tools = resp.get("result", {}).get("tools", [])
        return True

    def call_tool(self, tool_name: str, arguments: dict) -> dict:
        req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
        if self.url:
            resp, _ = self._http_call(req)
        else:
            if not self._send(req):
                return {"error": "failed to send request"}
            resp = self._recv()
        if not resp:
            return {"error": "no response"}
        return resp.get("result", resp.get("error", {"error": "unknown error"}))

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()
        self.proc = None
        self.tools = []

    def _next_id(self) -> int:
        with self._lock:
            self.next_id += 1
            return self.next_id

    def _http_call(self, obj: dict, timeout: float = 30.0) -> tuple[dict | None, dict]:
        try:
            data = json.dumps(obj).encode()
            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                       "User-Agent": "openai-compatible-chat/1.0", **self.headers}
            req = urllib.request.Request(self.url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read().decode()
                resp_headers = {k.lower(): v for k, v in r.headers.items()}
                content_type = resp_headers.get("content-type", "")
                if "text/event-stream" in content_type:
                    for line in body.splitlines():
                        if line.startswith("data: "):
                            payload = line[6:].strip()
                            if payload:
                                return json.loads(payload), resp_headers
                    return None, resp_headers
                if not body.strip():
                    return None, resp_headers
                return json.loads(body), resp_headers
        except Exception as e:
            print(f"(mcp: HTTP error for {self.name}: {e})")
            return None, {}

    def _send(self, obj: dict) -> bool:
        if not self.proc or not self.proc.stdin:
            return False
        try:
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()
            return True
        except (BrokenPipeError, OSError):
            return False

    def _recv(self, timeout: float = 30.0) -> dict | None:
        if not self.proc or not self.proc.stdout:
            return None
        result = {}
        def read_line():
            line = self.proc.stdout.readline()
            if line:
                try:
                    result["data"] = json.loads(line)
                except json.JSONDecodeError:
                    pass
        t = threading.Thread(target=read_line, daemon=True)
        t.start()
        t.join(timeout)
        return result.get("data")

    def _notify(self, obj: dict):
        obj["jsonrpc"] = "2.0"
        self._send(obj)


class MCPManager:
    """Manages multiple MCP servers from an mcp.json config."""

    def __init__(self, config_path: str | None = None):
        self.config_path = config_path or self._find_config()
        self.servers: dict[str, MCPServer] = {}
        self.config: dict = {}

    @staticmethod
    def _find_config() -> str | None:
        candidates = ["mcp.json", ".mcp.json", os.path.expanduser("~/.config/mcp/mcp.json")]
        for c in candidates:
            if os.path.isfile(c):
                return c
        return None

    def load_config(self) -> bool:
        if not self.config_path:
            return False
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                self.config = json.load(f)
            return True
        except (OSError, json.JSONDecodeError) as e:
            print(f"(mcp: could not read {self.config_path}: {e})")
            return False

    def connect(self, name: str) -> bool:
        if name in self.servers and (self.servers[name].proc or self.servers[name].url):
            print(f"(mcp: {name} already connected)")
            return True
        servers = self.config.get("mcpServers", {})
        if name not in servers:
            print(f"(mcp: no server named '{name}' in config)")
            return False
        cfg = servers[name]
        srv_type = cfg.get("type", "stdio")
        if srv_type == "http":
            server = MCPServer(name, [], url=cfg.get("url"), headers=cfg.get("headers"))
        else:
            command = [cfg["command"]] + cfg.get("args", [])
            server = MCPServer(name, command, cfg.get("env"))
        if server.start():
            self.servers[name] = server
            print(f"(mcp: connected to {name} ({len(server.tools)} tools))")
            return True
        return False

    def disconnect(self, name: str) -> bool:
        if name not in self.servers:
            print(f"(mcp: {name} is not connected)")
            return False
        self.servers[name].stop()
        del self.servers[name]
        print(f"(mcp: disconnected {name})")
        return True

    def list_servers(self):
        servers = self.config.get("mcpServers", {})
        if not servers:
            print("(mcp: no servers in config)")
            return
        print("(mcp servers:)")
        for name, cfg in servers.items():
            status = "connected" if name in self.servers else "disconnected"
            print(f"  {name} [{status}]: {cfg.get('command', '?')} {' '.join(cfg.get('args', []))}")

    def list_tools(self, name: str | None = None):
        targets = [name] if name else list(self.servers.keys())
        for n in targets:
            if n not in self.servers:
                print(f"(mcp: {n} is not connected)")
                continue
            tools = self.servers[n].tools
            if not tools:
                print(f"(mcp: {n} has no tools)")
                continue
            print(f"(mcp tools from {n}:)")
            for t in tools:
                print(f"  {t['name']}: {t.get('description', '')[:80]}")

    def call_tool(self, server_name: str, tool_name: str, arguments: dict) -> dict:
        if server_name not in self.servers:
            return {"error": f"{server_name} is not connected"}
        return self.servers[server_name].call_tool(tool_name, arguments)

    def stop_all(self):
        for server in self.servers.values():
            server.stop()
        self.servers.clear()
