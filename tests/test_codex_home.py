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
