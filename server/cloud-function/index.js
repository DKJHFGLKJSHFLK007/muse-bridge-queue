/**
 * Muse Windows 直驱桥 — CloudBase 云函数（生产版） v1.0.0
 *
 * 与 SPEC.md v1.0.0 一致的 5 个接口（POST /tasks、GET /tasks/next、
 * POST /tasks/:id/result、GET /tasks/:id、GET /health），Bearer Token 鉴权，
 * 任务存在 CloudBase 数据库集合 muse_bridge_tasks。
 *
 * 环境变量（只进云函数环境变量，不进代码、不进聊天）：
 *   BRIDGE_TOKEN   必填，每台 Windows 机器一个独立 Token
 *   TCB_ENV        选填，默认 your-cloudbase-env-id(your CloudBase environment)
 *   ALLOWED_ORIGIN 选填，默认 https://example.com（生产必须收紧，不许用 *）
 *
 * 部署前置（Stage 3，由用户批准后才做）：
 *   1. 在 CloudBase 控制台给 muse_bridge_tasks 集合建唯一索引（idempotency_key），
 *      再建复合索引（status + created_at）供取任务查询。
 *   2. 在函数环境变量里填 BRIDGE_TOKEN。
 *   3. 部署后在云端重跑 verify.py 的 T1-T10（把 BRIDGE_QUEUE_URL 指向函数地址）。
 *
 * 本版状态：代码随附，未部署、未实测（见 SPEC.md §10）。deploy.sh 只做演练，
 * 不实际执行部署。
 */
'use strict';

const VERSION = '1.0.0';
const TASK_TIMEOUT_SECONDS = 300;
const OUTPUT_LIMIT = 2000;

let tcb = null;
function getDb() {
  if (!tcb) {
    // eslint-disable-next-line global-require
    tcb = require('@cloudbase/node-sdk');
  }
  const app = tcb.init({ env: process.env.TCB_ENV || 'your-cloudbase-env-id' });
  return app.database();
}
const COLLECTION = 'muse_bridge_tasks';

function utcnow() { return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'); }
function reqId() {
  return 'req-' + [...Array(12)].map(() => '0123456789abcdef'[Math.floor(Math.random() * 16)]).join('');
}
function publicTask(doc) {
  if (!doc) return null;
  const t = { ...doc };
  delete t._id;
  delete t._startedEpoch;
  return t;
}

function response(statusCode, body, origin) {
  return {
    statusCode,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Access-Control-Allow-Origin': origin || process.env.ALLOWED_ORIGIN || 'https://example.com',
      'Access-Control-Allow-Headers': 'Authorization, Content-Type',
      'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
    },
    body: body === null ? '' : JSON.stringify(body),
  };
}

function authError(event) {
  const auth = (event.headers && (event.headers.authorization || event.headers.Authorization)) || '';
  if (!auth.startsWith('Bearer ')) return { code: 'unauthorized', status: 401 };
  if (auth.slice('Bearer '.length).trim() !== process.env.BRIDGE_TOKEN) {
    return { code: 'forbidden', status: 403 };
  }
  return null;
}

function parseBody(event) {
  if (!event.body) return {};
  if (typeof event.body === 'object') return event.body;
  try { return JSON.parse(event.body); } catch (e) { return null; }
}

async function sweepStale(db) {
  // running 超 300 秒未回传 -> failed（不自动重跑）
  const cutoff = Date.now() - TASK_TIMEOUT_SECONDS * 1000;
  const snap = await db.collection(COLLECTION)
    .where({ status: 'running', _startedEpoch: db.command.lt(cutoff) })
    .get();
  for (const doc of snap.data) {
    await db.collection(COLLECTION).doc(doc._id).update({
      status: 'failed',
      output: 'timeout: no result within 300s (task_timeout_seconds=300)',
      finished_at: utcnow(),
      updated_at: utcnow(),
    });
  }
}

exports.main = async (event) => {
  const path = (event.path || '/').replace(/\/$/, '') || '/';
  const method = (event.httpMethod || 'GET').toUpperCase();
  if (method === 'OPTIONS') return response(204, null);
  if (method === 'GET' && path === '/health') {
    return response(200, { ok: true, version: VERSION, service: 'muse-windows-bridge-queue' });
  }
  const auth = authError(event);
  if (auth) return response(auth.status, { error: auth.code });
  if (!process.env.BRIDGE_TOKEN) {
    return response(500, { error: 'server_misconfigured' });
  }
  const db = getDb();
  const col = db.collection(COLLECTION);

  if (method === 'POST' && path === '/tasks') {
    const d = parseBody(event);
    if (!d) return response(400, { error: 'bad_request' });
    if (!d.idempotency_key || typeof d.idempotency_key !== 'string') {
      return response(400, { error: 'idempotency_key_required' });
    }
    if (!d.action || typeof d.action !== 'string') return response(400, { error: 'bad_request' });
    if (d.payload !== undefined && (typeof d.payload !== 'object' || d.payload === null)) {
      return response(400, { error: 'bad_request' });
    }
    const existing = await col.where({ idempotency_key: d.idempotency_key }).get();
    if (existing.data.length > 0) {
      const t = existing.data[0];
      return response(200, { request_id: t.request_id, status: t.status, deduped: true });
    }
    const now = utcnow();
    const task = {
      request_id: reqId(), idempotency_key: d.idempotency_key,
      project: d.project || 'default', action: d.action, payload: d.payload || {},
      status: 'queued', output: null, version: null, agent_id: null,
      created_at: now, updated_at: now, started_at: null, finished_at: null,
    };
    await col.add(task);
    return response(201, { request_id: task.request_id, status: 'queued', deduped: false });
  }

  if (method === 'GET' && path === '/tasks/next') {
    await sweepStale(db);
    const snap = await col.where({ status: 'queued' }).orderBy('created_at', 'asc').limit(1).get();
    if (snap.data.length === 0) return response(204, null);
    const t = snap.data[0];
    await col.doc(t._id).update({
      status: 'running', started_at: utcnow(), updated_at: utcnow(),
      _startedEpoch: Date.now(),
    });
    return response(200, publicTask({ ...t, status: 'running' }));
  }

  const m = path.match(/^\/tasks\/([^/]+)(\/result)?$/);
  if (m) {
    const rid = m[1];
    if (method === 'GET' && !m[2]) {
      const snap = await col.where({ request_id: rid }).get();
      if (snap.data.length === 0) return response(404, { error: 'not_found' });
      return response(200, publicTask(snap.data[0]));
    }
    if (method === 'POST' && m[2] === '/result') {
      const d = parseBody(event);
      if (!d || (d.status !== 'done' && d.status !== 'failed')) {
        return response(400, { error: 'bad_request' });
      }
      const snap = await col.where({ request_id: rid }).get();
      if (snap.data.length === 0) return response(404, { error: 'not_found' });
      const update = {
        status: d.status,
        output: String(d.output == null ? '' : d.output).slice(0, OUTPUT_LIMIT),
        finished_at: utcnow(), updated_at: utcnow(),
      };
      if (typeof d.version === 'string') update.version = d.version;
      if (typeof d.agent_id === 'string') update.agent_id = d.agent_id;
      await col.doc(snap.data[0]._id).update(update);
      return response(200, { ok: true });
    }
  }
  return response(404, { error: 'not_found' });
};
