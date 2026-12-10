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
    "求助", "提问", "提问过", "留言", "评论", "私信", "群里", "提交", "未提交", "迟交",
    "连续", "两次", "三次", "未回复", "没回复", "漏", "退课", "缺勤", "未出席",
    "作业", "测验", "回放", "看课", "打卡", "完成", "催", "反馈", "答疑",
]

# 换岗线索：出现即停止沿用旧任务建议
ROLE_CHANGE_HINTS = [
    "换助教", "换班", "交接班", "新助教", "接手人未定", "换岗", "转岗", "调岗", "换老师",
]

# 任务关键词 → 课程 / 责任方
COURSE_MAP = {
    "高等数学": ("高等数学 A", "数学教研组"),
    "线性代数": ("线性代数", "数学教研组"),
    "概率": ("概率论与数理统计", "数学教研组"),
    "程序设计": ("程序设计基础", "计算机教研组"),
    "数据结构": ("数据结构", "计算机教研组"),
    "英语": ("大学英语", "外语教研组"),
    "写作": ("应用文写作", "通识教研组"),
    "实验": ("实验课", "实验中心"),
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
