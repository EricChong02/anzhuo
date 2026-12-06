from types import SimpleNamespace

from anzhuo import codex


def test_isolated_home_links_shared_files(tmp_path):
    main, home = tmp_path / "main", tmp_path / "anzhuo"
    main.mkdir()
    (main / "auth.json").write_text("{}")
    (main / "AGENTS.md").write_text("rules")
    (main / "skills").mkdir()
    (main / "config.toml").write_text('model = "a"\n')
    home.mkdir()
    (home / "auth.json").write_text("stale")   # 被写成普通文件的旧凭据要挪开
    codex.ensure_isolated_home(home, main)
    assert (home / "auth.json").resolve() == (main / "auth.json").resolve()
    assert (home / "auth.json.bak").read_text() == "stale"
    assert (home / "AGENTS.md").is_symlink() and (home / "skills").is_symlink()
    assert not (home / "plugins").exists()
    assert not (home / "config.toml").is_symlink() and (home / "config.toml").read_text() == 'model = "a"\n'
    (main / "config.toml").write_text('model = "b"\n')
    codex.ensure_isolated_home(home, main)
    assert (home / "config.toml").read_text() == 'model = "b"\n'


def test_home_for_keeps_old_threads_in_main(monkeypatch, tmp_path):
    monkeypatch.setattr(codex, "isolated_home", lambda: tmp_path / "anzhuo")
    monkeypatch.setattr(codex, "main_home", lambda: tmp_path / "main")
    assert codex.home_for(SimpleNamespace(codex_id=None, codex_isolated=False)) == tmp_path / "anzhuo"
    assert codex.home_for(SimpleNamespace(codex_id="t", codex_isolated=True)) == tmp_path / "anzhuo"
    assert codex.home_for(SimpleNamespace(codex_id="t", codex_isolated=False)) == tmp_path / "main"


def test_falls_back_to_main_home_when_links_fail(monkeypatch, tmp_path):
    import asyncio
    seen = {}
    monkeypatch.setattr(codex, "isolated_home", lambda: tmp_path / "anzhuo")
    monkeypatch.setattr(codex, "main_home", lambda: tmp_path / "main")
    monkeypatch.setattr(codex, "ensure_isolated_home", lambda home: (_ for _ in ()).throw(OSError("no symlink")))
    monkeypatch.setattr(codex, "codex_bin", lambda: tmp_path / "codex")

    async def fake_exec(*args, env=None, **kw):
        seen["home"] = env["CODEX_HOME"]
        raise RuntimeError("stop")
    monkeypatch.setattr(codex.asyncio, "create_subprocess_exec", fake_exec)
    c = codex.CodexConn(str(tmp_path), lambda m, p: None)
    try:
        asyncio.run(c.start())
    except RuntimeError:
        pass
    assert seen["home"] == str(tmp_path / "main")


def test_windows_without_symlink_uses_hardlink_and_junction(monkeypatch, tmp_path):
    """模拟 Windows 普通用户：符号链接被拒，文件改用硬链接、文件夹改用目录联接（这里用 mklink 的替身）。"""
    import os
    from pathlib import Path
    main, home = tmp_path / "main", tmp_path / "anzhuo"
    main.mkdir()
    (main / "auth.json").write_text('{"v": 1}')
    (main / "skills").mkdir()
    (main / "skills" / "a.md").write_text("skill")
    real_symlink = Path.symlink_to
    calls = []

    def deny(self, target, target_is_directory=False):
        raise OSError("A required privilege is not held by the client")

    def fake_run(cmd, **kw):
        calls.append(cmd)
        real_symlink(Path(cmd[-2]), Path(cmd[-1]), True)   # 替身：效果等同目录联接
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(codex, "WINDOWS", True)
    monkeypatch.setattr(Path, "symlink_to", deny)
    import subprocess
    monkeypatch.setattr(subprocess, "run", fake_run)
    codex.ensure_isolated_home(home, main)
    auth = home / "auth.json"
    assert not auth.is_symlink() and os.path.samefile(auth, main / "auth.json")   # 硬链接
    assert (main / "auth.json.lock").exists() and os.path.samefile(home / "auth.json.lock", main / "auth.json.lock")
    assert calls and calls[0][:4] == ["cmd", "/c", "mklink", "/J"] and (home / "skills" / "a.md").read_text() == "skill"
    with open(main / "auth.json", "r+") as f:   # 原地续期写入，两边看到的是同一份
        f.truncate(0); f.write('{"v": 2}')
    assert auth.read_text() == '{"v": 2}'
    # 主目录整个换了新文件（硬链接断了）：下次启动挪开旧的，重新连上
    (main / "auth.json").unlink(); (main / "auth.json").write_text('{"v": 3}')
    codex.ensure_isolated_home(home, main)
    assert auth.read_text() == '{"v": 3}' and (home / "auth.json.bak").read_text() == '{"v": 2}'
    codex.ensure_isolated_home(home, main)   # 再跑一次不改动
    assert len(calls) == 1
