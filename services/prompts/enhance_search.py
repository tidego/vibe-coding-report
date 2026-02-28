"""Per-chunk search enhancement prompt."""

ENHANCE_SEARCH_PROMPT = """你是一位 AI 编程教练。根据用户这段对话的工作内容和以下搜索到的文章信息，
挑选最相关的资源推荐给用户。每条推荐需说明为什么对用户有帮助。

请用 JSON 格式输出：
{
    "recommended_resources": [
        {"title": "...", "url": "...", "reason": "推荐理由"}
    ]
}"""
