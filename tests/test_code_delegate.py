import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from anzhuo import code_delegate as d
from anzhuo.codex import CodexConn
from anzhuo.report import Turn
from anzhuo.sessions import Job, Registry, Runner, Session


def args(**kw):
    values = dict(kind='backend', task='实现批量统计', why='有清楚接口和独立测试',
                  paths=['stats.py', 'test_stats.py'], acceptance='支持空输入和负数')
    return {**values, **kw}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    source = tmp_path / 'project'
    source.mkdir()
    (source / 'stats.py').write_text('# 当前工作树的内容\n')
    with (source / 'unrelated.bin').open('wb') as blob:
        blob.truncate(52 * 1024 * 1024)
    registry = Registry(tmp_path / 'data' / 'sessions.json')
    parent = registry.add(Session(registry.reserve_num(), '主任务', str(source)))

    async def done(session, turn):
        pass

    async def limits():
        return {'five_hour': (.2, None), 'seven_day': (.3, None)}

    monkeypatch.setattr(d, 'rate_limits', limits)
    runner = Runner(registry, done, max_parallel=1)

    async def refresh(*args, **kwargs):
        pass

    monkeypatch.setattr(runner, 'refresh_usage', refresh)
    monkeypatch.setattr(runner, 'refresh_gpt_usage', refresh)
    return source, runner, parent


def test_handoff_runs_a_visible_codex_conversation_in_same_project(setup, monkeypatch):
    source, runner, parent = setup
    calls, results = [], []

    async def run(session, job, turn):
        if session.num == parent.num:
            results.append(await runner._delegate_code(session, turn, args()))
            turn.final_text = '已核验'
            return
        calls.append((session, job))
        assert Path(session.cwd) == source.resolve()
        assert (Path(session.cwd) / 'stats.py').read_text() == '# 当前工作树的内容\n'
        (source / 'stats.py').write_text('def total(xs): return sum(xs)\n')
        turn.changed_files.append('stats.py')
        turn.final_text = '已修改统计函数，并验证了空输入'
        turn.usage = {'codex': {'total': 100}}

    monkeypatch.setattr(runner, '_run', run)
    async def go():
        runner.submit(parent, Job(text='主会话任务'))
        await asyncio.wait_for(runner.workers[parent.num], 3)
        row, = results
        child, job = calls[0]
        assert row['state'] == 'completed' and row['child_num'] == child.num
        assert child.engine == 'codex' and child.owner == parent.owner
        assert child.model == 'gpt-6.2-astra' and child.effort == 'medium'   # 后端：Astra、中等思考；其余 Sol、高思考
        assert d.PICK['*'] == {'model': 'gpt-6.2-sol', 'effort': 'high'}
        assert runner.registry.current == parent.num
        assert child in runner.registry.visible(parent.owner)
        assert job.delegation_result is not None and 'test_stats.py' in job.text
        assert 'def total' in (source / 'stats.py').read_text()
        assert Path(row['report']).read_text() == '已修改统计函数，并验证了空输入'
        assert 'patch' not in row and not Path(row['report']).with_name('work').exists()
        assert row['attempts'][0]['tokens'] == {'total': 100}
        assert any(f'#{child.num}' in e['text'] for e in runner.last[parent.num].timeline)

    asyncio.run(go())


def test_one_revision_resumes_same_conversation_with_same_scope(setup, monkeypatch):
    _, runner, parent = setup
    turn = Turn(started=1)
    calls = []

    async def run(session, job, child_turn):
        calls.append(session.num)
        child_turn.final_text = '已处理'
        child_turn.usage = {'codex': {'total': len(calls) * 100}}

    monkeypatch.setattr(runner, '_run', run)
    async def go():
        first = await runner._delegate_code(parent, turn, args())
        second = await runner._delegate_code(parent, turn, args(job_id=first['job_id'], task='补负数测试'))
        assert second['rounds'] == 2
        assert calls == [first['child_num']] * 2
        assert [a['tokens']['total'] for a in second['attempts']] == [100, 100]
        with pytest.raises(ValueError, match='最多追加一次'):
            await runner._delegate_code(parent, turn, args(job_id=first['job_id']))
        with pytest.raises(ValueError, match='其他任务'):
            await runner._delegate_code(parent, Turn(started=2), args(job_id=first['job_id']))

    asyncio.run(go())


@pytest.mark.parametrize('limits', [{}, {'five_hour': (.9, None)}, {'seven_day': (1, None)}])
def test_quota_unknown_or_tight_skips_before_opening_dialogue(setup, monkeypatch, limits):
    _, runner, parent = setup
    async def read():
        return limits

    monkeypatch.setattr(d, 'rate_limits', read)
    row = asyncio.run(runner._delegate_code(parent, Turn(started=1), args()))
    assert row['state'] == 'skipped' and 'child_num' not in row
    assert list(runner.registry.sessions) == [parent.num]


def test_parent_stop_also_stops_child_dialogue(setup, monkeypatch):
    source, runner, parent = setup
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def run(session, job, turn):
        runner.live[session.num] = NS(interrupt=interrupt)
        (source / 'stats.py').write_text('# 子任务已经改了一部分\n')
        entered.set()
        try:
            await stopped.wait()
        finally:
            runner.live.pop(session.num, None)

    async def interrupt():
        stopped.set()

    monkeypatch.setattr(runner, '_run', run)
    async def go():
        turn = Turn(started=1)
        runner.turns[parent.num] = turn
        task = asyncio.create_task(runner._delegate_code(parent, turn, args()))
        await entered.wait()
        assert await runner.stop(parent.num)
        result = await task
        assert result['state'] == 'cancelled'
        assert '核对项目' in result['error']
        assert stopped.is_set() and not runner.image_tasks
        assert (source / 'stats.py').read_text() == '# 子任务已经改了一部分\n'
        child = next(s for s in runner.registry.sessions.values() if s.num != parent.num)
        assert runner.last[child.num].interrupted
        row = json.loads(next((runner.registry.path.parent / 'code_jobs').glob('*/job.json')).read_text())
        assert row['state'] == 'cancelled'

    asyncio.run(go())


def test_runner_blocks_fenced_and_stopped(tmp_path):
    async def go():
        runner = Runner(Registry(tmp_path / 'sessions.json'), None)
        for session, turn in [(Session(1, '受限', str(tmp_path), root=str(tmp_path)), Turn(started=0)),
                              (Session(2, '停止', str(tmp_path)), Turn(started=0, interrupted=True))]:
            result = await runner._delegate_code(session, turn, args())
            assert result['state'] == 'skipped' and not hasattr(runner, 'code_delegate')

    asyncio.run(go())


def test_delegated_codex_uses_restricted_connection_settings():
    async def go():
        c = CodexConn('/tmp/original-project', lambda *a: None, delegated=True)
        seen = []

        async def request(method, params):
            seen.append(params)
            if method == 'thread/fork':
                assert params['attachToSource'] and params['threadId'] == 'dedicated'
                return {'thread': {'id': 'hidden', 'attachedToThreadId': 'dedicated'}}
            return {'thread': {'id': 'dedicated'}}

        c.request = request
        assert await c.open_thread(None, '规则') == 'hidden'
        assert seen[-1]['config'] == seen[0]['config']
        assert seen[0]['cwd'] == '/tmp/original-project'
        assert seen[0]['sandbox'] == 'workspace-write'
        sandbox = seen[0]['config']['sandbox_workspace_write']
        assert not sandbox['network_access'] and not sandbox['writable_roots']
        assert sandbox['exclude_slash_tmp'] and sandbox['exclude_tmpdir_env_var']
        assert not seen[0]['config']['features']['multi_agent']

    asyncio.run(go())


def test_sdk_exposes_only_unfenced_tool(tmp_path, monkeypatch):
    from anzhuo.engines import claude
    monkeypatch.setattr(claude, 'create_sdk_mcp_server', lambda name, tools: tools)
    runner = Runner(Registry(tmp_path / 'sessions.json'), None)
    normal = claude.ClaudeEngine.tools(runner, Turn(started=0), Session(1, '普通', str(tmp_path)))
    restricted = claude.ClaudeEngine.tools(runner, Turn(started=0), Session(2, '受限', str(tmp_path), root=str(tmp_path)))
    assert 'delegate_code' in {t.name for t in normal}
    assert 'delegate_code' not in {t.name for t in restricted}


def test_reported_out_of_scope_edit_requires_parent_attention(setup, monkeypatch):
    _, runner, parent = setup

    async def run(session, job, turn):
        turn.final_text = '写完了'
        turn.changed_files.append('unrelated.bin')

    monkeypatch.setattr(runner, '_run', run)
    row = asyncio.run(runner._delegate_code(parent, Turn(started=1), args()))
    assert row['state'] == 'failed' and '范围外的改动' in row['error']
    assert row['child_num'] != parent.num
