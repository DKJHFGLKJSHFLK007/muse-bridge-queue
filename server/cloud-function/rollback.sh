#!/bin/bash
# Muse Windows 直驱桥 — 回滚脚本 v1.0.0
# 只打印回滚步骤，不实际执行任何删除。回滚须用户确认后手动执行。
set -euo pipefail
cat <<'EOF'
Muse Windows 直驱桥 v1.0.0 回滚步骤（按顺序做，做完一步勾一步）：

1) 立即失效旧 Token（最快止血，不用删函数）：
     CloudBase 控制台 -> 函数 muse-bridge-queue -> 环境变量
     把 BRIDGE_TOKEN 改成一个新随机值（或删掉），保存。
     旧 Token 立即失效，本机 Agent 与 Muse 侧提交器都会报 401/403。

2) 停本机 Agent（my-windows-pc）：
     powershell -ExecutionPolicy Bypass -File uninstall.ps1
     （删开机自启计划任务与本机 config.json；workdir 默认保留）

3) 下线云函数（如需彻底回滚）：
     CloudBase 控制台 -> 云函数 -> 选中 muse-bridge-queue -> 删除函数。
     注意：删函数不删数据库集合 muse_bridge_tasks。

4) 清数据库（如需彻底回滚）：
     CloudBase 控制台 -> 数据库 -> 集合 muse_bridge_tasks -> 删除集合。
     注意：集合里是任务记录（无密码、无密钥），删前确认无未交付任务。

5) 恢复到部署前状态：
     Other services are unaffected (this bridge is an independent function with its own collection).
     确认 example.com /zhineng/ 仍正常打开即完成。
EOF
