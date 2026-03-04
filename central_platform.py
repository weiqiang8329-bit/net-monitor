import json
import sqlite3
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DB_PATH = Path(__file__).with_name("metrics.db")
RETENTION_DAYS = 90


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def retention_cutoff() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat()


def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS agents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_name TEXT NOT NULL UNIQUE,
            node_ip TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'online',
            last_seen_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_node TEXT NOT NULL,
            source_ip TEXT NOT NULL,
            target_host TEXT NOT NULL,
            sent INTEGER NOT NULL,
            received INTEGER NOT NULL,
            loss_percent REAL NOT NULL,
            avg_latency_ms REAL,
            raw_output TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_reports_source_time ON reports(source_node, created_at)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_reports_time ON reports(created_at)")
    conn.commit()
    conn.close()


def cleanup_old_reports() -> int:
    cutoff = retention_cutoff()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM reports WHERE created_at < ?", (cutoff,))
    conn.commit()
    deleted = cur.rowcount
    conn.close()
    return deleted


def upsert_agent(node_name: str, node_ip: str) -> None:
    now = utc_now()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO agents (node_name, node_ip, status, last_seen_at, created_at)
        VALUES (?, ?, 'online', ?, ?)
        ON CONFLICT(node_name) DO UPDATE SET
            node_ip = excluded.node_ip,
            status = 'online',
            last_seen_at = excluded.last_seen_at
        """,
        (node_name, node_ip, now, now),
    )
    conn.commit()
    conn.close()


def list_agents() -> list[dict]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """
        SELECT node_name, node_ip, status, last_seen_at, created_at
        FROM agents
        ORDER BY node_name
        """
    )
    rows = [dict(row) for row in cur.fetchall()]
    conn.close()
    return rows


def insert_reports(source_node: str, source_ip: str, reports: list[dict]) -> int:
    now = utc_now()
    rows = []
    for item in reports:
        rows.append(
            (
                source_node,
                source_ip,
                item["target_host"],
                int(item.get("sent", 0)),
                int(item.get("received", 0)),
                float(item.get("loss_percent", 100.0)),
                float(item["avg_latency_ms"]) if item.get("avg_latency_ms") is not None else None,
                json.dumps(item.get("raw_output", {}), ensure_ascii=False),
                now,
            )
        )

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.executemany(
        """
        INSERT INTO reports (
            source_node, source_ip, target_host, sent, received,
            loss_percent, avg_latency_ms, raw_output, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    count = cur.rowcount
    conn.close()
    cleanup_old_reports()
    return count


def fetch_latest(source_node: str | None = None) -> list[dict]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    base_cte = """
        WITH latest AS (
            SELECT source_node, target_host, MAX(created_at) AS created_at
            FROM reports
            {where_clause}
            GROUP BY source_node, target_host
        )
        SELECT r.* FROM reports r
        INNER JOIN latest l
          ON r.source_node = l.source_node
         AND r.target_host = l.target_host
         AND r.created_at = l.created_at
        {filter_clause}
        ORDER BY r.source_node, r.target_host
    """

    if source_node:
        query = base_cte.format(where_clause="WHERE source_node = ?", filter_clause="WHERE r.source_node = ?")
        cur.execute(query, (source_node, source_node))
    else:
        query = base_cte.format(where_clause="", filter_clause="")
        cur.execute(query)

    rows = [dict(row) for row in cur.fetchall()]
    conn.close()
    return rows


def fetch_history(source_node: str, hours: int = 72) -> list[dict]:
    hours = max(1, min(hours, 24 * RETENTION_DAYS))
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """
        SELECT source_node, source_ip, target_host, avg_latency_ms, loss_percent, created_at
        FROM reports
        WHERE source_node = ? AND created_at >= ?
        ORDER BY created_at ASC
        """,
        (source_node, cutoff),
    )
    rows = [dict(row) for row in cur.fetchall()]
    conn.close()
    return rows


def fetch_topology(source_node: str | None = None) -> dict:
    matrix: dict[str, dict[str, dict]] = {}
    for row in fetch_latest(source_node=source_node):
        matrix.setdefault(row["source_node"], {})[row["target_host"]] = {
            "loss_percent": row["loss_percent"],
            "avg_latency_ms": row["avg_latency_ms"],
            "updated_at": row["created_at"],
        }
    return matrix


DASHBOARD_HTML = """<!doctype html>
<html lang='zh-CN'>
<head>
  <meta charset='utf-8'/>
  <meta name='viewport' content='width=device-width, initial-scale=1'/>
  <title>网络质量集中管理平台</title>
  <style>
    body { font-family: Arial, sans-serif; margin: 20px; background: #f7f7fb; color: #222; }
    h1 { margin-bottom: 8px; }
    .muted { color: #666; margin-bottom: 16px; }
    h2 { margin-top: 20px; }
    table { border-collapse: collapse; width: 100%; background: #fff; margin-top: 8px; }
    th, td { border: 1px solid #ddd; padding: 8px; text-align: left; font-size: 13px; }
    th { background: #fafafa; }
    .good { color: #16803c; font-weight: 600; }
    .bad { color: #b91c1c; font-weight: 600; }
    .panel { background: #fff; border: 1px solid #ddd; padding: 12px; margin-top: 10px; }
    .controls { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
    canvas { width: 100%; max-width: 1100px; height: 280px; border: 1px solid #ddd; background: #fff; }
  </style>
</head>
<body>
  <h1>分部署网络质量监测平台</h1>
  <div class='muted'>Agent 每10分钟上传一次。控制台默认保留最近3个月检测数据。</div>

  <h2>已注册 Agent</h2>
  <table>
    <thead><tr><th>节点名</th><th>IP</th><th>状态</th><th>最近心跳(UTC)</th></tr></thead>
    <tbody id='agents'></tbody>
  </table>

  <h2>按源节点查看（SmartPing风格时序图）</h2>
  <div class='panel'>
    <div class='controls'>
      <label>源节点：<select id='sourceSelect'></select></label>
      <label>时间范围：
        <select id='hoursSelect'>
          <option value='24'>最近24小时</option>
          <option value='72' selected>最近72小时</option>
          <option value='168'>最近7天</option>
          <option value='720'>最近30天</option>
        </select>
      </label>
      <button id='refreshBtn'>刷新</button>
    </div>
    <p class='muted' id='chartHint'>展示所选源节点到不同目标IP的平均时延曲线与丢包率曲线。</p>
    <div>时延曲线(ms)</div>
    <canvas id='latencyChart' width='1100' height='280'></canvas>
    <div style='margin-top:8px;'>丢包率曲线(%)</div>
    <canvas id='lossChart' width='1100' height='280'></canvas>
  </div>

  <h2>最新监测结果</h2>
  <table>
    <thead>
      <tr><th>源节点</th><th>源IP</th><th>目标主机(IP)</th><th>平均时延(ms)</th><th>丢包率(%)</th><th>更新时间(UTC)</th></tr>
    </thead>
    <tbody id='rows'></tbody>
  </table>

<script>
const colors = ['#2563eb', '#dc2626', '#059669', '#d97706', '#7c3aed', '#0891b2', '#be123c', '#4338ca'];

function byTarget(rows) {
  const grouped = {};
  for (const r of rows) {
    if (!grouped[r.target_host]) grouped[r.target_host] = [];
    grouped[r.target_host].push(r);
  }
  for (const k of Object.keys(grouped)) {
    grouped[k].sort((a,b) => new Date(a.created_at) - new Date(b.created_at));
  }
  return grouped;
}

function drawChart(canvasId, groupedRows, valueKey, maxOverride=null) {
  const canvas = document.getElementById(canvasId);
  const ctx = canvas.getContext('2d');
  ctx.clearRect(0,0,canvas.width,canvas.height);

  const series = Object.entries(groupedRows);
  if (series.length === 0) {
    ctx.fillStyle = '#888';
    ctx.fillText('暂无数据', 20, 30);
    return;
  }

  const allPoints = series.flatMap(([,arr]) => arr);
  const times = allPoints.map(x => new Date(x.created_at).getTime());
  const vals = allPoints.map(x => Number(x[valueKey] ?? 0));
  const minT = Math.min(...times);
  const maxT = Math.max(...times);
  const minV = 0;
  const maxV = maxOverride ?? Math.max(10, ...vals) * 1.1;

  const padL = 45, padR = 20, padT = 20, padB = 30;
  const w = canvas.width - padL - padR;
  const h = canvas.height - padT - padB;

  ctx.strokeStyle = '#ddd';
  ctx.strokeRect(padL, padT, w, h);

  ctx.fillStyle = '#666';
  ctx.fillText(maxV.toFixed(1), 5, padT + 5);
  ctx.fillText(minV.toFixed(1), 5, padT + h);

  series.forEach(([target, arr], idx) => {
    ctx.strokeStyle = colors[idx % colors.length];
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    arr.forEach((p, i) => {
      const t = new Date(p.created_at).getTime();
      const v = Number(p[valueKey] ?? 0);
      const x = padL + (maxT === minT ? 0 : ((t - minT) / (maxT - minT)) * w);
      const y = padT + (1 - (v - minV) / (maxV - minV || 1)) * h;
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.fillStyle = colors[idx % colors.length];
    ctx.fillRect(padL + idx * 120, canvas.height - 16, 10, 10);
    ctx.fillStyle = '#333';
    ctx.fillText(target, padL + idx * 120 + 14, canvas.height - 7);
  });
}

async function loadAgents() {
  const res = await fetch('/api/agents');
  const agents = await res.json();
  const tbody = document.getElementById('agents');
  const select = document.getElementById('sourceSelect');

  tbody.innerHTML = '';
  for (const item of agents) {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${item.node_name}</td><td>${item.node_ip}</td><td>${item.status}</td><td>${item.last_seen_at}</td>`;
    tbody.appendChild(tr);
  }

  const old = select.value;
  select.innerHTML = '';
  for (const a of agents) {
    const op = document.createElement('option');
    op.value = a.node_name;
    op.textContent = a.node_name;
    select.appendChild(op);
  }
  if (old && [...select.options].some(o => o.value === old)) select.value = old;
}

async function loadLatest() {
  const source = document.getElementById('sourceSelect').value;
  const query = source ? `?source_node=${encodeURIComponent(source)}` : '';
  const res = await fetch('/api/metrics/latest' + query);
  const rows = await res.json();
  const tbody = document.getElementById('rows');
  tbody.innerHTML = '';
  for (const item of rows) {
    const tr = document.createElement('tr');
    const latencyClass = (item.avg_latency_ms !== null && item.avg_latency_ms < 100) ? 'good' : 'bad';
    const lossClass = item.loss_percent <= 1 ? 'good' : 'bad';
    tr.innerHTML = `<td>${item.source_node}</td><td>${item.source_ip}</td><td>${item.target_host}</td><td class='${latencyClass}'>${item.avg_latency_ms ?? 'N/A'}</td><td class='${lossClass}'>${item.loss_percent}</td><td>${item.created_at}</td>`;
    tbody.appendChild(tr);
  }
}

async function loadHistoryCharts() {
  const source = document.getElementById('sourceSelect').value;
  if (!source) return;
  const hours = document.getElementById('hoursSelect').value;
  const res = await fetch(`/api/metrics/history?source_node=${encodeURIComponent(source)}&hours=${encodeURIComponent(hours)}`);
  const rows = await res.json();
  const grouped = byTarget(rows);
  drawChart('latencyChart', grouped, 'avg_latency_ms', null);
  drawChart('lossChart', grouped, 'loss_percent', 100);
}

async function refreshAll() {
  await loadAgents();
  await loadLatest();
  await loadHistoryCharts();
}

document.getElementById('refreshBtn').addEventListener('click', refreshAll);
document.getElementById('sourceSelect').addEventListener('change', async () => { await loadLatest(); await loadHistoryCharts(); });
document.getElementById('hoursSelect').addEventListener('change', loadHistoryCharts);
refreshAll();
setInterval(refreshAll, 60000);
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    def _json(self, data: object, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/api/agent/register":
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            node_name = payload.get("node_name")
            node_ip = payload.get("node_ip") or self.client_address[0]
            if not node_name or not node_ip:
                self._json({"error": "invalid payload"}, 400)
                return
            upsert_agent(node_name, node_ip)
            self._json({"status": "ok", "node_name": node_name, "node_ip": node_ip})
            return

        if path == "/api/report":
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            source_node = payload.get("source_node")
            source_ip = payload.get("source_ip") or self.client_address[0]
            reports = payload.get("reports", [])

            if not source_node or not source_ip or not isinstance(reports, list) or not reports:
                self._json({"error": "invalid payload"}, 400)
                return

            upsert_agent(source_node, source_ip)
            inserted = insert_reports(source_node, source_ip, reports)
            self._json({"status": "ok", "inserted": inserted})
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/api/agents":
            self._json(list_agents())
            return
        if path == "/api/metrics/latest":
            source_node = query.get("source_node", [None])[0]
            self._json(fetch_latest(source_node=source_node))
            return
        if path == "/api/metrics/history":
            source_node = query.get("source_node", [None])[0]
            if not source_node:
                self._json({"error": "source_node is required"}, 400)
                return
            hours_raw = query.get("hours", ["72"])[0]
            try:
                hours = int(hours_raw)
            except ValueError:
                self._json({"error": "invalid hours"}, 400)
                return
            self._json(fetch_history(source_node=source_node, hours=hours))
            return
        if path == "/api/topology":
            source_node = query.get("source_node", [None])[0]
            self._json(fetch_topology(source_node=source_node))
            return
        if path == "/":
            body = DASHBOARD_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(HTTPStatus.NOT_FOUND)


def run() -> None:
    init_db()
    cleanup_old_reports()
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    print("manager listening on 0.0.0.0:8080")
    server.serve_forever()


if __name__ == "__main__":
    run()
