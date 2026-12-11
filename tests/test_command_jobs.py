import asyncio
import json
from pathlib import Path
import time

import pytest

from anzhuo import command_jobs
from anzhuo.command_jobs import CommandJobs, read, save


@pytest.mark.parametrize('command,state,code', [('echo hello', 'completed', 0), ('echo broken; exit 7', 'failed', 7)])
def test_real_exit_and_reconnect(tmp_path, command, state, code):
    async def go():
        seen = []
        jobs = CommandJobs(tmp_path / 'jobs')
        result = await jobs.run(1, str(tmp_path), command, '验收', 5, seen.append)
        assert result['state'] == state and result['exit_code'] == code
        assert seen[0]['state'] == 'running' and seen[-1]['state'] == state
        # 重建管理器仍能读到退出码；元数据不保存命令或输出内容。
        got = CommandJobs(jobs.root).status(1, result['job_id'])
        assert got['state'] == state and got['tail'].strip()
        assert jobs.recent(1)[0]['job_id'] == result['job_id'] and not jobs.recent(2)
        raw = json.loads((jobs.root / result['job_id'] / 'state.json').read_text())
        assert 'command' not in raw and 'tail' not in raw
        with pytest.raises(ValueError):
            jobs.status(2, result['job_id'])
        with pytest.raises(ValueError):
            jobs.status(1, '../state')
    asyncio.run(go())


def test_timeout_and_cancel_reap_child(tmp_path):
    async def go():
        jobs, seen = CommandJobs(tmp_path / 'jobs'), []
        result = await jobs.run(1, str(tmp_path), 'sleep 60', '超时', 1, seen.append)
        assert result['state'] == 'timeout' and result['exit_code'] is None
        seen.clear()
        task = asyncio.create_task(jobs.run(1, str(tmp_path), 'sleep 60', '停止', 60, seen.append))
        while not seen or 'pid' not in seen[-1]:
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert seen[-1]['state'] == 'interrupted'
        import os
        with pytest.raises(ProcessLookupError):
            os.kill(seen[-1]['pid'], 0)
    asyncio.run(go())


def test_stale_heartbeat_is_not_success(tmp_path):
    p = tmp_path / 'state.json'
    save(p, dict(state='running', heartbeat=time.time() - 30, exit_code=None))
    assert read(p)['state'] == 'interrupted' and read(p)['exit_code'] is None


def test_caller_exit_does_not_kill_supervised_job(tmp_path):
    import subprocess
    import sys
    script = '''
import asyncio, os, sys
from anzhuo.command_jobs import CommandJobs
async def main():
    def progress(data):
        if data.get('pid'):
            os._exit(0)
    await CommandJobs(sys.argv[1]).run(1, sys.argv[2], 'sleep 2; echo survived', '独立运行', 10, progress)
asyncio.run(main())
'''
    subprocess.run([sys.executable, '-c', script, str(tmp_path / 'jobs'), str(tmp_path)], check=True, timeout=10)
    state = next((tmp_path / 'jobs').glob('*/state.json'))
    deadline = time.monotonic() + 10
    while read(state)['state'] == 'running' and time.monotonic() < deadline:
        time.sleep(0.1)
    assert read(state)['state'] == 'completed'
    assert (state.parent / 'output.log').read_text().strip() == 'survived'


def test_live_command_list_only_shows_running_commands():
    import subprocess
    source = (Path(command_jobs.__file__).parent / 'static/app/core.js').read_text()
    function = source[source.index('function agentsHTML('):source.index('function procHTML(')]
    program = 'const esc=s=>s;const dur=s=>s;' + function
    program += """
const finished = ['done', 'failed', 'stopped'].map((status, i) =>
  ({name: '结束命令' + i, kind: '命令', status, secs: 3}));
const running = {name: '进行中的命令', kind: '命令', status: 'running', secs: 2};
console.log(agentsHTML(finished) || '空列表');
console.log(agentsHTML([...finished, running], true));
"""
    empty, html = subprocess.check_output(['node', '-e', program], text=True).splitlines()
    assert empty == '空列表'
    assert '1 条后台命令在运行' in html and '进行中的命令' in html
    assert '结束命令' not in html and '含已结束任务' not in html
