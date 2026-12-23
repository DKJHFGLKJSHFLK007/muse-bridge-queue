#!/usr/bin/env python3
"""Muse Windows 直驱桥 — Windows 本地 Agent v1.0.0.

Python 3 标准库 only，无第三方依赖。Windows 就绪。
工作方式：只出站轮询，不开入站端口，不监听。取任务 -> 白名单校验 -> 执行
-> 按 request_id 回传结果。SPEC 见 SPEC.md v1.0.0。

白名单（冻结）：echo、write_file、run_python、codex_task。
codex_task 固定调用：
  codex exec --sandbox workspace-write -c approval_policy="never" [--model <model>] <prompt>
  （Codex 0.174.0 起 exec 不再接受 --ask-for-approval，-c approval_policy="never" 为等价写法）
工作目录 = payload.worktree。默认禁止 --dangerously-bypass-approvals-and-sandbox /
--yolo / danger-full-access；这三个串只出现在拒绝清单里，绝不进入执行命令。

默认配置路径（Windows）：%USERPROFILE%\\muse-bridge\\config.json
默认工作目录（Windows）：%USERPROFILE%\\muse-bridge\\workdir

用法：
  python agent.py [--config <path>] [--rounds N] [--once]
  --rounds N : 最多跑 N 轮轮询后退出（测试用）；缺省为一直跑。
  --once     : 只取一条任务（无任务则退出），供计划任务调试用。
"""
import argparse
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

VERSION = "1.0.0"
OUTPUT_LIMIT = 2000
# 危险旗标：只允许出现在拒绝逻辑里，绝不进入执行命令。
FORBIDDEN_FLAGS = ("--dangerously-bypass-approvals-and-sandbox", "--yolo",
                   "danger-full-access")
FORBIDDEN_PAYLOAD_KEYS = ("extra_args", "flags", "args", "command")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

HOME = pathlib.Path.home()
BRIDGE_DIR = HOME / "muse-bridge"
DEFAULT_CONFIG = BRIDGE_DIR / "config.json"
DEFAULT_WORKDIR = BRIDGE_DIR / "workdir"


def load_config(path):
    cfg = {}
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8-sig") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            raise ValueError(f"config is not a JSON object: {path}")
    cfg.setdefault("queue_base_url", "http://127.0.0.1:8765")
    cfg.setdefault("token", "")
    cfg.setdefault("workdir", str(DEFAULT_WORKDIR))
    cfg.setdefault("poll_interval_seconds", 5)
    cfg.setdefault("agent_id", platform.node() or "unknown")
    cfg.setdefault("codex_path", "codex")
    cfg.setdefault("worktree_roots", [str(HOME)])
    return cfg


class Queue:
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
        except (urllib.error.URLError, OSError, TimeoutError):
            return 0, None


def _inside_roots(path, roots):
    """worktree 必须落在任一允许根目录内（Windows 下不区分大小写比较）。"""
    p = os.path.normcase(os.path.abspath(str(path)))
    for root in roots:
        r = os.path.normcase(os.path.abspath(os.path.expandvars(str(root))))
        if p == r or p.startswith(r + os.sep):
            return True
    return False


def execute(task, cfg, workdir):
    """返回 (status, output)。status 只取 done / failed。"""
    action = task.get("action", "")
    payload = task.get("payload") or {}
    if not isinstance(payload, dict):
        return "failed", "rejected: payload must be a JSON object"

    if action == "echo":
        return "done", str(payload.get("text", ""))[:OUTPUT_LIMIT]

    if action == "write_file":
        name = str(payload.get("name", ""))
        content = str(payload.get("content", ""))
        if not name or name in (".", "..") or "/" in name or "\\" in name \
                or ":" in name or name != pathlib.Path(name).name:
            return "failed", f"rejected: unsafe file name {name!r} (basename only)"
        if any(ord(c) < 32 for c in name):
            return "failed", "rejected: unsafe file name (control characters)"
        if len(content) > 100000:
            return "failed", "rejected: content_too_large (max 100000 chars)"
        try:
            workdir.mkdir(parents=True, exist_ok=True)
            (workdir / name).write_text(content, encoding="utf-8")
        except OSError as e:
            return "failed", f"write failed: {e}"
        return "done", f"wrote {name} ({len(content)} chars)"

    if action == "run_python":
        code = str(payload.get("code", ""))
        if len(code) > 10000:
            return "failed", "rejected: code_too_large (max 10000 chars)"
        try:
            p = subprocess.run([sys.executable, "-c", code],
                               capture_output=True, text=True, timeout=15)
        except subprocess.TimeoutExpired:
            return "failed", "timeout: run_python exceeded 15s"
        except OSError as e:
            return "failed", f"run_python failed to start: {e}"
        out = (p.stdout + p.stderr).strip()[:OUTPUT_LIMIT]
        return ("done" if p.returncode == 0 else "failed"), out

    if action == "codex_task":
        for key in FORBIDDEN_PAYLOAD_KEYS:
            if key in payload:
                return "failed", f"rejected: unexpected payload key {key!r}"
        prompt = payload.get("prompt", "")
        worktree = payload.get("worktree", "")
        if not isinstance(prompt, str) or not prompt.strip():
            return "failed", "rejected: prompt is required"
        if len(prompt) > 8000:
            return "failed", "rejected: prompt_too_large (max 8000 chars)"
        if not isinstance(worktree, str) or not worktree:
            return "failed", "rejected: worktree is required"
        timeout = payload.get("timeout_seconds", 300)
        if not isinstance(timeout, int) or isinstance(timeout, bool) \
                or timeout < 10 or timeout > 300:
            return "failed", "rejected: timeout_seconds must be an integer in 10..300"
        model = payload.get("model")
        if model is not None and (not isinstance(model, str) or not MODEL_RE.match(model)):
            return "failed", "rejected: invalid model name"
        codex_path = cfg.get("codex_path") or "codex"
        resolved = shutil.which(codex_path) if os.sep not in str(codex_path) \
            else (str(codex_path) if os.path.exists(codex_path) else None)
        if not resolved:
            return "failed", (f"codex_not_found: Codex CLI not found ({codex_path}); "
                               "install Codex CLI and sign in first")
        if not os.path.isdir(worktree):
            return "failed", f"worktree_not_found: {worktree}"
        if not _inside_roots(worktree, cfg.get("worktree_roots") or [str(HOME)]):
            return "failed", f"worktree_not_allowed: {worktree} is outside worktree_roots"
        cmd = [resolved, "exec", "--sandbox", "workspace-write",
               "-c", 'approval_policy="never"',
               "-c", 'model_reasoning_effort="medium"']
        if model:
            cmd += ["--model", model]
        cmd.append(prompt)
        try:
            p = subprocess.run(cmd, cwd=worktree, capture_output=True,
                               text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return "failed", f"timeout: codex_task exceeded {timeout}s"
        except OSError as e:
            return "failed", f"codex_task failed to start: {e}"
        out = (p.stdout + p.stderr).strip()[:OUTPUT_LIMIT]
        return ("done" if p.returncode == 0 else "failed"), out

    return "failed", f"rejected: action '{action}' not in allowlist"


LOG_FILE = pathlib.Path(__file__).resolve().parent / "agent.log"


def log(msg):
    line = f"[{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser(description="Muse Windows bridge agent v" + VERSION)
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--rounds", type=int, default=None,
                    help="max poll rounds then exit (testing); default: run forever")
    ap.add_argument("--once", action="store_true",
                    help="fetch at most one task then exit")
    args = ap.parse_args()
    cfg = load_config(args.config)
    if not cfg.get("token"):
        print("ERROR: no token in config (config.json token is empty). "
              "Run install.ps1 first, or set token in config.", file=sys.stderr)
        return 2
    workdir = pathlib.Path(os.path.expandvars(str(cfg["workdir"])))
    workdir.mkdir(parents=True, exist_ok=True)
    poll = int(cfg.get("poll_interval_seconds", 5))
    poll = max(1, min(60, poll))
    q = Queue(cfg["queue_base_url"], cfg["token"])
    log(f"agent v{VERSION} started agent_id={cfg.get('agent_id')} "
        f"queue={cfg['queue_base_url']} workdir={workdir} poll={poll}s")
    rounds = 0
    while True:
        if args.rounds is not None and rounds >= args.rounds:
            break
        rounds += 1
        code, task = q.req("GET", "/tasks/next")
        if code == 0:
            log("queue unreachable, retrying")
            time.sleep(poll)
            continue
        if code in (401, 403):
            log(f"auth failed ({code}); check token in config.json, retrying")
            time.sleep(poll)
            continue
        if code == 204 or not task:
            if args.once:
                break
            time.sleep(poll)
            continue
        rid = task.get("request_id")
        log(f"task {rid} action={task.get('action')} project={task.get('project')}")
        try:
            status, output = execute(task, cfg, workdir)
        except Exception as e:  # noqa: BLE001 - agent must never die on one task
            status, output = "failed", f"agent error: {e}"
        code2, _ = q.req("POST", f"/tasks/{rid}/result",
                         {"status": status, "output": output,
                          "version": VERSION, "agent_id": cfg.get("agent_id")})
        if code2 == 200:
            log(f"task {rid} -> {status}")
        else:
            log(f"task {rid} result post failed (http {code2}); "
                "will be marked failed by timeout if not retried")
        if args.once:
            break
    log("agent stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
