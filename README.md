# muse-bridge-queue

![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)
![Version](https://img.shields.io/badge/version-1.0.0-blue.svg)
![Python](https://img.shields.io/badge/python-3.x-yellow.svg)
![Node](https://img.shields.io/badge/node-20-brightgreen.svg)
![Inbound ports](https://img.shields.io/badge/inbound%20ports-zero-orange.svg)

A lightweight task bridge that lets a cloud AI agent dispatch real work to a
Windows PC — without opening any inbound port on the PC.

A cloud-side queue holds tasks. A small agent running on the Windows machine
polls the queue outbound, executes tasks locally (shell commands, scripts, or
coding-agent jobs such as Codex), and posts results back. The PC stays behind
NAT/firewall the whole time; every connection is outbound.

## Why

Remote agent workflows usually need either a public endpoint on the target
machine, a VPN, or a human relaying messages back and forth. This bridge takes
a different route: a dumb, authenticated queue in the middle.

- **Zero inbound ports** on the Windows PC — polling only
- **Idempotent submission** — every task carries an idempotency key; duplicate
  submissions return the original task instead of running twice
- **Bearer-token auth** on every route, with distinct 401/403 behaviour
- **Two server flavours, one contract** — a local Python queue server for
  development, and a Tencent CloudBase cloud function for production; the
  agent does not care which one it talks to
- **Task types** — generic shell/script tasks and coding-agent tasks

## Architecture

```
Cloud agent ──submit──▶ Queue (CloudBase function / local Python server)
                              │  ▲
                         poll │  │ result
                              ▼  │
Windows agent (agent.py) ── executes locally ──▶ shell / scripts / Codex
```

Five routes, one contract (see `SPEC.md` for the full specification):

| Route | Purpose |
|---|---|
| `GET /bridge/health` | Liveness + version |
| `POST /bridge/tasks` | Submit a task (idempotency key required) |
| `GET /bridge/tasks/next` | Agent polls for the next pending task |
| `POST /bridge/tasks/:id/result` | Agent posts the execution result |
| `GET /bridge/tasks/:id` | Poll a task's status/result |

## Layout

```
agent/            Windows polling agent + PowerShell installer
server/           Local Python queue server
server/cloud-function/  CloudBase (Node.js 20) production queue
muse-side/        Submitter CLI used by the cloud agent
verify/           End-to-end verification script (T1–T10)
SPEC.md           Protocol specification
```

## Quick start (local development)

1. Start the local queue server:

   ```bash
   python3 server/queue_server.py
   ```

   It prints a generated token on first run (or set `BRIDGE_TOKEN`).

2. On the Windows PC, copy `agent/config.example.json` to `config.json`,
   fill in the queue URL and token, then run `agent/install.ps1`
   (registers a logon scheduled task), or run `agent/agent.py` directly.

3. Submit a test task from anywhere:

   ```bash
   python3 muse-side/submit.py --action shell --prompt "echo hello"
   ```

4. Run the verification suite against a running queue:

   ```bash
   python3 verify/verify.py
   ```

## Security notes

- Never commit a real `config.json` or token. Tokens are generated locally at
  install time and are only ever stored on the machines that use them.
- The production cloud function expects `BRIDGE_TOKEN` as an environment
  variable; no credential lives in this repository.
- Keep the allowed-origin setting restrictive in production.

## Status

In daily production use by the maintainer since December 2026, driving a
real Windows workstation: task submission, polling, execution and result
return are verified end-to-end, including restart recovery of the agent.

## License

MIT — see `LICENSE`.

---

中文简介：一个轻量任务桥，让云端 AI 智能体把真实任务下发到一台 Windows
电脑执行，电脑侧零入站端口、只出站轮询。队列支持幂等提交与令牌鉴权，
服务端有本地 Python 版与腾讯云 CloudBase 云函数版两种实现、同一套接口契约，
Windows 侧 agent 负责在本机执行命令、脚本与 Codex 编程任务并回传结果。
