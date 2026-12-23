#!/usr/bin/env python3
"""Muse Windows 直驱桥 — 端到端验证 v1.0.0（T1-T10）.

自带起停：启动本地队列服务（queue_server.py，随机测试 Token、临时 JSON 存储）
与本地 Agent（agent.py，轮询 0.5 秒、临时 workdir），跑完即停，写 verify_log.txt。
用法：python3 verify.py [--keep]   # --keep 保留临时目录供事后检查，缺省删除

T1 队列健康检查可达（无需鉴权）
T2 提交任务，队列发放唯一 request_id
T3 同一幂等键重复提交不产生第二个任务（返回同一 request_id，deduped=true）
T4 结果按 request_id 追踪，状态与输出准确回传
T5 Agent 按任务在本机写入文件（且服务端重启后任务记录仍在，见 T6 内含的重启检查）
T6 执行代码并回传真实输出 print(6*7) -> 42；随后重启服务端再查同一任务，结果仍在
T7 白名单外的动作被 Agent 拒绝（failed，注明 allowlist）
T8 缺幂等键的提交被拒绝（400）
T9 Token 鉴权：无 Token 401、错 Token 403（POST /tasks 与 GET /tasks/next 均测）
T10 codex_task 透传：Codex 不存在时优雅失败，返回明确原因 codex_not_found，不谎报成功
    （实现方式：Agent 的 codex_path 指向一条故意不存在的路径，测“缺 Codex”分支；
     真机上有 Codex 时的透传成功分支在 Stage 3 由 HANDOVER.md 第 8 步验收，不在本脚本内。）
"""
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

VERSION = "1.0.0"
ROOT = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.path.dirname(ROOT)
PORT = 18765
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "verify-" + secrets.token_hex(8)  # 每轮随机生成，仅供本机临时服务
LOG = []


def check(name, cond, detail=""):
    LOG.append(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")
    return bool(cond)


def req(method, path, obj=None, token=TOKEN):
    data = None if obj is None else json.dumps(obj).encode()
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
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


def wait_done(rid, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        _, t = req("GET", f"/tasks/{rid}")
        if t and t.get("status") in ("done", "failed"):
            return t
        time.sleep(0.2)
    return None


def wait_health(timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", "/health", token=None)
        if code == 200 and body and body.get("ok"):
            return True
        time.sleep(0.2)
    return False


def start_server(store_path):
    env = dict(os.environ, BRIDGE_TOKEN=TOKEN)
    p = subprocess.Popen(
        [sys.executable, os.path.join(BRIDGE, "server", "queue_server.py"),
         "--port", str(PORT), "--store", store_path],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p


def start_agent(config_path):
    p = subprocess.Popen(
        [sys.executable, os.path.join(BRIDGE, "agent", "agent.py"),
         "--config", config_path, "--rounds", "200"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p


def main():
    keep = "--keep" in sys.argv
    tmp = tempfile.mkdtemp(prefix="muse-bridge-verify-")
    store = os.path.join(tmp, "tasks.json")
    workdir = os.path.join(tmp, "workdir")
    os.makedirs(workdir, exist_ok=True)
    # T10 用：故意不存在的 Codex 路径，测“缺 Codex 优雅失败”分支。
    missing_codex = os.path.join(tmp, "no-such-codex")
    config = {
        "queue_base_url": BASE, "token": TOKEN, "workdir": workdir,
        "poll_interval_seconds": 0.5, "agent_id": "VERIFY-LINUX",
        "codex_path": missing_codex, "worktree_roots": [tmp],
    }
    config_path = os.path.join(tmp, "config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f)

    server = start_server(store)
    results = []
    try:
        if not wait_health():
            check("T1 queue health", False, "server did not come up")
            print("\n".join(LOG))
            return 1
        agent = start_agent(config_path)
        try:
            # T1
            c, b = req("GET", "/health", token=None)
            results.append(check("T1 queue health", c == 200 and b.get("ok")
                                 and b.get("version") == VERSION))
            # T2
            c, b = req("POST", "/tasks", {"idempotency_key": "verify-001",
                                          "project": "demo", "action": "echo",
                                          "payload": {"text": "hello-from-muse"}})
            rid = b["request_id"] if b else None
            results.append(check("T2 submit returns request_id",
                                 c == 201 and bool(rid), f"request_id={rid}"))
            # T3
            c, b2 = req("POST", "/tasks", {"idempotency_key": "verify-001",
                                           "project": "demo", "action": "echo",
                                           "payload": {"text": "hello-from-muse"}})
            results.append(check("T3 dedup same key -> same id, no second task",
                                 c == 200 and b2["request_id"] == rid
                                 and b2["deduped"] is True))
            # T4
            t = wait_done(rid)
            results.append(check("T4 result tracked by request_id",
                                 bool(t) and t["status"] == "done"
                                 and t["output"] == "hello-from-muse",
                                 f"status={t['status'] if t else None}"))
            # T5
            c, b = req("POST", "/tasks", {"idempotency_key": "verify-002",
                                          "project": "demo", "action": "write_file",
                                          "payload": {"name": "proof.txt",
                                                      "content": "muse-drove-this-machine"}})
            t = wait_done(b["request_id"])
            on_disk = os.path.join(workdir, "proof.txt")
            disk_ok = os.path.exists(on_disk) and open(
                on_disk, encoding="utf-8").read() == "muse-drove-this-machine"
            results.append(check("T5 file written by agent",
                                 bool(t) and t["status"] == "done" and disk_ok,
                                 f"{t['output'] if t else None}"))
            # T6 + 持久化：重启服务端再查同一任务，结果仍在
            c, b = req("POST", "/tasks", {"idempotency_key": "verify-003",
                                          "project": "demo", "action": "run_python",
                                          "payload": {"code": "print(6*7)"}})
            rid6 = b["request_id"]
            t = wait_done(rid6)
            ok6 = bool(t) and t["status"] == "done" and t["output"] == "42"
            server.terminate()
            server.wait(timeout=5)
            server = start_server(store)
            persisted = wait_health() and req("GET", f"/tasks/{rid6}")[1]
            ok6 = ok6 and bool(persisted) and persisted.get("output") == "42" \
                and persisted.get("status") == "done"
            results.append(check("T6 code executed, output returned; "
                                 "restart keeps result",
                                 ok6, f"output={t['output'] if t else None}"))
            # T7
            c, b = req("POST", "/tasks", {"idempotency_key": "verify-004",
                                          "project": "demo",
                                          "action": "delete_everything", "payload": {}})
            t = wait_done(b["request_id"])
            results.append(check("T7 non-allowlisted action rejected",
                                 bool(t) and t["status"] == "failed"
                                 and "allowlist" in (t["output"] or "")))
            # T8
            c, b = req("POST", "/tasks", {"project": "demo", "action": "echo",
                                          "payload": {}}, token=TOKEN)
            results.append(check("T8 missing idempotency_key -> 400", c == 400))
            # T9
            c1, _ = req("POST", "/tasks", {"idempotency_key": "verify-009",
                                           "project": "demo", "action": "echo",
                                           "payload": {}}, token=None)
            c2, _ = req("POST", "/tasks", {"idempotency_key": "verify-009",
                                           "project": "demo", "action": "echo",
                                           "payload": {}}, token="wrong-token")
            c3, _ = req("GET", "/tasks/next", token=None)
            c4, _ = req("GET", "/tasks/next", token="wrong-token")
            results.append(check("T9 auth: no token 401, wrong token 403",
                                 c1 == 401 and c2 == 403 and c3 == 401 and c4 == 403,
                                 f"POST no/wrong={c1}/{c2} NEXT no/wrong={c3}/{c4}"))
            # T10
            c, b = req("POST", "/tasks", {"idempotency_key": "verify-010",
                                          "project": "demo", "action": "codex_task",
                                          "payload": {"prompt": "print hello",
                                                      "worktree": tmp}})
            t = wait_done(b["request_id"])
            results.append(check("T10 codex_task without Codex fails gracefully",
                                 bool(t) and t["status"] == "failed"
                                 and "codex_not_found" in (t["output"] or "")
                                 and t["status"] != "done",
                                 f"{t['output'] if t else None}"))
        finally:
            agent.terminate()
            try:
                agent.wait(timeout=5)
            except subprocess.TimeoutExpired:
                agent.kill()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        if not keep:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print(f"kept temp dir: {tmp}")

    total = f"TOTAL: {sum(results)}/{len(results)} passed"
    print("\n".join(LOG))
    print(total)
    with open(os.path.join(ROOT, "verify_log.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(LOG) + f"\n{total}\n")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
