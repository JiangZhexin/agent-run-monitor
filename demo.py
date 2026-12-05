"""Write an isolated, synthetic demo. No services or model calls are needed."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time


DEMO_DIR = Path(__file__).resolve().parent / ".runtime" / "demo"


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", newline="\n", delete=False) as file:
        temporary_path = Path(file.name)
        file.write(text)
    try:
        # A concurrent Windows reader can briefly prevent replacing a file.
        for attempt in range(6):
            try:
                os.replace(temporary_path, path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.05)
    finally:
        temporary_path.unlink(missing_ok=True)


def atomic_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def stamp(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def sample_agents(count):
    roles = ["提取", "对照", "复核"]
    models = ["fictional-small", "fictional-medium", "fictional-large"]
    return [
        {"id": f"sample-{index + 1}", "name": f"演示进程 {index + 1}",
         "model": models[index % 3], "role": roles[index % 3],
         "report": f"reports/sample-{index + 1}.md"}
        for index in range(count)
    ]


def write_sample(agents, started, live):
    now = datetime.now(timezone.utc)
    age = (now - started).total_seconds()
    finished = live and age >= 25
    for index, agent in enumerate(agents):
        scenario = index % 5
        status = ("running", "completed", "running", "incomplete", "pending")[scenario]
        if finished and status in {"pending", "running"}:
            status = "completed"
        if status == "pending":
            (DEMO_DIR / "agents" / (agent["id"] + ".json")).unlink(missing_ok=True)
        else:
            started_at = started - timedelta(seconds=30 + index)
            record = {"schema_version": 1, "status": status, "started_at": stamp(started_at),
                      "updated_at": stamp(now), "stage": "生成演示摘要",
                      "summary": "这是本地合成状态，无模型调用。"}
            if status == "running" and scenario == 2:
                record["heartbeat_at"] = stamp(started_at - timedelta(minutes=2))
            if status != "running":
                finished_at = started + timedelta(seconds=25) if finished and scenario in {0, 2, 4} else started
                record["finished_at"] = stamp(finished_at)
                record["usage"] = {
                    "state": "final", "reported_input_tokens": 740 + index * 70,
                    "input_basis": "includes_cache" if scenario == 1 else "excludes_cache",
                    "cache_read_tokens": 100 if scenario == 1 else None,
                    "output_tokens": 180 + index * 5,
                }
            atomic_json(DEMO_DIR / "agents" / (agent["id"] + ".json"), record)
        report = DEMO_DIR / agent["report"]
        if status == "completed" and not report.exists():
            atomic_text(report, f"# {agent['name']}\n\n合成报告 · 处理了一份虚构样本。\n\n<script>本行以文本展示。</script>\n")
        if status != "completed":
            report.unlink(missing_ok=True)

    atomic_json(DEMO_DIR / "run.json", {
        "schema_version": 1,
        "phase": "等待验证" if finished else "并行处理示例",
        "summary": "演示不同进程状态、用量口径和独立的结果验证。",
        "updated_at": stamp(now), "heartbeat_at": stamp(now),
        "verification": {
            "status": "not_reviewed",
            "summary": "演示只生成运行与报告状态，验证结果由外部流程填写。",
        },
        "events": [{"at": stamp(now), "text": "更新合成状态快照"}],
    })
    return finished


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=5)
    parser.add_argument("--live", action="store_true", help="update every 2 seconds for about 25 seconds")
    args = parser.parse_args()
    if not 0 <= args.count <= 200:
        parser.error("demo count must be between 0 and 200")
    agents = sample_agents(args.count)
    config = {"schema_version": 1, "title": "并行任务 · 合成演示", "data_root": ".",
              "stale_after_seconds": 45, "output_budget_tokens": 800 * len(agents) or None,
              "agents": agents}
    started = datetime.now(timezone.utc)
    finished = write_sample(agents, started, args.live)
    atomic_json(DEMO_DIR / "config.json", config)
    print("Demo config: .runtime/demo/config.json", flush=True)
    if args.live:
        print("Writing synthetic snapshots every 2 seconds for about 25 seconds.", flush=True)
        while not finished:
            time.sleep(2)
            finished = write_sample(agents, started, args.live)


if __name__ == "__main__":
    main()
