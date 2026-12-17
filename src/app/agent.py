"""Agent 工作流：规划 → 调工具 → 观察 → 出结论，全程留痕。

工具集：
    search_docs      检索业务文档（BM25）
    graph_neighbors  查知识图谱一跳邻居
    check_redlines   检查敏感属性与行为实例

模型可用时由模型决定每一步调用；不可用时走确定性脚本计划（同样三工具、同样留痕），
并在 trace 里标明 mode=scripted，不假装是模型决策。
"""
from __future__ import annotations

import json
import re
import re
import time
import urllib.request
from typing import Any, Dict, List, Optional

from . import advice as advice_mod
from . import policy
from . import core, kb

TOOLS = [
    {"name": "search_docs", "args": {"query": "string"}, "desc": "检索业务文档片段，返回命中与出处"},
    {"name": "graph_neighbors", "args": {"node_id": "string"}, "desc": "查知识图谱中某节点的一跳邻居"},
    {"name": "check_redlines", "args": {"text": "string"}, "desc": "检查文本是否含敏感属性或缺少行为实例"},
]

PLANNER_PROMPT = """调用工具，不要解释。

可用：search_docs(检索文档) / graph_neighbors(图谱邻居) / check_redlines(红线检查)

课程：{course}
任务：{task}
记录：{observations}

只输出一行 JSON，两种之一：
{{"tool":"search_docs","args":{{"query":"设备点检"}}}}
{{"done":true}}"""

MAX_STEPS = 4


def _now() -> float:
    return time.time()


def _call_llm(prompt: str) -> Optional[str]:
    cfg = core.CONFIG.get("llm", {})
    if not cfg.get("enabled"):
        return None
    try:
        from . import llm as llm_fw
        got = llm_fw.complete(prompt, num=200, json_mode=True)
        if got and (got.get("text") or "").strip():
            return got["text"]
    except Exception:  # noqa: BLE001
        pass
    body = json.dumps({"model": cfg["model"], "prompt": prompt, "stream": False,
                       "format": "json", "think": False,
                       "options": {"temperature": 0.1, "num_predict": 200}}).encode()
    req = urllib.request.Request(cfg["base_url"].rstrip("/") + "/api/generate",
                                 data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=cfg.get("timeout", 120)) as resp:
            return json.loads(resp.read()).get("response", "")
    except Exception:  # noqa: BLE001
        return None


def _run_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "search_docs":
        q = str(args.get("query", "")).strip()[:120]
        if not q:
            return {"tool": name, "query": "", "hits": [], "error": "empty_query"}
        hits = kb.search(q, 3)
        return {"tool": name, "query": q,
                "hits": [{"path": h["path"], "heading": h["heading"], "score": h["score"],
                          "facts": h.get("facts", [])[:3]} for h in hits]}
    if name == "graph_neighbors":
        nid = str(args.get("node_id", "")).strip()
        nb = kb.load_graph().neighbors(nid, 1)
        if not nb["found"]:
            return {"tool": name, "node": nid, "found": False,
                    "error": "node_not_found", "hint": "需要形如 fact:f42 或 role:fu"}
        return {"tool": name, "node": nid, "found": nb["found"],
                "nodes": [{"id": n["id"], "type": n["type"], "label": n.get("label", "")[:40]}
                          for n in nb.get("nodes", [])][:8]}
    if name == "check_redlines":
        text = str(args.get("text", ""))
        # 与 /advice 共用 policy.evaluate：同一输入必得同一结论（评审指出的双判断冲突）
        verdict = policy.evaluate(text)
        return {"tool": name, "sensitive": verdict["flags"]["sensitive"],
                "has_behavior_example": verdict["flags"]["has_behavior"],
                "role_changed": verdict["flags"]["role_changed"],
                "suggested_status": verdict["status"],
                "blocked": verdict["blocked"]}
    return {"tool": name, "error": "unknown_tool"}


def _scripted_plan(course: str, task: str, observations: List[str]) -> List[Dict[str, Any]]:
    """模型不可用时的确定性计划：同样的三个工具，同样的留痕。"""
    query = " ".join(x for x in (course, task, "岗位任务 行为实例 验收") if x)
    return [
        {"tool": "search_docs", "args": {"query": query}},
        {"tool": "check_redlines", "args": {"text": " ".join(observations)}},
        {"tool": "graph_neighbors", "args": {"node_id": "fact:f42"}},
    ]


def _first_fact(trace: List[Dict[str, Any]]) -> Optional[str]:
    for t in reversed(trace):
        if t["result"].get("tool") == "search_docs":
            for h in t["result"].get("hits", []):
                for f in h.get("facts", []):
                    return f"fact:{f}"
    return None


def _parse_step(raw: str) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0:
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return None
    if data.get("done"):
        return {"done": True}
    tool = data.get("tool")
    if tool not in {t["name"] for t in TOOLS}:
        return None
    return {"tool": tool, "args": data.get("args", {})}


def run(actor: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    course = str(payload.get("course", "")).strip()
    task = str(payload.get("task", "")).strip()
    observations = [str(o).strip() for o in payload.get("observations", []) if str(o).strip()]

    trace: List[Dict[str, Any]] = []
    mode = "llm"

    import urllib.parse  # noqa: F401  (保持与其它模块一致)
    prompt = PLANNER_PROMPT.format(
        course=course or "（未提供）", task=task or "（未提供）",
        observations="\n".join(f"O{i}: {o}" for i, o in enumerate(observations, 1)) or "（空）",
    )
    first = _call_llm(prompt)
    if first is not None and _parse_step(first) is None:
        first = _call_llm(prompt + "\n\n只输出 JSON，以 { 开头、以 } 结尾，不要角色设定。")
    if first is None:
        mode = "scripted"
        plan = _scripted_plan(course, task, observations)
        for step in plan:
            t0 = _now()
            result = _run_tool(step["tool"], step["args"])
            trace.append({"step": len(trace) + 1, "tool": step["tool"], "args": step["args"],
                          "result": result, "ms": round((_now() - t0) * 1000)})
    else:
        raw: Optional[str] = first
        for _ in range(MAX_STEPS):
            step = _parse_step(raw or "")
            if not step or step.get("done"):
                break
            t0 = _now()
            args = dict(step["args"] or {})
            if step["tool"] == "search_docs" and not str(args.get("query", "")).strip():
                args["query"] = task or course or "岗位任务"
            if step["tool"] == "graph_neighbors":
                nid = str(args.get("node_id", "")).strip()
                if not nid.startswith(("fact:", "role:", "req:", "metric:", "decision:")):
                    seed = _first_fact(trace) or "fact:f42"
                    args["node_id"] = seed
            result = _run_tool(step["tool"], args)
            if result.get("error") == "empty_query":
                result = _run_tool("search_docs", {"query": task or course or "岗位任务"})
            trace.append({"step": len(trace) + 1, "tool": step["tool"], "args": args,
                          "result": result, "ms": round((_now() - t0) * 1000)})
            prompt += f"\n上一步结果：{json.dumps(result, ensure_ascii=False)[:600]}\n下一步："
            raw = _call_llm(prompt)
        if not trace:
            mode = "scripted_after_empty_plan"
            for step in _scripted_plan(course, task, observations):
                t0 = _now()
                trace.append({"step": len(trace) + 1, "tool": step["tool"], "args": step["args"],
                              "result": _run_tool(step["tool"], step["args"]),
                              "ms": round((_now() - t0) * 1000)})

    # 汇总工具观察，交给建议生成（沿用红线与引用校验）
    ctx_facts: List[str] = []
    blocked = False
    for t in trace:
        r = t["result"]
        if r.get("tool") == "search_docs":
            for h in r.get("hits", []):
                ctx_facts.extend(h.get("facts", []))
        if r.get("tool") == "check_redlines" and r.get("blocked"):
            blocked = True

    draft = advice_mod.draft(actor, {"student": payload.get("student", ""), "course": course,
                                     "task": task, "observations": observations})

    # 红线优先：工具已经判定不能给建议时，不允许返回一条待确认建议（评审指出的矛盾）
    role_changed = any(t["result"].get("role_changed") for t in trace)
    if blocked and role_changed:
        # 换岗不是"不能给建议"，而是"旧任务不再适用"：转人工确认新任务，且不给建议
        draft["status"] = "needs_human"
        draft["suggestions"] = []
        draft.setdefault("blockers", []).append("Agent 红线：检测到换岗，需人工确认新岗位任务与接手人后再生成建议")
        draft["confidence"] = min(float(draft.get("confidence", 0)), 0.35)
    elif blocked:
        draft["status"] = "blocked"
        draft["suggestions"] = []
        if "红线" not in " ".join(draft.get("blockers", [])):
            draft.setdefault("blockers", []).append("Agent 红线：缺少可核对的行为实例或涉及敏感属性，停止自动建议")
        draft["confidence"] = min(float(draft.get("confidence", 0)), 0.3)

    result = {
        "mode": mode,
        "steps": len(trace),
        "tools_used": sorted({t["tool"] for t in trace}),
        "trace": trace,
        "facts": sorted(set(ctx_facts))[:8],
        "redline_blocked": blocked,
        "advice": draft,
    }
    core.audit("agent.run", actor, "", {"mode": mode, "steps": len(trace),
                                        "tools": result["tools_used"]})
    return result
