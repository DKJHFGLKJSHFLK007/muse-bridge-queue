# Muse Windows 直驱桥 — SPEC v1.0.0（冻结版）

- **版本：v1.0.0**（语义化版本，主版.功能.修订）
- **日期：2026-12-11**
- **状态：已冻结（Stage 0 过门）**。本文件冻结后，字段、接口、鉴权、白名单、轮询间隔、重试与去重规则不得边做边改；要改，先升版本并写变更记录。
- **适用范围**：单台 Windows 11 台式机（my-windows-pc，操作者司远一人）、单个操作者、多项目共用同一执行通道。超出此范围（多机、多人并发、完整治理）不在本版范围。
- **架构（一句话）**：Muse 网页聊天（唯一任务入口）→ 云端队列（只收任务、排队、记账、去重、回结果，不执行）→ Windows 本地 Agent（出站轮询取任务，唯一执行者外壳）→ 本机 Codex CLI / Python（在指定 worktree 内执行）→ 结果按 request_id 回传。**4 跳，Windows 零入站端口。**
- **不在本次范围**：Tailscale 直连 Orca（备用路线，不做、不测、不部署）；production services, live websites, or unrelated agent settings。

## 1. 任务记录（队列中的唯一事实源）

字段冻结如下，不增删。`request_id` 由队列发放，全局唯一，生成后永不变更。

| 字段 | 类型 | 规则 |
|---|---|---|
| `request_id` | 字符串 | 队列发放，格式 `req-` + 12 位小写十六进制；全局唯一 |
| `idempotency_key` | 字符串 | 提交方生成，必填，非空；同一键重复提交返回原 `request_id`，不新建任务、不重复执行 |
| `project` | 字符串 | 项目注册名，决定 Agent 使用哪个本地目录与 worktree 根；缺省 `default` |
| `action` | 字符串 | 动作名；Agent 白名单外的值由 Agent 执行时置 `failed` 并注明原因（见 §5） |
| `payload` | JSON 对象 | 动作参数；文件类动作只接受文件名，Agent 侧只取 basename，禁止路径穿越 |
| `status` | 枚举 | `queued`、`running`、`done`、`failed`、`waiting_approval` 五态，只按状态机前进，不回退。`waiting_approval` 为保留态：v1.0.0 的自动路径不产生该态，高风险动作见 §6 |
| `output` | 文本或 null | 执行输出，截断上限 2000 字符；未执行完为 null |
| `version` | 字符串或 null | 交付物语义化版本号；Agent 回传结果时可带，缺省 null |
| `agent_id` | 字符串或 null | 执行该任务的机器名（如 `my-windows-pc`），Agent 回传时带上 |
| `created_at` / `updated_at` | 字符串 | ISO 8601 UTC（`YYYY-MM-DDTHH:MM:SSZ`），队列写入 |
| `started_at` / `finished_at` | 字符串或 null | Agent 取任务 / 回传结果时由队列写入 |

状态机：`queued → running → done | failed`；`queued → waiting_approval` 仅用于未来人工门禁，本版不自动产生；`running` 超过 `task_timeout_seconds`（默认 300 秒）未回传结果，队列在下一次取任务时将其置 `failed`，`output` 写明超时原因，**不自动重跑**。

## 2. 五个接口（冻结）

基础 URL：本地测试版为 `http://127.0.0.1:8765`；生产版为 CloudBase 函数的 HTTPS 地址（部署时由用户在真机阶段批准后填入，**本版不编造 URL**）。

| # | 接口 | 请求 | 成功返回 | 失败返回 |
|---|---|---|---|---|
| 1 | `POST /tasks` 提交 | Header `Authorization: Bearer <token>`；Body `{idempotency_key, project, action, payload}` | 新任务 `201 {request_id, status:"queued", deduped:false}`；重复键 `200 {request_id, status, deduped:true}` | 缺 `idempotency_key` 或 `action` / `payload` 不是对象 → `400 {error}`；无 Token → `401`；错 Token → `403` |
| 2 | `GET /tasks/next` 取下一条 | Header 鉴权 | 最老 `queued` 任务全文，取走时置 `running`；无任务 → `204`（无 Body） | 无 Token → `401`；错 Token → `403` |
| 3 | `POST /tasks/{id}/result` 回传结果 | Header 鉴权；Body `{status:"done"\|"failed", output, version?, agent_id?}` | `200 {ok:true}` | 任务不存在 → `404`；`status` 非 done/failed → `400`；鉴权失败 → `401`/`403` |
| 4 | `GET /tasks/{id}` 查单条 | Header 鉴权 | `200` 任务全文 | 不存在 → `404`；鉴权失败 → `401`/`403` |
| 5 | `GET /health` 健康检查 | 无需鉴权（仅返回存活与版本，不含任何任务数据） | `200 {ok:true, version:"1.0.0", service:"muse-windows-bridge-queue"}` | — |

通用规则：所有返回均为 `application/json; charset=utf-8`；错误体统一为 `{error: "<code>"}`，其中 code 取值 `unauthorized`（401）、`forbidden`（403）、`not_found`（404）、`idempotency_key_required`（400）、`bad_request`（400）。本地测试版为方便浏览器控制台调试，响应附 `Access-Control-Allow-Origin: *` 并处理 `OPTIONS` 预检；**生产版必须把允许源收紧为 `https://example.com`，不许用 `*`**。

## 3. 鉴权方式（冻结）

- 每台 Windows 机器一个独立 Token。Token 由 `install.ps1` 在本机现场生成（32 字符随机串），或由用户自定；**明文只在本机 `config.json` 落盘一次，只存本机文件与云函数环境变量 `BRIDGE_TOKEN`，不进代码仓库、不进聊天记录、不写进交付汇报正文**。
- 所有 `/tasks/*` 接口必须带 `Authorization: Bearer <token>`。无 Token → `401 {error:"unauthorized"}`；错 Token → `403 {error:"forbidden"}`。Token 不正确时服务端不泄露“Token 是否存在、任务是否存在”等任何额外信息。
- 本地测试版 Token 由环境变量 `BRIDGE_TOKEN` 或 `--token` 参数传入；未传入时服务端现场生成一个随机 Token 并打印到标准错误输出一次（仅供本地测试），不写入任何文件。
- Token 轮换：换 Token = 改云函数环境变量 + 改本机 `config.json` 中的 `token` + 重启 Agent；旧 Token 立即失效。轮换步骤见 HANDOVER.md。

## 4. 轮询间隔与超时（冻结）

| 参数 | 默认值 | 说明 |
|---|---|---|
| `poll_interval_seconds` | 5 | Agent 取任务轮询间隔，配置可改，范围 1–60 秒。5 秒是延迟与空转成本的折中：单任务执行以分钟计，5 秒延迟占比 < 2% |
| `task_timeout_seconds` | 300 | 单任务超时。超时置 `failed` 并保留现场，不自动重跑；同一幂等键重试只查结果，不重复执行 |
| `run_python` 超时 | 15 | `run_python` 动作的单次执行超时，超时记 `failed` |
| `codex_task` 超时 | 300 | `codex_task` 动作的单次执行超时，可在 payload 里传 `timeout_seconds`（10–300）调小，不可调大 |
| 提交方结果轮询 | 2 秒 | `submit.py` 默认每 2 秒查一次结果，总等待上限 320 秒（略大于任务超时） |

离线语义（诚实写清）：Windows 关机、断网或 Agent 未运行时，任务在队列里排队，提交方看到 `queued` 与排队位置；恢复后 Agent 自动续取。**不承诺关机执行，不用云端执行冒充本地结果。**

## 5. 执行动作白名单（冻结，第一版只开四类）

Agent 是唯一执行点。服务端提交时**不**按白名单拒单（保持与 v1.0.1 原型一致：白名单外动作入队后由 Agent 置 `failed` 并注明原因，T7 用例即测此行为）；Agent 执行时白名单外一律拒绝，不执行、不猜测、不降级。

| 动作 | payload | 行为 | 限制 |
|---|---|---|---|
| `echo` | `{text: string}` | 原样返回 `text` | 输出截断 2000 字符 |
| `write_file` | `{name: string, content: string}` | 在 Agent `workdir` 内写 UTF-8 文本文件 | `name` 只取 basename：含 `/`、`\`、`.`、`..`、绝对路径、`:`（盘符/ADS）或控制字符一律拒绝；`content` 上限 100000 字符；只写 `workdir` 内，不写别处 |
| `run_python` | `{code: string}` | 用本机 Python `[sys.executable, "-c", code]` 执行（无 shell） | `code` 上限 10000 字符；超时 15 秒；stdout+stderr 合并截断 2000 字符；返回码 0 → `done`，否则 `failed` |
| `codex_task` | `{prompt: string, worktree: string, timeout_seconds?: int, model?: string}` | 把提示词透传给本机 Codex CLI，在指定 worktree 里跑 | 见 §5.1 |

### 5.1 `codex_task` 的硬规则（冻结）

- 调用形式固定为（列表传参，无 shell，不拼接命令字符串）：
  `codex exec --sandbox workspace-write -c approval_policy="never" -c model_reasoning_effort="medium" [--model <model>] <prompt>`，工作目录 = `worktree`。（Codex 0.174.0 起 exec 不再接受 `--ask-for-approval`，`-c approval_policy="never"` 为等价写法；2026-12-12 适配。）调用时 `stdin=subprocess.DEVNULL`：Codex 会读 stdin，后台 Agent 继承的 stdin 无终端会让它一直等输入、直至超时；前台直跑有终端所以 18 秒能回。2026-12-12 补。推理强度键名是 `model_reasoning_effort`，不是 `reasoning_effort`（后者会被 Codex 忽略并警告，分销商仍按默认大写 Medium 拒单）；2026-12-12 03:57 实测通过，`reasoning effort: medium`，tokens 3,073。
- **默认禁止** `--dangerously-bypass-approvals-and-sandbox`、`--yolo`、`danger-full-access`。这三个串只允许出现在 Agent 的“拒绝清单”注释与校验逻辑里，绝不出现在实际执行的命令中。如需放宽，必须由用户在真机阶段逐任务书面批准，另行升版，本版 Agent 收到含这些串的 payload 字段即置 `failed`。
- payload 只接受 `prompt`、`worktree`、`timeout_seconds`、`model` 四个键；出现 `extra_args`、`flags`、`args`、`command` 等键即置 `failed`（`rejected: unexpected payload key`）。
- `prompt` 必填非空，上限 8000 字符；`worktree` 必填，必须是已存在的目录，且必须落在配置 `worktree_roots`（默认 `[%USERPROFILE%]`，Windows 下按不区分大小写比较）之内，否则置 `failed`（`worktree_not_allowed`）。
- Codex 二进制取配置 `codex_path`（默认 `codex`，走 PATH 查找）；找不到时置 `failed`，`output` 必须写明 `codex_not_found: Codex CLI not found (<path>); install Codex CLI and sign in first`，**绝不谎报成功**（T10 用例即测此分支）。
- `model` 可选，须匹配 `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`，否则置 `failed`。
- `timeout_seconds` 可选整数，范围 10–300，缺省 300；超范围置 `failed`。

## 6. 人工门禁（冻结，v1.0.0 的处理）

以下五类动作**一律不自动执行**（与 v1.0.1 一致）：删除文件、覆盖主分支、部署上线、使用或变更任何密钥、对外发送与付款。v1.0.0 的实现方式：

- 白名单里根本没有这五类对应的动作，Agent 收到即按白名单外置 `failed`，不置 `waiting_approval`（`waiting_approval` 为保留态，待未来门禁 Agent 另行立版实现）。
- `codex_task` 的提示词若要求做这五类事，Agent 不做语义审查（本版不承诺能识别提示词里的高风险意图），责任在下单方：下单前自行确认提示词不含这五类。**这一点如实写清，不夸大本版的安全能力。**

## 7. 重试与去重规则（冻结）

1. 提交重试：同一 `idempotency_key` 重复提交（双击、网络重试）返回同一 `request_id`，`deduped:true`，不新建任务、不重复执行。幂等键由提交方生成，缺失 → `400`。
2. 结果查询重试：同一幂等键重试只查结果，不重复执行。
3. Agent 取任务：`GET /tasks/next` 取走最老 `queued` 任务并置 `running`；同一任务不会被两个 Agent 同时取走（服务端加锁，本地版用线程锁，生产版用数据库原子操作）。
4. Agent 回传失败（网络断）：Agent 在下一轮轮询时继续尝试回传未回传的结果；任务在服务端保持 `running` 直至超时（300 秒）后置 `failed`，不自动重跑。
5. 服务端重启：本地版任务持久化到 JSON 文件（见 §8），重启后 `queued`/`running`/`done`/`failed` 状态与结果不丢；`running` 超过 300 秒的任务在重启后首次取任务时按超时置 `failed`。

## 8. 持久化（冻结，本地测试版）

- 本地测试版队列服务把任务持久化到 JSON 文件，默认与 `queue_server.py` 同目录的 `tasks.json`，可用 `--store <路径>` 改；写盘用“写临时文件 + 原子重命名”，进程崩溃不损坏文件。
- 生产版（CloudBase 函数）把任务存在 CloudBase 数据库集合 `muse_bridge_tasks`，按 `idempotency_key` 建唯一索引去重，按 `status` + `created_at` 建索引供取任务查询。**生产版代码随本版交付，但未部署、未实测（见 §10），部署是 Stage 3 的门，由用户在真机阶段批准。**

## 9. 四阶段门禁路线（冻结）

| 阶段 | 做什么 | 过门标准（证据说话） |
|---|---|---|
| Stage 0 | SPEC 冻结（本文件） | 字段、接口、鉴权、白名单、轮询、重试与去重全部写清，不许边做边改口径 |
| Stage 1 | 本地闭环：在 Linux 环境重跑 T1–T10 | 10/10 通过，留 `verify/verify_log.txt` 为证据；有一项不过即不过门 |
| Stage 2 | Windows 就绪打包 | PowerShell 语法静态检查、Windows 路径、换行与编码、无 Linux-only 依赖，留 `verify/windows_check_log.txt`；`pwsh` 在本 Linux 环境不可用，PowerShell 语法检查为静态检查（括号平衡、禁 Linux 路径、禁危险默认旗标），完整语法校验须在 my-windows-pc 真机上用 `powershell -NoProfile -File install.ps1 -WhatIf` 复核，见 HANDOVER.md |
| Stage 3（不由本次交付做） | 真机验证：用户在 my-windows-pc 上按 HANDOVER.md 跑 | 10 项真机验收全过 + 首个真实任务 `6*7=42` 闭环；**本次交付绝不声称“真机已通过”** |
| 阶段 1（v1.0.1 口径，Stage 3 之后） | 单 Agent 跑真实研发任务 | 累计 10 个真实任务，成功率 ≥ 80%，每个任务都能按 `request_id` 查到完整结果；不达标先修稳定性，不扩功能 |

## 10. 生产版（CloudBase）说明与未实测项（诚实写清）

- 生产版队列服务代码在 `server/cloud-function/`：Node.js 20 云函数(CloudBase environment `your-cloudbase-env-id`)，路由与本地版相同的 5 个接口，鉴权、字段、去重规则与本 SPEC 一致，数据库集合 `muse_bridge_tasks`。
- **未部署**：This delivery does not deploy anything or modify production services.`deploy.sh` 只做演练（`node --check`、依赖检查、打印将要执行的部署命令，不实际执行），`rollback.sh` 只打印回滚步骤。真正上云部署留给用户在真机阶段批准，部署后须在云端重跑 T1–T10 才算过门。
- **未实测**：生产版 CloudBase 数据库调用未在真实环境跑过（本次无权动用生产凭据）；本地版 T1–T10 已实测（见 `verify/verify_log.txt`），但原型与本版均在 Linux 环境验证，**PowerShell 调用、Windows 路径、开机自启、休眠唤醒四项未在真机验过**，须在 Stage 3 复验。
- **未实现**：`waiting_approval` 人工门禁流、多机、多人权限、模型主备路由、完整日志审计。以上均不在 v1.0.0 范围。

## 附录：版本沿革

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0.0 | 2026-12-11 | 首版。冻结任务表、5 接口、Bearer Token 鉴权、四动作白名单、5 秒轮询、300 秒超时、去重与重试规则；本地版加 Token 鉴权与 JSON 持久化；新增 `codex_task`（默认安全旗标，禁危险旗标）；新增 T9/T10 验证；CloudBase 生产版代码随附但未部署。 |
