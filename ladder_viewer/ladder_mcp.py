"""ladder_tools를 MCP(stdio) 도구로 내놓는다 — Claude Code(구독) `claude -p --mcp-config`가 부른다.
PLC 쓰기 도구는 없다. 줄마다 JSON-RPC 한 개."""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ladder_tools  # noqa: E402


def _send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    for line in sys.stdin:
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        mid, method = req.get("id"), req.get("method", "")
        if mid is None:            # 알림
            continue
        try:
            if method == "initialize":
                res = {"protocolVersion": req.get("params", {}).get("protocolVersion", "2025-06-18"),
                       "capabilities": {"tools": {}}, "serverInfo": {"name": "ladder", "version": "1.0"}}
            elif method == "tools/list":
                res = {"tools": [{"name": s["name"], "description": s["description"], "inputSchema": s["input_schema"]}
                                 for s in ladder_tools.schemas()]}
            elif method == "tools/call":
                p = req.get("params", {})
                try:
                    out = ladder_tools.call(p.get("name", ""), p.get("arguments") or {})
                    res = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}
                except ladder_tools.ToolError as e:
                    res = {"content": [{"type": "text", "text": f"오류: {e}"}], "isError": True}
                except Exception as e:  # noqa: BLE001
                    res = {"content": [{"type": "text", "text": f"오류: {type(e).__name__}: {e}"}], "isError": True}
            elif method == "ping":
                res = {}
            else:
                _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown {method}"}})
                continue
            _send({"jsonrpc": "2.0", "id": mid, "result": res})
        except Exception as e:  # noqa: BLE001
            _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e),
                                                          "data": traceback.format_exc()[-800:]}})


if __name__ == "__main__":
    main()
