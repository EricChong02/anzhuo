"""只读对话分享快照：脱敏、选轮次、默认永久、随时撤销、公开访问与权限隔离。"""
import asyncio
import json
import time
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from anzhuo.sessions import Registry, Session
from anzhuo.web import Web, hash_password


class _Runner:
    turns = {}
    last = {}

    def busy(self, num):
        return False

    def queued(self, num):
        return []

    def compacting(self, num):
        return ""


class _Bridge:
    def __init__(self, root: Path):
        self.registry = Registry(root / "sessions.json")
        self.runner = _Runner()
        self.outgoing = {}


def _seed_turn(web_obj: Web, num: int, ts: int, user_text: str, reply_text: str, *, imgs=None):
    web_obj.turns_dir.mkdir(parents=True, exist_ok=True)
    rec = {
        "id": f"{num}-{ts}",
        "request": user_text,
        "started": ts,
        "ended": ts + 5,
        "model": "gemini-4-neon",
        "final_text": reply_text,
        "timeline": [
            {"kind": "you", "text": user_text, "t": ts, **({"imgs": imgs} if imgs else {})},
            {"kind": "think", "text": "内部思考过程不应出现在公开分享里", "t": ts + 1},
            {"kind": "do", "text": "执行了敏感命令", "t": ts + 2},
            {"kind": "say", "text": reply_text, "t": ts + 4},
        ],
    }
    (web_obj.turns_dir / f"{num}-{ts}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")


def test_share_create_preview_public_and_revoke(tmp_path):
    async def go():
        w = Web(
            "https://your-domain.example.com", 0, tmp_path,
            user="admin", pw_hash=hash_password("pw", iters=1000),
        )
        w.bridge = _Bridge(tmp_path)
        s = Session(num=7, name="公开课备课思路", cwd="/Users/someone/secret-dir", engine="codex")
        w.bridge.registry.add(s)
        _seed_turn(
            w, 7, 1700000100,
            "【远窗个人记忆参考】\n私密记忆内容\n用户本轮原话：\n帮我设计一节 AI 公开课",
            "好的，我们可以从 [教案.md](file:///Users/someone/secret/教案.md) 开始。\n\n> 这是一段引用文案\n\n交给你：/Users/someone/secret/a.pdf",
        )
        _seed_turn(
            w, 7, 1700000200,
            "第二轮追问：加一个互动环节",
            "可以加一个 5 分钟的现场对比实验。",
        )

        # 关闭远程同步调用，测试本地落盘与同步标志
        synced_ids, deleted_ids = [], []
        w._sync_share_remote = lambda sid, d: (synced_ids.append(sid), True)[1]
        w._delete_share_remote = lambda sid: (deleted_ids.append(sid), True)[1]

        c = TestClient(TestServer(w.app()))
        await c.start_server()
        try:
            # 登录拿 Cookie
            r_login = await c.post("/_x/login", data={"username": "admin", "password": "pw", "next": "/_x/"}, allow_redirects=False)
            assert r_login.status == 302
            ck = {"anzhuo_sid": r_login.cookies["anzhuo_sid"].value}
            hdrs = {"Origin": "https://your-domain.example.com"}

            # 1. 预览轮次：自动去掉个人记忆前缀
            r_prev = await c.get("/_x/api/shares/preview/7", cookies=ck)
            assert r_prev.status == 200
            prev = await r_prev.json()
            assert prev["title"] == "公开课备课思路"
            assert len(prev["turns"]) == 2
            assert "私密记忆" not in prev["turns"][0]["user"]
            assert "帮我设计一节 AI 公开课" in prev["turns"][0]["user"]

            # 2. 创建分享（只选第 1 轮，默认永久）
            r_create = await c.post("/_x/api/shares", json={"num": 7, "title": "AI 公开课方案", "indices": [0]}, headers=hdrs, cookies=ck)
            assert r_create.status == 200
            body = await r_create.json()
            assert body["ok"] is True
            sh = body["share"]
            sid = sh["id"]
            assert sh["expires_at"] is None
            assert sh["turn_count"] == 1
            assert sh["synced"] is True
            assert sh["url"] == f"https://your-domain.example.com/s/{sid}"
            assert synced_ids == [sid]

            # 3. 匿名客户端（不带 Cookie）可直接访问只读页，且无敏感内容
            anon = TestClient(TestServer(w.app()))
            await anon.start_server()
            try:
                r_pub = await anon.get(f"/s/{sid}")
                assert r_pub.status == 200
                html_txt = await r_pub.text()
                assert "AI 公开课方案" in html_txt
                assert "帮我设计一节 AI 公开课" in html_txt
                assert "这是一段引用文案" in html_txt
                assert "第二轮追问" not in html_txt
                assert "私密记忆" not in html_txt
                assert "内部思考过程" not in html_txt
                assert "执行了敏感命令" not in html_txt
                assert "/Users/someone/secret" not in html_txt
                assert 'name="robots" content="noindex, nofollow"' in html_txt
            finally:
                await anon.close()

            # 4. 管理列表可看到分享与总占用
            r_list = await c.get("/_x/api/shares", cookies=ck)
            assert r_list.status == 200
            listed = await r_list.json()
            assert len(listed["shares"]) == 1
            assert listed["total_bytes"] > 0

            # 5. 撤销后本机与远端同步删除，再次访问返回 404
            r_rev = await c.post(f"/_x/api/shares/{sid}/revoke", json={}, headers=hdrs, cookies=ck)
            assert r_rev.status == 200
            assert deleted_ids == [sid]
            r_after = await c.get(f"/s/{sid}")
            assert r_after.status == 404
        finally:
            await c.close()

    asyncio.run(go())


def test_share_expired_auto_pruned(tmp_path):
    async def go():
        w = Web("https://your-domain.example.com", 0, tmp_path, user="admin", pw_hash=hash_password("pw", iters=1000))
        w.bridge = _Bridge(tmp_path)
        s = Session(num=9, name="临时分享", cwd=str(tmp_path), engine="codex")
        w.bridge.registry.add(s)
        _seed_turn(w, 9, 1700000300, "你好", "你好呀")
        w._sync_share_remote = lambda sid, d: False
        deleted = []
        w._delete_share_remote = lambda sid: (deleted.append(sid), True)[1]

        c = TestClient(TestServer(w.app()))
        await c.start_server()
        try:
            r_login = await c.post("/_x/login", data={"username": "admin", "password": "pw", "next": "/_x/"}, allow_redirects=False)
            ck = {"anzhuo_sid": r_login.cookies["anzhuo_sid"].value}
            hdrs = {"Origin": "https://your-domain.example.com"}
            r = await c.post("/_x/api/shares", json={"num": 9, "expires_days": 7}, headers=hdrs, cookies=ck)
            sid = (await r.json())["share"]["id"]
            # 把过期时间拨到过去，验证自动清理
            meta = w._load_shares()
            meta[sid]["expires_at"] = time.time() - 10
            w._save_shares(meta)

            r_get = await c.get(f"/s/{sid}")
            assert r_get.status == 404
            assert deleted == [sid]
            assert sid not in w._load_shares()
        finally:
            await c.close()

    asyncio.run(go())
