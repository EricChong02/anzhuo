import asyncio
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from anzhuo.sessions import Session
from anzhuo.web import Web, hash_password


class SampleMemory:
    def __init__(self):
        self.switches = {}
        self.items = {
            "admin": [{"id": 1, "num": 7, "text": "喜欢靛蓝", "kind": "preference", "stamp": 123}],
            "guest": [{"id": 2, "num": 8, "text": "我习惯带伞", "kind": "fact", "stamp": 234}],
        }

    def enabled(self, owner):
        return self.switches.get(owner, owner == "admin")

    def set_enabled(self, owner, enabled):
        self.switches[owner] = enabled

    def list_items(self, owner):
        return self.items.get(owner, [])

    def edit(self, owner, item_id, text):
        for item in self.list_items(owner):
            if item["id"] == item_id:
                item["text"] = text
                return True
        return False

    def forget(self, owner, item_id):
        for item in self.list_items(owner):
            if item["id"] == item_id:
                self.items[owner].remove(item)
                return True
        return False


def test_memory_self_service(tmp_path):
    async def run():
        password = hash_password("demo", iters=1000)
        site = Web("http://example.test", 0, tmp_path, accounts={
            "host": {"role": "admin", "hash": password}, "guest": {"role": "user", "hash": password}
        }, web_prefix="/demo")
        store = SampleMemory()
        sessions = {7: Session(7, "海边采风", str(tmp_path)), 8: Session(8, "画册", str(tmp_path), owner="guest")}
        registry = SimpleNamespace(sessions=sessions, mine=lambda num, owner: sessions[num] if num in sessions and sessions[num].owner == owner else None)
        imported = []

        async def backfill(owner, num):
            imported.append((owner, num))
            return 3
        site.bridge = SimpleNamespace(memory=store, registry=registry, import_memories=backfill)
        path = "/demo/_x/api/memory"
        async with TestClient(TestServer(site.app())) as client:
            assert (await client.get(path)).status == 401
            login = await client.post("/demo/_x/login", data={"username": "guest", "password": "demo"}, allow_redirects=False)
            assert login.status == 302
            reply = await client.get(path)
            assert "no-store" in reply.headers["Cache-Control"]
            listing = await reply.json()
            assert listing["enabled"] is False and [x["num"] for x in listing["sessions"]] == [8]
            assert [x["id"] for x in listing["items"]] == [2]
            assert (await client.post(path, json={"action": "toggle", "enabled": True, "owner": "admin"})).status == 400
            assert (await client.post(path, json={"action": "toggle", "enabled": True}, headers={"Origin": "https://other.test"})).status == 403
            assert (await client.post(path, data='{"action":"toggle","enabled":true}')).status == 415
            assert (await client.post(path, json={"action": "import", "num": 8})).status == 409
            assert (await client.post(path, json={"action": "toggle", "enabled": True})).status == 200
            assert store.enabled("guest")
            assert (await client.post(path, json={"action": "import", "num": 7})).status == 404
            assert (await client.post(path, json={"action": "import", "num": True})).status == 400
            assert (await (await client.post(path, json={"action": "import", "num": 8})).json())["count"] == 3
            assert imported == [("guest", 8)]
            assert (await client.post(path, json={"action": "forget", "id": 1})).status == 404
            assert (await client.post(path, json={"action": "edit", "id": 1, "text": "篡改"})).status == 404
            assert (await client.post(path, json={"action": "edit", "id": 2, "text": "a" * 601})).status == 400
            assert (await client.post(path, json={"action": "edit", "id": 2, "text": "a" * 10000})).status == 413
            assert (await client.post(path, json={"action": "edit", "id": 2, "text": "周末画水彩"})).status == 200
            assert (await (await client.get(path)).json())["items"][0]["text"] == "周末画水彩"
            assert (await client.post(path, json={"action": "forget", "id": 2})).status == 200
            assert not (await (await client.get(path)).json())["items"]
            assert store.items["admin"][0]["text"] == "喜欢靛蓝"
    asyncio.run(run())
