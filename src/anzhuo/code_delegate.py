"""在同一工作目录新开 GPT 对话，顺序交接一块代码工作。"""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .codex import rate_limits
from .engines import CODEX
from .collaboration import job_path, save
from .report import brief

if TYPE_CHECKING:
    from .report import Turn
    from .sessions import Runner, Session

# batch：批量机械活（多文件按规则审查并写报告、批量替换改名、写测试或压测脚本、补文档）——在 Claude 长对话里做最贵
KINDS = ('backend', 'algorithm', 'data', 'performance', 'batch')
# 作者 2026-12-05：后端活用 GPT Astra、中等思考（GPT 改后端强）；其余用 Sol、高思考
PICK = {'backend': {'model': 'gpt-6.2-astra', 'effort': 'medium'}, '*': {'model': CODEX.DEFAULT_MODEL, 'effort': 'high'}}

RULES = """这是主会话交接给你的子任务。使用当前项目目录，只处理列出的改动范围。
保留项目里其他人已有的改动。要改范围外的文件时先报告原因，等主会话核验。不要提交、推送、部署或继续委派。
执行本任务的相关测试，说明实际改了哪些文件、跑了哪些测试、还有什么未验证。主会话会另行验收。"""


def code_scope(values) -> list[str]:
    if not isinstance(values, list) or not values:
        raise ValueError('必须列出允许修改的项目相对路径')
    paths = []
    for value in values:
        if not isinstance(value, str) or not value.strip() or '\0' in value or '\\' in value:
            raise ValueError('委派范围必须是具体的项目相对文件或目录')
        path = Path(value)
        if path.is_absolute() or not path.parts or any(part.casefold() in ('..', '.git') for part in path.parts):
            raise ValueError('委派范围必须是具体的项目相对文件或目录')
        paths.append(path.as_posix())
    return list(dict.fromkeys(paths))


class CodeDelegator:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.sem = asyncio.Semaphore(1)  # 独立于普通对话名额，主会话等待时也能启动
        for path in (data_dir / 'code_jobs').glob('*/job.json'):
            try:
                row = json.loads(path.read_text())
                if row['state'] in ('queued', 'running'):
                    row.update(state='interrupted', error='服务重启，检查原项目后再决定，未自动重跑')
                    save(path, row)
            except (OSError, ValueError, KeyError):
                continue

    async def run(self, runner: Runner, parent: Session, turn: Turn, args: dict, progress, timeout: float = 1200) -> dict:
        from .sessions import Job, Session

        for key in ('task', 'why', 'acceptance'):
            if not isinstance(args.get(key), str) or not args[key].strip():
                raise ValueError('委派必须写明任务、理由和验收标准')
        if args.get('kind') not in KINDS:
            raise ValueError('只委派成块的后端、算法、数据处理、性能任务或批量机械活')
        source = Path(parent.cwd).resolve()
        scope = code_scope(args.get('paths'))
        for path in scope:
            target = source / path
            if not target.resolve().is_relative_to(source):
                raise ValueError(f'委派路径指向项目外：{path}')

        job_id = args.get('job_id') or secrets.token_hex(8)
        path = job_path(self.data_dir, 'codex', job_id)
        parent_turn = f'{parent.num}-{int(turn.started)}'
        child = None
        if args.get('job_id'):
            row = json.loads(path.read_text())
            if row['parent_num'] != parent.num or row.get('parent_turn') != parent_turn or row['source'] != str(source):
                raise ValueError('不能继续其他任务的委派')
            if not row.get('child_num'):
                raise ValueError('这是旧版隔离委派，请先核对已有补丁，由主会话负责后续修正')
            if (row['state'] != 'completed' or row.get('accepted') is True or row['rounds'] >= 2
                    or set(code_scope(row['scope'])) != set(scope)):
                raise ValueError('仅可追加已完成的同范围任务，最多追加一次审查修正')
            child = runner.registry.mine(row['child_num'], parent.owner)
            if not child or child.engine != 'codex' or Path(child.cwd).resolve() != source or runner.busy(child.num):
                raise ValueError('原 GPT 对话已不可用或正在进行其他工作')
        else:
            row = dict(job_id=job_id, parent_num=parent.num, parent_turn=parent_turn, backend='codex',
                       kind=args['kind'], attempts=[], source=str(source), rounds=0, created=time.time(), scope=scope)
        row.update(state='queued', accepted=None)
        row.pop('error', None)
        save(path, row)

        started = time.monotonic()
        result = None
        completion = None
        stop_child = acquired = False
        try:
            progress(job_id, 'queued', '等待 GPT 代码交接')
            async with asyncio.timeout(timeout):
                await self.sem.acquire()
                acquired = True
                if turn.interrupted:
                    raise asyncio.CancelledError()
                limits = await rate_limits()
                windows = [v[0] for k, v in limits.items() if k in ('five_hour', 'seven_day')]
                if not windows or any(not isinstance(v, (int, float)) or not 0 <= v < .9 for v in windows):
                    row.update(state='skipped', error='GPT 额度未知或剩余不足 10%，交由主会话处理')
                    progress(job_id, 'skipped', row['error'])
                    return row

                if child is None:
                    child = runner.registry.add(Session(
                        num=runner.registry.reserve_num(), name=f'GPT 接手 · {brief(args["task"], 18)}',
                        cwd=str(source), owner=parent.owner, engine='codex', auto_resume=False, renamed=True,
                        **PICK.get(args['kind'], PICK['*']),
                    ), make_current=False)
                elif runner.busy(child.num):
                    raise ValueError('GPT 对话已经在做其他工作')
                row.update(child_num=child.num, state='running', rounds=row['rounds'] + 1)
                save(path, row)
                text = f"任务：{args['task']}\n\n允许修改：{json.dumps(scope, ensure_ascii=False)}\n\n验收：{args['acceptance']}\n\n{RULES}"
                completion = asyncio.get_running_loop().create_future()
                runner.submit(child, Job(text=text, via='code_handoff', delegation_result=completion))
                stop_child = True
                progress(job_id, 'running', f'GPT 已在同一项目接手 · #{child.num}')
                result = await asyncio.shield(completion)
                stop_child = False
                row['model'] = child.model or ''
                row['files'] = list(dict.fromkeys(result.changed_files))
                allowed = [source / path for path in scope]
                reported = [(source / name).resolve() for name in row['files']]
                outside = [name for name, absolute in zip(row['files'], reported)
                           if not any(absolute.is_relative_to(target) for target in allowed)]
                if result.interrupted:
                    row.update(state='cancelled', error='GPT 对话已停止，项目中可能已有改动')
                elif result.is_error or not result.final_text.strip():
                    row.update(state='failed', error=result.error or 'GPT 对话没有交回结果')
                elif outside:
                    row.update(state='failed', error=f'GPT 报告了约定范围外的改动：{", ".join(outside)}，请核对原项目')
                else:
                    report = path.with_name('report.md')
                    report.write_text(result.original_text or result.final_text, encoding='utf-8')
                    row.update(state='completed', report=str(report),
                               message=f'参考资料：GPT 在 #{child.num} 已回报。改动直接留在原项目。请核查实际 diff，并独立跑测试验收。')
                progress(job_id, row['state'], f'GPT 对话 #{child.num} 已回报，待主会话验收' if row['state'] == 'completed'
                         else f'GPT 对话 #{child.num}：{row["error"]}')
                return row
        except (TimeoutError, asyncio.CancelledError) as exc:
            cancelled = isinstance(exc, asyncio.CancelledError)
            error = '已停止代码交接' if cancelled else '等待或执行 GPT 代码交接超时'
            if stop_child:
                error += '，请核对原项目中是否已有改动'
            row.update(state='cancelled' if cancelled else 'timeout', error=error)
            if stop_child and not completion.done():
                try:
                    async with asyncio.timeout(15):
                        await runner.stop(child.num)
                        await asyncio.shield(completion)
                except Exception:  # 停止请求失败或超时，取消连接所在的工作协程
                    worker = runner.workers.get(child.num)
                    if worker:
                        worker.cancel()
                        await asyncio.gather(worker, return_exceptions=True)
                        runner.finishing.discard(child.num)
            progress(job_id, row['state'], error)
            if cancelled:
                raise
            return row
        except Exception as exc:
            row.update(state='failed', error=str(exc)[:500])
            progress(job_id, 'failed', f'GPT 代码交接失败：{row["error"]}')
            return row
        finally:
            if acquired:
                self.sem.release()
            row.update(ended=time.time())
            totals = result.usage.get('codex') if result else None
            previous = row.get('token_cumulative') or {}
            delta = {key: max(0, value - previous.get(key, 0))
                     for key, value in totals.items() if isinstance(value, (int, float))} if totals else None
            if totals:
                row['token_cumulative'] = totals
            row.setdefault('attempts', []).append({
                'tokens': delta, 'seconds': time.monotonic() - started, 'state': row['state'],
            })
            save(path, row)
