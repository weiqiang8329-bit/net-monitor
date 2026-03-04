# 分部署网络质量监测工具

该系统分为两部分：

- **主控端（Manager）**：接收 Agent 注册与监测上报，维护全量 Agent IP 列表，集中展示监测数据。
- **Agent**：安装后主动连接主控端，汇报自身 IP，并从主控端拉取所有 Agent 的 IP，把这些 IP 作为监控目标地址。

## 工作机制

1. Agent 启动后调用 `POST /api/agent/register` 上报：`node_name`、`node_ip`。
2. Agent 调用 `GET /api/agents` 获取全部已注册 Agent 列表。
3. Agent 去除自身 IP 后，对其余 Agent IP 执行 `ping`。
4. Agent 每 **10分钟** 调用 `POST /api/report` 上报时延/丢包数据。
5. 主控端自动清理超过 **3个月** 的历史数据，只保留最近3个月。
6. 主控端支持按源节点筛选，并以图表方式展示时延和丢包时序（类似 smartping 风格）。

## 功能

- 全量 Agent 注册信息展示（节点名、IP、状态、心跳时间）
- Agent 间 `ping` 平均时延（ms）
- Agent 间丢包率（%）
- 最新 source -> target 监测结果矩阵
- 按源节点筛选的历史图表（时延曲线 + 丢包率曲线）
- 数据保留策略：最近 3 个月

## 快速开始

### 1) 启动主控端

```bash
python central_platform.py
```

访问：`http://127.0.0.1:8080`

### 2) 启动多个 Agent（默认每10分钟上报一次）

```bash
python agent_node.py --node-name node-a --manager-url http://127.0.0.1:8080
python agent_node.py --node-name node-b --manager-url http://127.0.0.1:8080
```

> Agent 会自动发现彼此 IP 并相互监控，无需手动传目标列表。

### 3) Docker Compose 示例

```bash
docker compose up --build
```

包含：`manager`、`agent-a`、`agent-b`。

## API

- `POST /api/agent/register`：Agent 注册/心跳
- `GET /api/agents`：查询全部 Agent
- `POST /api/report`：上报监测结果
- `GET /api/metrics/latest`：查询最新监测数据（支持 `?source_node=node-a`）
- `GET /api/metrics/history`：查询历史监测数据（`source_node` 必填，`hours` 可选）
- `GET /api/topology`：查询拓扑矩阵（支持 `?source_node=node-a`）

`POST /api/agent/register` 示例：

```json
{
  "node_name": "node-a",
  "node_ip": "10.0.0.21"
}
```

`POST /api/report` 示例：

```json
{
  "source_node": "node-a",
  "source_ip": "10.0.0.21",
  "reports": [
    {
      "target_host": "10.0.0.22",
      "sent": 4,
      "received": 4,
      "loss_percent": 0.0,
      "avg_latency_ms": 1.9,
      "raw_output": {"text": "..."}
    }
  ]
}
```


## 10 节点效果演示

可用下面命令快速生成 10 个 Agent 的演示数据，再打开控制台查看图表效果：

```bash
python central_platform.py
# 新开终端执行
python demo_seed_10_nodes.py --manager-url http://127.0.0.1:8080 --nodes 10 --rounds 12
```

然后访问：`http://127.0.0.1:8080`
