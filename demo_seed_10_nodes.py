import argparse
import json
import random
from urllib import request


def post_json(url: str, payload: dict) -> dict:
    body = json.dumps(payload).encode('utf-8')
    req = request.Request(url, data=body, headers={'Content-Type': 'application/json'}, method='POST')
    with request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode('utf-8'))


def build_nodes(count: int) -> list[tuple[str, str]]:
    return [(f'node-{i:02d}', f'10.0.0.{i}') for i in range(1, count + 1)]


def seed(manager_url: str, nodes: list[tuple[str, str]], rounds: int) -> None:
    for name, ip in nodes:
        post_json(f"{manager_url.rstrip('/')}/api/agent/register", {'node_name': name, 'node_ip': ip})

    for _ in range(rounds):
        for src_name, src_ip in nodes:
            reports = []
            for _, dst_ip in nodes:
                if dst_ip == src_ip:
                    continue
                base = random.uniform(5, 80)
                jitter = random.uniform(-3, 3)
                latency = max(0.5, base + jitter)
                loss = 0.0 if random.random() < 0.9 else round(random.uniform(0.5, 3.0), 2)
                reports.append(
                    {
                        'target_host': dst_ip,
                        'sent': 4,
                        'received': 4 if loss == 0 else 3,
                        'loss_percent': loss,
                        'avg_latency_ms': round(latency, 2),
                        'raw_output': {'text': 'demo generated'},
                    }
                )
            post_json(
                f"{manager_url.rstrip('/')}/api/report",
                {'source_node': src_name, 'source_ip': src_ip, 'reports': reports},
            )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='生成10节点演示数据')
    parser.add_argument('--manager-url', default='http://127.0.0.1:8080')
    parser.add_argument('--nodes', type=int, default=10)
    parser.add_argument('--rounds', type=int, default=12, help='每个节点写入几轮数据')
    args = parser.parse_args()

    random.seed(7)
    seed(args.manager_url, build_nodes(args.nodes), args.rounds)
    print(f'seed done: nodes={args.nodes}, rounds={args.rounds}')
