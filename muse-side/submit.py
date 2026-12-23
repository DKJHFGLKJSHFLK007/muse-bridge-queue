#!/usr/bin/env python3
"""Muse Windows 直驱桥 — Muse 侧提交器 v1.0.0.

Muse（网页聊天里的 L）这边用的：发任务、带幂等键、按 request_id 轮询结果。
Stdlib only。Token 从 --token 或环境变量 BRIDGE_TOKEN 取，绝不打印 Token，
绝不写进任何文件。

用法示例：
  export BRIDGE_TOKEN=<现场生成的 Token>
  export BRIDGE_QUEUE_URL=https://<你的 CloudBase 函数地址>   # 缺省为本地测试地址
  python3 submit.py --action echo --text "hello-from-muse"
  python3 submit.py --action run_python --code "print(6*7)"
  python3 submit.py --action write_file --name proof.txt --content "muse-drove-this-machine"
  python3 submit.py --action codex_task --prompt "修掉测试失败" --worktree "C:\\Users\\YourName\\projects\\demo"
  python3 submit.py --action echo --text "x" --no-wait   # 只提交不等待

退出码：0 = done，1 = failed，2 = 超时/提交失败。
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

VERSION = "1.0.0"
DEFAULT_TIMEOUT = 320


class QueueError(Exception):
    pass


class Client:
    def __init__(self, base_url, token):
        self.base = base_url.rstrip("/")
        self.token = token

    def req(self, method, path, obj=None):
        data = None if obj is None else json.dumps(obj).encode()
        r = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + self.token})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                body = json.loads(raw) if raw else None
            except ValueError:
                body = None
            return e.code, body
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise QueueError(f"queue unreachable: {e}")

    def submit(self, idempotency_key, project, action, payload):
        code, body = self.req("POST", "/tasks", {
            "idempotency_key": idempotency_key, "project": project,
            "action": action, "payload": payload})
        if code == 401:
            raise QueueError("auth failed (401): no token — set BRIDGE_TOKEN")
        if code == 403:
            raise QueueError("auth failed (403): wrong token — check BRIDGE_TOKEN")
        if code not in (200, 201):
            raise QueueError(f"submit failed (http {code}): {body}")
        return body

    def get(self, request_id):
        code, body = self.req("GET", f"/tasks/{request_id}")
        if code == 401:
            raise QueueError("auth failed (401): no token — set BRIDGE_TOKEN")
        if code == 403:
            raise QueueError("auth failed (403): wrong token — check BRIDGE_TOKEN")
        if code == 404:
            raise QueueError(f"task not found: {request_id}")
        if code != 200:
            raise QueueError(f"get task failed (http {code}): {body}")
        return body

    def wait(self, request_id, timeout=DEFAULT_TIMEOUT, poll=2):
        t0 = time.time()
        while time.time() - t0 < timeout:
            t = self.get(request_id)
            if t["status"] in ("done", "failed"):
                return t
            time.sleep(poll)
        raise QueueError(f"timeout: no result for {request_id} within {timeout}s")


def build_payload(args):
    if args.payload_json:
        payload = json.loads(args.payload_json)
        if not isinstance(payload, dict):
            raise QueueError("--payload-json must be a JSON object")
        return payload
    if args.action == "echo":
        return {"text": args.text or ""}
    if args.action == "write_file":
        if not args.name:
            raise QueueError("write_file needs --name")
        return {"name": args.name, "content": args.content or ""}
    if args.action == "run_python":
        if args.code is None:
            raise QueueError("run_python needs --code")
        return {"code": args.code}
    if args.action == "codex_task":
        if not args.prompt or not args.worktree:
            raise QueueError("codex_task needs --prompt and --worktree")
        payload = {"prompt": args.prompt, "worktree": args.worktree}
        if args.timeout_seconds:
            payload["timeout_seconds"] = args.timeout_seconds
        if args.model:
            payload["model"] = args.model
        return payload
    return {}


def main():
    ap = argparse.ArgumentParser(description="Muse Windows bridge submitter v" + VERSION)
    ap.add_argument("--base-url", default=os.environ.get(
        "BRIDGE_QUEUE_URL", "http://127.0.0.1:8765"))
    ap.add_argument("--token", default=os.environ.get("BRIDGE_TOKEN", ""))
    ap.add_argument("--project", default="default")
    ap.add_argument("--action", required=True,
                    choices=["echo", "write_file", "run_python", "codex_task"])
    ap.add_argument("--payload-json", default="")
    ap.add_argument("--text", default="")
    ap.add_argument("--name", default="")
    ap.add_argument("--content", default="")
    ap.add_argument("--code", default=None)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--worktree", default="")
    ap.add_argument("--timeout-seconds", type=int, default=None)
    ap.add_argument("--model", default="")
    ap.add_argument("--idempotency-key", default="",
                    help="omit to auto-generate (printed in output)")
    ap.add_argument("--no-wait", action="store_true", help="submit only, do not wait")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--poll-interval", type=float, default=2)
    args = ap.parse_args()
    if not args.token:
        print("ERROR: no token — set BRIDGE_TOKEN env or --token", file=sys.stderr)
        return 2
    try:
        payload = build_payload(args)
    except (QueueError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    key = args.idempotency_key or f"muse-{uuid.uuid4().hex[:12]}"
    client = Client(args.base_url, args.token)
    try:
        res = client.submit(key, args.project, args.action, payload)
    except QueueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    rid = res["request_id"]
    out = {"request_id": rid, "status": res["status"],
           "deduped": res.get("deduped", False), "idempotency_key": key}
    if args.no_wait:
        print(json.dumps(out, ensure_ascii=False))
        return 0
    try:
        task = client.wait(rid, timeout=args.timeout, poll=args.poll_interval)
    except QueueError as e:
        out["error"] = str(e)
        print(json.dumps(out, ensure_ascii=False))
        return 2
    out.update({"status": task["status"], "output": task.get("output"),
                "version": task.get("version"), "agent_id": task.get("agent_id")})
    print(json.dumps(out, ensure_ascii=False))
    return 0 if task["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
