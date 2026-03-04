import argparse
import json
import platform
import re
import socket
import subprocess
import time
from dataclasses import dataclass
from urllib import request


@dataclass
class PingResult:
    target_host: str
    sent: int
    received: int
    loss_percent: float
    avg_latency_ms: float | None
    raw_output: dict


def parse_ping_output(target: str, output: str) -> PingResult:
    sent = received = 0
    loss_percent = 100.0
    avg_latency = None

    packet_line = re.search(
        r"(\d+) packets transmitted, (\d+) (?:packets )?received, ([\d.]+)% packet loss",
        output,
    )
    if packet_line:
        sent = int(packet_line.group(1))
        received = int(packet_line.group(2))
        loss_percent = float(packet_line.group(3))

    avg_line = re.search(r"= [\d.]+/([\d.]+)/[\d.]+/[\d.]+ ms", output)
    if avg_line:
        avg_latency = float(avg_line.group(1))

    return PingResult(target, sent, received, loss_percent, avg_latency, {"text": output[-1000:]})


def get_local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def post_json(url: str, payload: dict, timeout: int = 10) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_json(url: str, timeout: int = 10) -> object:
    with request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def register(node_name: str, manager_url: str, node_ip: str) -> None:
    post_json(
        f"{manager_url.rstrip('/')}/api/agent/register",
        {"node_name": node_name, "node_ip": node_ip},
    )


def fetch_targets(manager_url: str, self_ip: str) -> list[str]:
    agents = get_json(f"{manager_url.rstrip('/')}/api/agents")
    if not isinstance(agents, list):
        return []
    targets: list[str] = []
    for item in agents:
        ip = item.get("node_ip")
        if isinstance(ip, str) and ip and ip != self_ip:
            targets.append(ip)
    return sorted(set(targets))


def run_ping(target: str, count: int = 4, timeout_s: int = 3) -> PingResult:
    system = platform.system().lower()
    if "windows" in system:
        cmd = ["ping", "-n", str(count), "-w", str(timeout_s * 1000), target]
    else:
        cmd = ["ping", "-c", str(count), "-W", str(timeout_s), target]

    proc = subprocess.run(cmd, capture_output=True, text=True)
    return parse_ping_output(target, proc.stdout + "\n" + proc.stderr)


def report_once(node_name: str, node_ip: str, manager_url: str, targets: list[str]) -> None:
    reports = [run_ping(t).__dict__ for t in targets]
    payload = {"source_node": node_name, "source_ip": node_ip, "reports": reports}
    response = post_json(f"{manager_url.rstrip('/')}/api/report", payload)
    print(json.dumps({"targets": targets, "report_result": response}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="分布式网络质量监测节点 Agent")
    parser.add_argument("--node-name", required=True)
    parser.add_argument("--manager-url", required=True, help="例如 http://127.0.0.1:8080")
    parser.add_argument("--interval", type=int, default=600, help="上报间隔秒，默认600秒(10分钟)")
    args = parser.parse_args()

    while True:
        try:
            node_ip = get_local_ip()
            register(args.node_name, args.manager_url, node_ip)
            targets = fetch_targets(args.manager_url, node_ip)
            if targets:
                report_once(args.node_name, node_ip, args.manager_url, targets)
            else:
                print(json.dumps({"message": "no targets yet, waiting for more agents"}, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            print(f"agent loop failed: {exc}")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
