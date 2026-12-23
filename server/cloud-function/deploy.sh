#!/bin/bash
# Muse Windows 直驱桥 — CloudBase 部署演练脚本 v1.0.0
# 只做演练，不实际部署。真正部署须用户在真机阶段批准，并用自己的 CloudBase 登录执行。
# 演练内容：node 语法检查、依赖检查、打印将要执行的部署命令与回滚命令。
set -euo pipefail
cd "$(dirname "$0")"

echo "== Muse Windows 直驱桥 v1.0.0 云端部署演练（DRY RUN，不部署）=="
echo "环境：your-cloudbase-env-id(your CloudBase environment; this is an independent function)"
echo "函数名：muse-bridge-queue"
echo ""

echo "[1/3] node 语法检查..."
node --check index.js && echo "  OK: index.js 语法通过"

echo "[2/3] 依赖检查..."
if [ -f package.json ]; then
  node -e "const p=require('./package.json'); console.log('  OK: ' + p.name + ' v' + p.version + '，依赖 ' + Object.keys(p.dependencies).join(', '))"
else
  echo "  FAIL: 缺 package.json"; exit 1
fi
if [ ! -d node_modules ]; then
  echo "  提示：未安装依赖，部署前需先跑 npm install（演练不安装）"
fi

echo "[3/3] 将要执行的部署命令（演练只打印，不执行）："
cat <<'EOF'
  # 前置（CloudBase 控制台，手动一次）：
  #   1) 数据库新建集合 muse_bridge_tasks
  #   2) 给 idempotency_key 建唯一索引；给 status + created_at 建复合索引
  #   3) 函数环境变量填 BRIDGE_TOKEN=<现场生成的 Token>（与本机 config.json 一致）
  # 部署（需 CloudBase 登录，命令以当时 CLI 文档为准）：
  #   tcb fn deploy muse-bridge-queue --envId your-cloudbase-env-id
  # 部署后验证（把 BRIDGE_QUEUE_URL 指向函数地址）：
  #   BRIDGE_TOKEN=<Token> BRIDGE_QUEUE_URL=<函数地址> python3 ../../verify/verify.py
  # 须 T1-T10 在云端全部通过才算过门。
EOF
echo ""
echo "演练完成。Dry run only. Nothing was deployed."
