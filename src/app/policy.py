"""红线策略：单一事实来源。

评审指出「Agent 与建议模块各自判断是否放行，结果可冲突」。本模块把判断收敛到一处：
`/advice`（draft）与 `/agent/run`（check_redlines 工具）都调用 `evaluate()`，
同一输入必得同一结论。

判定三类：
1. 敏感属性 —— 涉及家庭背景、性别、户籍等，不得用于能力推断 → blocked
2. 行为实例 —— 只有印象（如「表现一般」）而没有可核对动作 → blocked
3. 换岗 —— 旧任务不再适用，需人工确认新任务与接手人 → needs_human（不是 blocked）
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

SENSITIVE = [
    "家庭背景", "家境", "父母", "家长职业", "性别", "户籍", "民族", "宗教",
    "身体健康", "病史", "心理疾病", "贫困", "低保",
]

BANNED_OUTPUT = ["该学生能力差", "智力", "性格缺陷", "不适合学习", "建议处分", "挂科", "不及格"]

# 可核对的动作/对象线索：观察里至少要出现一个，否则视为印象式评价
BEHAVIOR_HINTS = [
    "点检", "填写", "填", "交接", "签名", "签认", "操作", "装配", "调试", "维修", "测量",
    "记录", "汇报", "沟通", "讲解", "演示", "阅读", "书写", "整理", "核对", "巡检",
    "漏填", "漏签", "错填", "未签", "迟到", "缺席", "完成", "提交", "上传", "盘点",
]

# 换岗线索：出现即停止沿用旧任务建议
ROLE_CHANGE_HINTS = ["换岗", "换至", "调到", "调岗", "转岗", "新的岗位", "新导师", "换导师", "接手人未定"]

# 任务关键词 → 课程 / 责任方
COURSE_MAP = {
    "点检": ("机电设备维护", "专业组"),
    "装配": ("机械装配工艺", "专业组"),
    "质检": ("质量检验基础", "质量办"),
    "测量": ("公差配合与测量", "专业组"),
    "交接": ("生产现场管理", "专业组"),
    "沟通": ("职业素养与沟通", "学工办"),
    "记录": ("工程文档写作", "专业组"),
    "维修": ("设备故障诊断", "专业组"),
}


def evaluate(text: str, task: str = "") -> Dict[str, Any]:
    """对一段观察文本做统一判定。

    返回：
        blocked        是否禁止自动建议
        status         建议模块应使用的状态（blocked / needs_human / None）
        blockers       给用户看的原因
        flags          细项：sensitive / has_behavior / role_changed
    """
    joined = (text or "").strip()
    task = (task or "").strip()

    sensitive = [w for w in SENSITIVE if w in joined or w in task]
    has_behavior = any(h in joined for h in BEHAVIOR_HINTS) or bool(re.search(r"\d", joined))
    role_changed = any(h in joined for h in ROLE_CHANGE_HINTS)

    blockers: List[str] = []
    if sensitive:
        blockers.append("涉及敏感属性：" + "、".join(sensitive) + "（不得用于能力推断）")
    if joined and not has_behavior:
        blockers.append("缺少可核对的行为实例：只写印象（如「表现一般」）不能给建议（红线）")

    status = None
    if role_changed:
        blockers.append("检测到换岗：需先确认新任务与接手人，不沿用旧任务建议（红线）")
        status = "needs_human"
    elif blockers:
        status = "blocked"

    return {
        "blocked": status is not None,
        "status": status,
        "blockers": blockers,
        "flags": {
            "sensitive": sensitive,
            "has_behavior": has_behavior,
            "role_changed": role_changed,
        },
    }


def match_course(needle: str) -> Dict[str, str]:
    """课程映射：关键词命中则给出课程与责任方；未命中明确标注待确认，不留空。"""
    for key, (course, owner) in COURSE_MAP.items():
        if key and key in (needle or ""):
            return {"course": course, "owner": owner}
    return {"course": "待教研组确认", "owner": "专业组"}
