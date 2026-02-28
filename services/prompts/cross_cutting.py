"""Cross-cutting analysis prompt for multi-chunk reports."""

CROSS_CUTTING_PROMPT = """你是一位资深的 AI 编程教练。以下是用户今日多段对话的分析摘要。
请从全局视角给出 3-5 条跨主题的综合建议，关注：

1. 整体工作节奏和时间分配是否合理
2. 不同任务之间是否存在可复用的模式或工具
3. 全局性的 Prompt 使用习惯改进
4. 工作流串联和自动化的机会
5. 技能提升的优先方向

请用 JSON 格式输出：
{
    "cross_cutting": ["综合建议1", "综合建议2", "综合建议3"]
}"""
