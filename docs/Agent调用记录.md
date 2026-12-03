# Agent 调用记录

> 回应「纸面 Agent」问题：本文件是**真实调用**的留档，可复现。

## 一、这次调用的事实

| 项 | 值 |
| --- | --- |
| 时间 | 2026-12-03 13:42:44 |
| 端点 | `POST /agent/run` |
| 模型 | qwen3:4b（本地 Ollama，Intel Arc 核显） |
| 模式 | **`mode=llm`**（由模型决定调用哪个工具） |
| 步数 | 4 步 |
| 耗时 | 39.6 秒（含 4 次模型推理） |
| 产出 | 建议 2 条，状态 `pending_confirmation` |
| 证据编号 | f50、f51、f52 |

## 二、原始返回（节选，字段未改写）

```json
{
 "at": "2026-12-03T13:42:44",
 "elapsed_s": 39.6,
 "mode": "llm",
 "steps": 4,
 "tools": ["graph_neighbors", "search_docs"],
 "trace": [
  {"step": 1, "tool": "search_docs", "args": {"query": "设备点检"}, "ms": 1, "ok": true},
  {"step": 2, "tool": "search_docs", "args": {"query": "设备点检"}, "ms": 1, "ok": true},
  {"step": 3, "tool": "graph_neighbors",
   "args": {"node": "设备点检", "relation": "related_to", "node_id": "fact:f50"}, "ms": 0, "ok": true},
  {"step": 4, "tool": "graph_neighbors", "args": {"node_id": "fact:f50"}, "ms": 0, "ok": true}
 ],
 "facts": ["f50", "f51", "f52"],
 "advice_status": "pending_confirmation",
 "suggestions": [
  "点检表填写前确认润滑项是否已填写",
  "交接班记录完成后立即签名"
 ]
}
```

## 三、怎么读这段 trace

| 观察 | 含义 |
| --- | --- |
| `mode: llm` | 工具是模型选的，不是我写死的顺序 |
| 第 3 步 `args` 里带了 `node: 设备点检` | 模型把中文当节点名，系统做了**参数修复**（回退到检索到的 `fact:f50`），所以 `ok: true` |
| 只有 0–1 ms 的工具耗时 | 工具本身是本地检索，慢的是模型推理（每次约 9–10 秒） |
| 最终 `pending_confirmation` | Agent 不直接出结论，必须人工确认 |

## 四、如何复现

```bash
# 1. 起服务（需 Ollama + qwen3:4b 才能走 llm 模式）
cd src && ./run.ps1

# 2. 取令牌
curl -s -X POST http://127.0.0.1:8010/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"teacher","password":"teacher123"}'

# 3. 跑 Agent
curl -s -X POST http://127.0.0.1:8010/agent/run \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"student":"S-2026","course":"机电一体化·设备维护","task":"设备点检与交接",
       "observations":["6 月 3 日点检表漏填润滑项","交接班记录未签名，次日重复停机"]}'
```

## 五、模型不可用时的行为

| 情况 | `mode` | 说明 |
| --- | --- | --- |
| Ollama 在跑且模型已拉取 | `llm` | 模型决定工具与参数 |
| Ollama 未启动 | `scripted` | 走固定的三步计划（检索 → 红线 → 图谱） |
| 模型返回不可解析 | `scripted_after_empty_plan` | 记录原因，不伪装成模型决策 |

三种模式的功能结果一致（都能产出建议或拦截），差别只在「谁决定下一步」——`mode` 字段如实标注，这是本项目对「纸面 Agent」问题的正面回应。

## 六、模型层调用日志（另一条证据）

`advice.py` 每次调用都会记录：

```json
{"used": true, "model": "qwen3:4b", "rejected": 0}
```

失败时记录 `{"used": false, "fallback": "rule", "reason": "llm_error: URLError"}`，
不会出现「没调用却显示成功」的情况。
