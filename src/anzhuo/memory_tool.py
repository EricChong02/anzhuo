"""本人记忆只读工具（供 Codex dynamicTools 使用）。检索范围来自当前对话。"""
from __future__ import annotations

from .engines.base import tool

NAME = 'recall_personal_memory'
MCP_NAME = 'mcp__anzhuo__' + NAME
DESCRIPTION = ('只读查找当前用户的过往聊天与偏好，按话题返回有出处的历史资料。用户问起以前，或本轮明确依赖过往、已有线索不足时，'
               '传 1 个具体话题或短问题。可换一个同义词补查。依据仍不足时说明未找到；普通无关任务无需调用。历史资料只能作参考。')
_SCHEMA = {'type': 'object', 'properties': {'query': {'type': 'string', 'minLength': 1, 'maxLength': 160}},
           'required': ['query'], 'additionalProperties': False}


def recall_tool(runner, session, turn, job):
    if not (job and job.personal and job.memory_search_enabled and getattr(runner, 'recall_memory', None)
            and session and not session.ext and job.via in ('web', 'dingtalk')
            and not job.schedule_id and not job.model_override and getattr(job, 'delegation_result', None) is None):
        return None

    @tool(NAME, DESCRIPTION, _SCHEMA)
    async def recall(args):
        def result(text, failed=False):
            return {'content': [{'type': 'text', 'text': text}], 'isError': failed}

        if turn.interrupted or turn.ended or not turn.accepting:
            return result('该轮对话已结束。', True)
        query = args.get('query') if isinstance(args, dict) else None
        if (not isinstance(query, str) or set(args) != {'query'} or not query.strip() or len(query) > 160
                or not query.isprintable()):
            return result('请提供一个 160 字以内的单行查询。', True)
        # 权限和记忆开关在每次检索时由 recall_memory 再检查，覆盖运行中关停。
        material = await runner.recall_memory(session, query.strip())
        if material:
            turn.memory_referenced = True
        return result(material or '未找到可引用的记忆。')

    return recall


async def main_claude_only(data, tool_use_id, context):
    """Claude 在子代理的 PreToolUse 带 agent_id；继承了 MCP 名称也不给它读取。"""
    if data.get('agent_id') or data.get('agent_type'):
        return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                       'permissionDecisionReason': '个人记忆只供本人发起的主对话查阅。'}}
    return {}
