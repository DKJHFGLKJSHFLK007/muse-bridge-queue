#!/usr/bin/env python3
"""Muse Windows 直驱桥 — 本地队列服务（测试版） v1.0.0.

Stdlib only. 与 SPEC.md v1.0.0 一致的 5 个接口：
  POST /tasks            提交（Bearer 鉴权，幂等键去重）
  GET  /tasks/next       取最老 queued 任务并置 running；无任务 204
  POST /tasks/<id>/result  回传结果
  GET  /tasks/<id>       查单条
  GET  /health           健康检查（无需鉴权，仅存活与版本）

与 v1.0.1 原型的区别：加 Bearer Token 鉴权（无 Token 401、错 Token 403），
任务持久化到 JSON 文件（写临时文件 + 原子重命名），重启不丢任务；
running 超 300 秒未回传，取任务时置 failed（不自动重跑）。

用法：
  BRIDGE_TOKEN=<token> python3 queue_server.py [--host 127.0.0.1] [--port 8765] [--store tasks.json]
未传 Token 时现场生成随机 Token 并打印到 stderr 一次（仅供本地测试）。
生产版见 server/cloud-function/（未部署）。
"""
import argparse
import json
import os
import secrets
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

VERSION = "1.0.0"
TASK_TIMEOUT_SECONDS = 300
OUTPUT_LIMIT = 2000


def utcnow():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Store:
    """线程安全 + JSON 文件持久化的任务库。"""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.tasks = {}
        self.by_idem = {}
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            self.tasks = data.get("tasks", {})
            self.by_idem = data.get("by_idem", {})
        except (OSError, ValueError) as e:
            print(f"store load failed ({self.path}): {e}", file=sys.stderr)
            self.tasks, self.by_idem = {}, {}

    def _save_locked(self):
        tmp = self.path + ".tmp"
        data = {"tasks": self.tasks, "by_idem": self.by_idem}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def sweep_stale_running(self):
        """running 超 300 秒未回传 -> failed（不自动重跑）。返回被置失败的数量。"""
        now = time.time()
        changed = 0
        for t in self.tasks.values():
            if t["status"] != "running":
                continue
            started = t.get("_started_epoch")
            if started and now - started > TASK_TIMEOUT_SECONDS:
                t["status"] = "failed"
                t["output"] = "timeout: no result within 300s (task_timeout_seconds=300)"
                t["finished_at"] = utcnow()
                t["updated_at"] = utcnow()
                t.pop("_started_epoch", None)
                changed += 1
        if changed:
            self._save_locked()
        return changed


STORE = None
TOKEN = None


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None):
        body = b"" if obj is None else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _auth_ok(self):
        """返回 (ok, error_code, http_status)。"""
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return False, "unauthorized", 401
        if auth[len("Bearer "):].strip() != TOKEN:
            return False, "forbidden", 403
        return True, None, None

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            obj = json.loads(raw or b"{}")
        except ValueError:
            return None
        return obj if isinstance(obj, dict) else None

    def do_OPTIONS(self):
        self._send(204)

    def do_GET(self):
        p = urlparse(self.path).path
        if p == "/health":
            return self._send(200, {"ok": True, "version": VERSION,
                                    "service": "muse-windows-bridge-queue"})
        ok, err, code = self._auth_ok()
        if not ok:
            return self._send(code, {"error": err})
        if p == "/tasks/next":
            with STORE.lock:
                STORE.sweep_stale_running()
                for t in STORE.tasks.values():
                    if t["status"] == "queued":
                        t["status"] = "running"
                        t["started_at"] = utcnow()
                        t["updated_at"] = utcnow()
                        t["_started_epoch"] = time.time()
                        STORE._save_locked()
                        return self._send(200, {k: v for k, v in t.items()
                                                if not k.startswith("_")})
            return self._send(204)
        if p.startswith("/tasks/"):
            rid = p.split("/")[2] if len(p.split("/")) > 2 else ""
            with STORE.lock:
                t = STORE.tasks.get(rid)
            if not t:
                return self._send(404, {"error": "not_found"})
            return self._send(200, {k: v for k, v in t.items() if not k.startswith("_")})
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        p = urlparse(self.path).path
        ok, err, code = self._auth_ok()
        if not ok:
            return self._send(code, {"error": err})
        if p == "/tasks":
            d = self._body()
            if d is None:
                return self._send(400, {"error": "bad_request"})
            key = d.get("idempotency_key")
            if not key or not isinstance(key, str):
                return self._send(400, {"error": "idempotency_key_required"})
            action = d.get("action")
            if not action or not isinstance(action, str):
                return self._send(400, {"error": "bad_request"})
            payload = d.get("payload", {})
            if not isinstance(payload, dict):
                return self._send(400, {"error": "bad_request"})
            with STORE.lock:
                if key in STORE.by_idem:
                    t = STORE.tasks[STORE.by_idem[key]]
                    return self._send(200, {"request_id": t["request_id"],
                                            "status": t["status"], "deduped": True})
                rid = "req-" + uuid.uuid4().hex[:12]
                now = utcnow()
                t = {"request_id": rid, "idempotency_key": key,
                     "project": d.get("project", "default") or "default",
                     "action": action, "payload": payload,
                     "status": "queued", "output": None, "version": None,
                     "agent_id": None, "created_at": now, "updated_at": now,
                     "started_at": None, "finished_at": None}
                STORE.tasks[rid] = t
                STORE.by_idem[key] = rid
                STORE._save_locked()
                return self._send(201, {"request_id": rid, "status": "queued",
                                        "deduped": False})
        if p.startswith("/tasks/") and p.endswith("/result"):
            parts = p.split("/")
            rid = parts[2] if len(parts) > 2 else ""
            d = self._body()
            if d is None:
                return self._send(400, {"error": "bad_request"})
            status = d.get("status")
            if status not in ("done", "failed"):
                return self._send(400, {"error": "bad_request"})
            with STORE.lock:
                t = STORE.tasks.get(rid)
                if not t:
                    return self._send(404, {"error": "not_found"})
                t["status"] = status
                out = d.get("output", "")
                t["output"] = str(out)[:OUTPUT_LIMIT] if out is not None else ""
                if isinstance(d.get("version"), str):
                    t["version"] = d["version"]
                if isinstance(d.get("agent_id"), str):
                    t["agent_id"] = d["agent_id"]
                t["finished_at"] = utcnow()
                t["updated_at"] = utcnow()
                t.pop("_started_epoch", None)
                STORE._save_locked()
                return self._send(200, {"ok": True})
        return self._send(404, {"error": "not_found"})


def main():
    global STORE, TOKEN
    ap = argparse.ArgumentParser(description="Muse Windows bridge queue server v" + VERSION)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--store", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "tasks.json"))
    ap.add_argument("--token", default=os.environ.get("BRIDGE_TOKEN"))
    args = ap.parse_args()
    TOKEN = args.token
    if not TOKEN:
        TOKEN = secrets.token_urlsafe(24)
        print("BRIDGE_TOKEN not set; generated ephemeral token (local test only):",
              TOKEN, file=sys.stderr)
    STORE = Store(args.store)
    print(f"muse-windows-bridge-queue v{VERSION} listening on {args.host}:{args.port} "
          f"store={args.store} tasks={len(STORE.tasks)}", flush=True)
    HTTPServer((args.host, args.port), H).serve_forever()


if __name__ == "__main__":
    main()
