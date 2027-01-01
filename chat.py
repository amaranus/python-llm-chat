#!/usr/bin/env python3
"""A tiny terminal chat for a running openai compatible server (start it with run-<model>.bat / run-<model>.sh first).

    python chat.py [--port 8080] [--think none|low|medium|high] [--mcp mcp.json] [--api-key KEY]

Type a message and press Enter.  /image <path> attaches a picture to your next message (when the server was set up
with images), /think <none|low|medium|high> sets how long the model thinks first, /reset starts a new conversation,
/mcp manages MCP servers (connect, disconnect, list, status, call), /quit leaves.  Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request

from mcp import MCPManager

try:
    import arabic_reshaper
    from bidi.algorithm import get_display
except ImportError:
    arabic_reshaper = None
    get_display = None


def _has_arabic(text):
    return any(
        "\u0600" <= c <= "\u06ff"
        or "\u0750" <= c <= "\u077f"
        or "\ufb50" <= c <= "\ufdff"
        or "\ufe70" <= c <= "\ufeff"
        for c in text
    )


def display_text(text):
    """Make Arabic render connected and in visual order on non-bidi terminals."""
    if not arabic_reshaper or not get_display:
        return text
    if not _has_arabic(text):
        return text
    return "\n".join(
        get_display(arabic_reshaper.reshape(line)) if _has_arabic(line) else line
        for line in text.split("\n")
    )


class ReasoningError(RuntimeError):
    """The server rejected the reasoning level; .supported lists the levels it accepts."""

    def __init__(self, message, supported=None):
        super().__init__(message)
        self.supported = supported or []


def _http_error(e):
    """Turn an urllib HTTPError into a readable message that includes the server's text."""
    try:
        body = e.read().decode("utf-8", "replace")
    except Exception:
        body = ""
    detail = body.strip()
    try:
        err = json.loads(body).get("error", body)
        if isinstance(err, dict):
            err = err.get("message", err)
        detail = str(err).strip()
    except (json.JSONDecodeError, AttributeError):
        pass
    return f"HTTP {e.code} {e.reason}" + (f": {detail}" if detail else "")


def stream(url, messages, think, max_tokens, tools=None, api_key=None):
    body = {
        "model": "openai",
        "messages": messages,
        "stream": True,
        "max_tokens": max_tokens,
    }
    # think=None means "do not send reasoning_effort, let the server decide".
    if think:
        body["reasoning_effort"] = think
    if tools:
        body["tools"] = tools
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=3600)
    except urllib.error.HTTPError as e:
        msg = _http_error(e)
        found = re.search(r"supported levels?\s*:\s*([\w,\s]+)", msg, re.I)
        supported = [s.strip() for s in found.group(1).split(",")] if found else []
        if "reasoning" in msg.lower():
            raise ReasoningError(msg, supported) from None
        raise RuntimeError(msg) from None
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"cannot reach {url} ({e.reason}) - is the server running?"
        ) from None
    with resp as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if payload == "[DONE]":
                break
            try:
                event = json.loads(payload)
            except json.JSONDecodeError:
                # Ignore non-JSON SSE data rather than crashing the chat.
                continue

            # Some OpenAI-compatible servers/proxies send an error event.
            if event.get("error"):
                err = event["error"]
                if isinstance(err, dict):
                    err = err.get("message", err)
                raise RuntimeError(f"API error: {err}")

            # Usage/final events can have choices=[]; they contain no token delta.
            choices = event.get("choices") or []
            if not choices:
                continue
            d = choices[0].get("delta") or {}
            yield (
                d.get("reasoning_content") or "",
                d.get("content") or "",
                d.get("tool_calls") or [],
            )


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument(
        "--think",
        default=None,
        metavar="LEVEL",
        help="reasoning level for the model: none, low, medium, high, xhigh, ... "
        "(whatever your server's chat template supports; default = server default)",
    )
    ap.add_argument("--no-think", action="store_true", help="same as --think none")
    ap.add_argument("--max-tokens", type=int, default=4096)
    ap.add_argument(
        "--mcp",
        metavar="CONFIG",
        nargs="?",
        const="mcp.json",
        help="path to mcp.json config file (default: mcp.json)",
    )
    ap.add_argument(
        "--api-key",
        default=os.environ.get("OPENAI_API_KEY"),
        help="API key sent as 'Authorization: Bearer <key>' (default: $OPENAI_API_KEY)",
    )
    a = ap.parse_args()
    for io in (sys.stdout, sys.stderr):
        try:
            io.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError, ValueError:
            pass
    url = f"http://{a.host}:{a.port}/v1/chat/completions"
    gray, reset = ("\033[90m", "\033[0m") if sys.stdout.isatty() else ("", "")
    messages, pending = [], []
    think = "none" if a.no_think else a.think
    think_shown = think or "server default"
    mcp = MCPManager(a.mcp)
    if mcp.config_path:
        mcp.load_config()
    print(
        f"Openai compatible chat ({url}).  /image <path> = attach a picture, /think <level> (now: {think_shown}), "
        f"/reset = new conversation, /mcp = manage MCP servers, /quit = leave."
    )
    while True:
        try:
            user = input("\nyou> ").strip()
        except EOFError, KeyboardInterrupt:
            print()
            mcp.stop_all()
            return 0
        if user in ("/quit", "/exit"):
            mcp.stop_all()
            return 0
        if user == "/reset":
            messages, pending = [], []
            print("(new conversation)")
            continue
        if user.startswith("/think"):
            level = user[6:].strip().lower()
            if level in ("", "default", "server"):
                think = None
            elif re.fullmatch(r"[\w-]+", level):
                think = level
            else:
                print("(usage: /think none|low|medium|high|xhigh|<server level>, or /think default)")
                continue
            think_shown = think or "server default"
            print(f"(thinking: {think_shown})")
            continue
        if user.startswith("/image"):
            path = user[6:].strip().strip('"').strip("'")
            if not os.path.isfile(path):
                print(f"(no such file: {path or '?'} - usage: <path to a picture>)")
                continue
            mime = mimetypes.guess_type(path)[0] or "image/jpeg"
            data = base64.b64encode(open(path, "rb").read()).decode()
            pending.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{data}"},
                }
            )
            print(
                f"(picture attached: {os.path.basename(path)} - now type your question)"
            )
            continue
        if user.startswith("/mcp"):
            parts = user[4:].strip().split(maxsplit=2)
            cmd = parts[0].lower() if parts else ""
            arg = parts[1] if len(parts) > 1 else ""
            rest = parts[2] if len(parts) > 2 else ""
            if cmd in ("connect", "disconnect"):
                if not arg:
                    print(f"(usage: /mcp {cmd} <server-name>)")
                    continue
                if cmd == "connect":
                    mcp.connect(arg)
                else:
                    mcp.disconnect(arg)
            elif cmd == "list":
                mcp.list_servers()
            elif cmd == "tools":
                mcp.list_tools(arg or None)
            elif cmd == "call":
                if not arg or not rest:
                    print("(usage: /mcp call <server> <tool> [json-args])")
                    continue
                tool_name, _, args_str = rest.partition(" ")
                try:
                    args = json.loads(args_str) if args_str.strip() else {}
                except json.JSONDecodeError:
                    print("(mcp: invalid JSON arguments)")
                    continue
                result = mcp.call_tool(arg, tool_name, args)
                print(
                    f"(mcp result: {display_text(json.dumps(result, ensure_ascii=False)[:500])})"
                )
            elif cmd == "status":
                if not mcp.servers:
                    print("(mcp: no servers connected)")
                else:
                    for name, srv in mcp.servers.items():
                        print(f"  {name}: {len(srv.tools)} tools")
            elif cmd == "reload":
                mcp.load_config()
                print(f"(mcp: config reloaded from {mcp.config_path})")
            else:
                print(
                    "(mcp commands: connect <name>, disconnect <name>, list, tools [server], "
                    "call <server> <tool> [json], status, reload)"
                )
            continue
        if not user:
            continue
        if pending:
            messages.append(
                {"role": "user", "content": [*pending, {"type": "text", "text": user}]}
            )
            pending = []
        else:
            messages.append({"role": "user", "content": user})
        tools = []
        for srv in mcp.servers.values():
            for t in srv.tools:
                tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": f"{srv.name}__{t['name']}",
                            "description": t.get("description", ""),
                            "parameters": t.get(
                                "inputSchema", {"type": "object", "properties": {}}
                            ),
                        },
                    }
                )
        fallbacks = 0
        while True:
            answer, n, t0 = [], 0, time.time()
            print("model> ", end="", flush=True)
            try:
                in_think = False
                tool_calls = {}
                suppressed, arabic_buffered = [], False
                for reasoning, content, tc in stream(
                    url, messages, think, a.max_tokens, tools or None, a.api_key
                ):
                    if reasoning:
                        if not in_think:
                            print(gray, end="")
                            in_think = True
                        print(reasoning, end="", flush=True)
                    if content:
                        if in_think:
                            print(reset + "\n", end="")
                            in_think = False
                        answer.append(content)
                        if _has_arabic(content):
                            arabic_buffered = True
                        if arabic_buffered:
                            suppressed.append(content)
                        else:
                            print(content, end="", flush=True)
                    for call in tc:
                        idx = call.get("index", 0)
                        if idx not in tool_calls:
                            tool_calls[idx] = {"id": "", "name": "", "arguments": ""}
                        if call.get("id"):
                            tool_calls[idx]["id"] = call["id"]
                        fn = call.get("function", {})
                        if fn.get("name"):
                            tool_calls[idx]["name"] = fn["name"]
                        if fn.get("arguments"):
                            tool_calls[idx]["arguments"] += fn["arguments"]
                    n += 1
                if suppressed:
                    print(display_text("".join(suppressed)), end="", flush=True)
                if in_think:
                    print(reset, end="")
            except ReasoningError as e:
                # The chat template of this model does not know this level; fall back once.
                print(f"\n(reasoning level '{think_shown}' not accepted: {e})")
                fallbacks += 1
                if e.supported:
                    print(f"(this server supports: none, {', '.join(e.supported)})")
                    think = "none" if "none" in e.supported else e.supported[0]
                elif think is None:
                    think = "none"
                else:
                    think = None
                if fallbacks > 2:
                    print("(giving up on reasoning levels - start the server with a supported template)")
                    messages.pop()
                    break
                think_shown = think or "server default"
                print(f"(retrying with thinking: {think_shown})")
                continue
            except (OSError, RuntimeError) as e:
                print(f"\n(request failed at {url}: {e})")
                messages.pop()
                break
            dt = time.time() - t0
            print(f"\n{gray}[{n} chunks in {dt:.1f} s]{reset}")
            if tool_calls:
                assistant_msg = {
                    "role": "assistant",
                    "content": "".join(answer) or None,
                    "tool_calls": [],
                }
                for idx in sorted(tool_calls):
                    tc = tool_calls[idx]
                    assistant_msg["tool_calls"].append(
                        {
                            "id": tc["id"] or f"call_{idx}",
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": tc["arguments"],
                            },
                        }
                    )
                messages.append(assistant_msg)
                for idx in sorted(tool_calls):
                    tc = tool_calls[idx]
                    full_name = tc["name"]
                    server_name, _, tool_name = full_name.partition("__")
                    try:
                        args = json.loads(tc["arguments"]) if tc["arguments"] else {}
                    except json.JSONDecodeError:
                        args = {}
                    print(
                        f"\n{gray}[calling {full_name}({json.dumps(args, ensure_ascii=False)[:100]})]{reset}"
                    )
                    result = mcp.call_tool(server_name, tool_name, args)
                    result_text = ""
                    if isinstance(result, dict):
                        content = result.get("content", [])
                        if isinstance(content, list):
                            result_text = " ".join(
                                c.get("text", "")
                                for c in content
                                if isinstance(c, dict)
                            )
                        elif isinstance(content, str):
                            result_text = content
                        if not result_text and result.get("error"):
                            result_text = str(result["error"])
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"] or f"call_{idx}",
                            "content": result_text,
                        }
                    )
                continue
            messages.append({"role": "assistant", "content": "".join(answer)})
            break


if __name__ == "__main__":
    sys.exit(main())
