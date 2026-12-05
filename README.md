# Agent Run Monitor

用一个本机网页观察并行 agent 的阶段、耗时、结束状态、报告和 API 用量。进程数量、模型、角色和任务阶段由配置与状态文件决定。需要 Python 3.9 或更高版本，无需额外的 Python 包或前端依赖。

## 快速启动 / Quick start

Generate a synthetic run and open the local dashboard. The demo makes no model calls.

```sh
python demo.py
python monitor.py --config .runtime/demo/config.json --open
```

访问 [本机面板](http://127.0.0.1:8767/)。用 Ctrl+C 停止监控服务。可加 `--port 8768` 换端口，或者用 `--check` 输出一次 JSON 快照。如果系统命令是 `python3`，将命令中的 `python` 换成 `python3`。

实时演示可先运行 `python demo.py --live --count 8`，再从第二个终端启动监控。演示会写约 25 秒的合成状态，部分进程随后进入终态。也可用 `--count 1` 或 `--count 3`。调整进程名单后重启监控以重新读取配置。

## 制作方法

```text
调度器 / 模型客户端
    │ 通过适配器写入少量状态 JSON 与 UTF-8 报告
    ▼
一次运行的数据目录
    │ 本机 Python 服务按配置读取并聚合
    ▼
GET /api/status    GET /api/report?id=<agent-id>
    │ 同源浏览器自动轮询状态，按需请求报告
    ▼
状态面板
```

- 调度器继续负责模型请求、并发、重试和最终验证。面板仅读取接入方明确写出的文件。
- `monitor.py` 校验配置，规范化状态、计算已结束进程和已知用量，并检查心跳时间。状态文件暂时无效时可沿用上次有效快照，并在面板标出。文件删除后清除该文件的缓存。
- `web/` 由浏览器原生 HTML、CSS 和 JavaScript 构成。静态资源随本机服务提供，轮询无需外部依赖。报告正文放入纯文本预览。
- `demo.py` 展示如何写入状态文件。演示数据生成在被 Git 忽略的 `.runtime/demo/` 下。

## 迁移到自己的任务

1. 创建独立目录，例如 `.runtime/my-run/`。每次新运行用新目录，避免上一轮状态和报告混入。
2. 在该目录保存 `config.json`，按运行计划填写 `agents`。worker、汇总员、验证员都使用同一格式。
3. 在现有调度器的开始、进度、完成和异常回调中写状态。一个状态文件由一个写入方负责，用同目录临时文件加 `os.replace()` 提交。适配器只输出展示字段。
4. 报告可写后再更新完成状态。验证程序独立填 `verification`，面板分别显示进程结果与验证结论。
5. 运行 `python monitor.py --config .runtime/my-run/config.json --open`。配置在启动时读取，状态和报告在运行时更新。

### 配置 JSON

```json
{
  "schema_version": 1,
  "title": "文档抽取",
  "data_root": ".",
  "run_state": "run.json",
  "poll_interval_ms": 3000,
  "stale_after_seconds": 120,
  "output_budget_tokens": 3000,
  "agents": [
    {
      "id": "extract-1",
      "name": "章节提取",
      "model": "fictional-large",
      "role": "提取",
      "effort": "standard",
      "state": "agents/extract-1.json",
      "report": "reports/extract-1.md"
    }
  ]
}
```

| 字段 | 含义 |
| --- | --- |
| `schema_version` | 必填整数，目前为 `1` |
| `data_root` | 必填，数据目录必须已存在。相对路径按配置文件的位置解析 |
| `agents` | 必填数组，可为空。每项必填唯一 `id`，匹配 `[A-Za-z0-9][A-Za-z0-9_-]{0,63}` |
| `title`、`name`、`model`、`role`、`effort` | 可选的展示字段。进程状态可覆盖后四项 |
| `run_state`、进程 `state` | 默认 `run.json`、`agents/<id>.json` |
| 进程 `report` | 可选报告路径。省略时该进程无报告入口 |
| `poll_interval_ms` | 轮询周期，默认 3000，允许 500 至 60000 |
| `stale_after_seconds` | 心跳陈旧阈值，默认 120，允许 0 至 86400。`0` 关闭判定 |
| `output_budget_tokens` | 可选的计划输出预算，正整数。省略或填 `null` 时隐藏预算。 |

状态和报告路径使用 `/`，必须是 `data_root` 下互不相同的相对路径。可在面板启动后创建具体状态与报告文件。

### 单进程状态 JSON

```json
{
  "schema_version": 1,
  "status": "completed",
  "stage": "已生成章节摘要",
  "summary": "从演示文档中提取了三个章节。",
  "started_at": "2026-01-01T08:00:00Z",
  "finished_at": "2026-01-01T08:00:37Z",
  "updated_at": "2026-01-01T08:00:37Z",
  "usage": {
    "state": "final",
    "reported_input_tokens": 780,
    "input_basis": "includes_cache",
    "cache_read_tokens": 128,
    "output_tokens": 210
  }
}
```

- `schema_version` 必填。`status` 取 `pending`、`running`、`completed`、`incomplete`、`no_final_text`、`truncated`、`failed`、`cancelled` 或 `unknown`。从 `completed` 到 `cancelled` 的六种状态都会计入终态。有效文件的未知或缺失状态显示为未知；状态文件尚未创建时显示等待。
- `name`、`model`、`role`、`effort`、`stage` 和 `summary` 可选。`elapsed_seconds` 可显式提供非负整数耗时。`running` 且有起始时间时，面板用当前时间计算耗时。终态耗时可以由起止时间补全。
- `started_at`、`finished_at`、`updated_at`、`heartbeat_at` 使用带时区的 ISO 8601 字符串，可省略。面板显示浏览器所在时区的时间。
- `heartbeat_at` 是独立证据。进程心跳优先，其次使用运行级心跳。逾阈值显示“运行状况待确认”，保留 `running`；缺少可用心跳时显示未知。服务不以文件修改时间或请求等待时长判失败。仅在调度器能确认运行仍受监控时续写运行级心跳。
- `usage` 可省略；未知计数省略或用 `null`，零有实测意义。计数为 0 至 2⁵³−1 的整数。`state` 支持 `partial`、`final` 或 `unknown`。`reported_input_tokens` 保留供方原值，`input_basis` 标记其是否包含缓存读取，取 `includes_cache`、`excludes_cache` 或 `unknown`。`cache_read_tokens` 单独显示。

### 运行级状态 JSON

```json
{
  "schema_version": 1,
  "phase": "等待交叉验证",
  "summary": "初稿已返回，安排结果复核。",
  "updated_at": "2026-01-01T08:01:00Z",
  "heartbeat_at": "2026-01-01T08:01:00Z",
  "verification": {
    "status": "not_reviewed",
    "summary": "复核任务已排队。"
  },
  "events": [{"at": "2026-01-01T08:01:00Z", "text": "提取任务已结束"}]
}
```

除版本外均可省略。`phase` 可用任意文本。`events` 由写入方以最新在前的顺序提供，面板取前 20 条。`verification.status` 支持 `not_reviewed`、`in_progress`、`passed`、`failed`、`inconclusive`，缺省为 `not_reviewed`。

### 第三方模型接入

在已有客户端收到最终响应后，将 `usage` 对象映射成监控字段。下面读取已得到的响应字典，不依赖 SDK。流式客户端在只拿到部分计数时写 `partial`，最终响应到达后再替换。对不提供实时用量的接口，等待期间可省略 `usage`。

```python
def usage_from_final_response(provider, response):
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return None

    if provider == "openai-responses":
        details = usage.get("input_tokens_details") or {}
        cache_read = details.get("cached_tokens")
        input_basis = "includes_cache"
    elif provider == "anthropic-messages":
        cache_read = usage.get("cache_read_input_tokens")
        input_basis = "excludes_cache"
    else:
        cache_read = None
        input_basis = "unknown"

    return {
        "state": "final",
        "reported_input_tokens": usage.get("input_tokens"),
        "input_basis": input_basis,
        "cache_read_tokens": cache_read,
        "output_tokens": usage.get("output_tokens"),
    }
```

OpenAI Responses 的缓存读取量在输入明细中；Anthropic Messages 的 `input_tokens` 还排除了缓存写入量。本工具没有缓存写入计数，也不合并不同口径的输入。其他供方的字段名和口径应在适配器中按其文档确认。 [OpenAI Responses](https://developers.openai.com/api/reference/resources/responses/methods/retrieve) · [Anthropic 缓存用量](https://platform.claude.com/docs/en/build-with-claude/prompt-caching#tracking-cache-performance)

## 边界

- 服务固定绑定 IPv4 回环地址，仅接受对应端口的 `127.0.0.1` 或 `localhost` Host。浏览器跨站请求被拒绝，服务无 CORS 和目录列表。报告只接受配置中的进程 ID，并校验解析后的路径仍在数据目录内。
- 服务面向本机可信用户和可信写入方。本机能连接端口的程序可读取配置所列数据。请把运行目录放在自己控制的位置，避免代理转发或对外发布端口。
- 单个 JSON 文件上限为 512 KiB。报告预览最多读取 1 MiB，正文以纯文本展示。快照按文件读取；若需要跨文件原子一致性，可由调度器在同一阶段统一发布。
- 进度条表示进入终态的进程比例。报告统计表示配置的非空报告文件数。业务验证结论由运行状态独立提供。
- 输出预算和已知小计用于观察进度，不控制调用或计费。逐进程文件保存最新快照；若需要计算多次请求或重试的累计用量，应在适配器中按自己的统计口径累计或为请求配置独立进程 ID。

## 本地验证

```sh
python -m unittest discover -s tests -v
```

测试合成数据、动态进程数量、缺失和缓存状态、心跳、终态、报告和本机 HTTP 限制。运行数据、报告、配置、请求内容和凭据应留在本机忽略目录里。
