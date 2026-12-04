import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from anzhuo import memory_tool
from anzhuo.engines import claude, codex
from anzhuo.report import Turn
from anzhuo.sessions import Job, Registry, Runner, Session


def human_job(**kwargs):
    job = Job('回忆周末的安排', personal=True, via='web', memory_search_enabled=True)
    for key, value in kwargs.items():
        setattr(job, key, value)
    return job


def test_query_bound_to_current_owner_and_session(tmp_path):
    s = Session(5, '合成对话', str(tmp_path), owner='user', root=str(tmp_path))
    turn = Turn(started=1)
    runner = SimpleNamespace(recall_memory=AsyncMock(side_effect=['虚构证据 #2', '']))
    lookup = memory_tool.recall_tool(runner, s, turn, human_job())
    assert set(lookup.input_schema['properties']) == {'query'}
    for args in ({'query': '周末', 'owner': 'admin'}, {'query': ''}, {'query': 'a'*161}, {'query': '周末\n\t安排'}):
        assert asyncio.run(lookup.handler(args))['isError']
    runner.recall_memory.assert_not_called()
    result = asyncio.run(lookup.handler({'query': ' 休息日 '}))
    runner.recall_memory.assert_awaited_once_with(s, '休息日')
    assert result['content'][0]['text'] == '虚构证据 #2' and turn.memory_referenced
    # 用户在本轮中途关闭记忆，后续调用得到空结果；工具没有缓存旧回答。
    assert '未找到' in asyncio.run(lookup.handler({'query': '休息日'}))['content'][0]['text']
    turn.accepting = False
    assert asyncio.run(lookup.handler({'query': '周末'}))['isError']
    assert runner.recall_memory.await_count == 2


@pytest.mark.parametrize('override', [
    {'personal': False}, {'memory_search_enabled': False}, {'via': 'auto'}, {'via': 'schedule'},
    {'schedule_id': 'fixture'}, {'delegation_result': object()}, {'model_override': 'fixture'},
])
def test_non_human_or_disabled_job_has_no_tool(tmp_path, override):
    s = Session(1, '', str(tmp_path))
    assert not memory_tool.recall_tool(SimpleNamespace(recall_memory=AsyncMock()), s, Turn(started=1), human_job(**override))


@pytest.mark.parametrize('disabled', [False, True])
def test_claude_registers_read_only_tool_and_denies_child_calls(tmp_path, monkeypatch, disabled):
    runner = Runner(Registry(tmp_path/'sessions.json'), None)
    runner.recall_memory = AsyncMock(return_value='合成记忆')
    s = Session(2, '', str(tmp_path), owner='member', root=str(tmp_path/'member'))
    opts = []
    class Client:
        def __init__(self, options): opts.append(options)
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): pass
        async def get_context_usage(self): return {}

    monkeypatch.setattr(claude, 'ClaudeSDKClient', Client)
    monkeypatch.setattr(claude, 'create_sdk_mcp_server', lambda name, tools: tools)
    monkeypatch.setattr(claude.fence_mod, 'ensure_tmp', lambda owner: tmp_path/'temporary')
    monkeypatch.setattr(claude.ClaudeEngine, '_read', AsyncMock(return_value=('收到', [])))
    asyncio.run(claude.ClaudeEngine().run(runner, s, human_job(memory_search_enabled=not disabled), Turn(started=1)))
    options, = opts
    tools = {t.name for t in options.mcp_servers['anzhuo']}
    assert (memory_tool.NAME in tools) is not disabled
    assert 'send_files' in tools and 'delegate_code' not in tools
    if not disabled:
        data = {'tool_name': memory_tool.MCP_NAME, 'tool_input': {'query': '周末'}}
        guard, = [h for h in options.hooks['PreToolUse'] if h.matcher == memory_tool.MCP_NAME]
        assert not asyncio.run(guard.hooks[0](data, '', None))
        deny = asyncio.run(guard.hooks[0](data | {'agent_id': 'child'}, '', None))
        assert deny['hookSpecificOutput']['permissionDecision'] == 'deny'
        assert asyncio.run(claude.ClaudeEngine.fence(s)(data, '', None)) == {}


@pytest.mark.parametrize('mode', ['main', 'resumed-disabled', 'role'])
def test_codex_registers_tool_and_checks_thread_and_turn(tmp_path, monkeypatch, mode):
    runner = Runner(Registry(tmp_path/'sessions.json'), None)
    runner.recall_memory = AsyncMock(return_value='来自对话 #15 的历史')
    if mode == 'role':
        runner.role = lambda _: {'append': '专用任务'}
    s = Session(7, '', str(tmp_path), engine='codex')
    if mode == 'resumed-disabled':
        s.codex_id = 'fixture-thread'
    job = human_job(memory_search_enabled=mode != 'resumed-disabled')
    calls = []
    class Conn:
        model, turn_status = 'fixture-model', 'completed'
        thread_id, turn_id = 'fixture-thread', 'active-turn'
        def __init__(self, cwd, event, reply, **opts):
            self.reply, self.done = reply, asyncio.Event()
            names = {x['name'] for x in opts['tools']}
            assert 'delegate_simple' in names
            assert (memory_tool.NAME in names) == (mode == 'main')
        async def start(self): pass
        async def open_thread(self, *args): return self.thread_id
        async def close(self): pass
        async def start_turn(self, *args):
            params = {'threadId': self.thread_id, 'turnId': self.turn_id, 'tool': memory_tool.NAME, 'arguments': {'query': '周末'}}
            for patch in ({'threadId': 'child-thread'}, {'turnId': 'old-turn'}, {}):
                calls.append(await self.reply('item/tool/call', params | patch))
            self.done.set()
            return self.turn_id
    monkeypatch.setattr(codex.codex_conn, 'CodexConn', Conn)
    monkeypatch.setattr(codex.Checkpoints, 'capture', lambda *args: '')
    asyncio.run(codex.CodexEngine().run(runner, s, job, Turn(started=1)))
    assert [x['success'] for x in calls] == [False, False, mode == 'main']
    if mode == 'main':
        assert '#15' in calls[-1]['contentItems'][0]['text']
        runner.recall_memory.assert_awaited_once_with(s, '周末')
    else:
        runner.recall_memory.assert_not_called()
