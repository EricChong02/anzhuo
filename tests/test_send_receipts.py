"""断网丢回执后，只查原发送编号；即使重试也不重复派活。"""
import asyncio
import json
import subprocess
import uuid
from pathlib import Path

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from anzhuo.web import Web, hash_password


def test_send_receipt_survives_disconnect_and_restart(tmp_path, monkeypatch):
    async def go():
        accounts = {name: {"role": role, "hash": hash_password("p", iters=1000)}
                    for name, role in [("u", "admin"), ("other", "user")]}
        w = Web("http://x.example", 0, tmp_path, accounts=accounts)
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def dispatch(request, data, files):
            calls.append((data["text"], files))
            entered.set()
            await release.wait()
            return web.json_response({"ok": True, "num": 23})

        monkeypatch.setattr(w, "_dispatch_send", dispatch)
        c = TestClient(TestServer(w.app()))
        other = TestClient(c.server)
        await c.start_server()
        await other.start_server()
        rid = str(uuid.uuid4())
        url = "/_x/api/send"
        status = url + "?receipt=" + rid
        body = {"request_id": rid, "text": "不应写进回执的原文"}
        def multipart():
            form = FormData()
            form.add_field("message", json.dumps(body))
            form.add_field("files", b"file", filename="a.txt")
            return form

        try:
            assert (await c.get(status)).status == 401
            await c.post("/_x/login", data={"username": "u", "password": "p"})
            await other.post("/_x/login", data={"username": "other", "password": "p"})
            assert await (await c.get(status)).json() == {"state": "missing"}
            # 模拟手机请求已到服务端，但响应尚未回来就断开。
            post = asyncio.create_task(c.post(url, data=multipart()))
            await asyncio.wait_for(entered.wait(), 2)
            post.cancel()
            try:
                await post
            except asyncio.CancelledError:
                pass
            assert await (await c.get(status)).json() == {"state": "processing"}
            assert await (await other.get(status)).json() == {"state": "missing"}
            repeated = asyncio.create_task(c.post(url, data=multipart()))
            release.set()
            assert await (await repeated).json() == {"ok": True, "num": 23}
            assert len(calls) == 1
            assert len(list((tmp_path / "inbox/web").glob("*"))) == 1
            expected = {"state": "done", "result": {"ok": True, "num": 23}}
            assert await (await c.get(status)).json() == expected
            assert await (await c.post(url, json=body)).json() == expected["result"]
            assert len(calls) == 1
            assert body["text"] not in (tmp_path / "web.json").read_text()
            # 回执落盘，服务更新后依然可查询，不会再派一次。
            restarted = Web("http://x.example", 0, tmp_path, accounts=accounts)
            assert restarted.store["send_receipts"]["u"][rid]["result"] == expected["result"]
            assert not restarted._send_tasks
        finally:
            release.set()
            await other.close()
            await c.close()

    asyncio.run(go())


def test_composer_recovers_accepted_message_without_reposting():
    import anzhuo

    source = (Path(anzhuo.__file__).parent / "static/app/composer.js").read_text()
    source = source[:source.index("const WHERE_ICON")]
    program = """
const assert = require('node:assert/strict');
const crypto = require('node:crypto').webcrypto;
const noop = () => {};
const elem = (init = []) => {
  const cls = new Set(init);
  return {value:'', isConnected:true, style:{}, hidden:false,
    classList:{contains:k=>cls.has(k),add:k=>cls.add(k),remove:k=>cls.delete(k),toggle:(k,v)=>v===undefined?(cls.has(k)?(cls.delete(k),false):(cls.add(k),true)):(v?cls.add(k):cls.delete(k),!!v)},
    querySelectorAll:()=>[], closest:()=>elem(), setAttribute:noop, focus:noop};
};
const els = Object.fromEntries(['ta','send','thumbs','warn','app','file','phoneList','phoneKeyboard'].map(k=>['#'+k,elem(k==='app'?['in']:[])]));
const $ = k => els[k], ICON={up:'↑'}, localStorage={getItem:()=>null,setItem:noop};
const document={hidden:false,addEventListener:noop,querySelector:()=>null,documentElement:elem()};
const addEventListener=noop, setInterval=noop, requestAnimationFrame=noop;
const coarsePhone=()=>true, pending={}, lastYou={}, loadThread=noop, loadSessions=async()=>{}, toast=noop;
let sel=null, lastKey='', opened=[], posts=[], receipt={state:'missing'}, disconnect=true, sendReceiptsSupported=true;
const openSession=n=>opened.push(n);
const api=async path=>{assert.equal(path,'send?receipt='+posts[0].request_id);return receipt;};
const sendApi=async body=>{posts.push(body);if(disconnect)throw Error('offline');return {ok:true,num:7};};
""" + source + """
(async()=>{
  wireComposer((text,attachments)=>({text,folder:'scratch',...attachments}),null,noop);
  const draft=composerDraft('new');
  draft.text='消息';draft.images=['image'];
  await els['#send'].onclick();
  assert.equal(posts.length,1);
  assert.match(draft.error,/尚未查到/);
  // 服务端已经成功，新网络查到回执，自动清稿、进新对话，不需要第二次 POST。
  receipt={state:'done',result:{ok:true,num:17}};
  await draft.attempt.check();
  assert.equal(posts.length,1);
  assert.deepEqual(opened,[17]);
  assert.equal(draft.text,'');assert.deepEqual(draft.images,[]);assert.equal(draft.error,'');
  // 真正没收到时，手动重试始终复用原发送编号。
  wireComposer((text,attachments)=>({text,folder:'scratch',...attachments}),null,noop);
  receipt={state:'missing'};posts=[];const again=composerDraft('new');again.text='第二条';
  await els['#send'].onclick();
  disconnect=false;await els['#send'].onclick();
  assert.equal(posts.length,2);assert.equal(posts[0].request_id,posts[1].request_id);
  assert.deepEqual(opened,[17,7]);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-e", program], check=True, capture_output=True, text=True)


def test_real_send_dispatch_uses_receipt_for_new_and_existing_conversations(tmp_path):
    from types import SimpleNamespace as NS
    from anzhuo.sessions import Session

    async def go():
        calls = []
        session = Session(num=8, name="已有", cwd=str(tmp_path), engine="codex")
        async def new_session(folders, text, inc, **kwargs):
            calls.append(("new", text))
            inc.opened_num = 9
        async def message(cmd, inc, routed=False):
            calls.append((cmd.num, cmd.text))

        w = Web("http://x.example", 0, tmp_path, user="u", pw_hash=hash_password("p", iters=1000))
        w.bridge = NS(cfg=NS(folders={}), registry=NS(get=lambda n: session if n == 8 else None),
                      user_id="me", runner=NS(turns={}), record=lambda *args, **kwargs: None,
                      new_session=new_session, message=message)
        c = TestClient(TestServer(w.app()))
        await c.start_server()
        try:
            await c.post("/_x/login", data={"username":"u", "password":"p"})
            for payload, expected in [
                ({"text":"新建", "folder":"scratch"}, {"ok":True, "num":9}),
                ({"text":"继续", "num":8}, {"ok":True, "injected":False}),
            ]:
                rid = str(uuid.uuid4())
                body = {**payload, "request_id": rid}
                for _ in range(2):
                    assert await (await c.post("/_x/api/send", json=body)).json() == expected
                assert await (await c.get("/_x/api/send?receipt=" + rid)).json() == {"state":"done", "result":expected}
            assert calls == [("new", "新建"), (8, "继续")]
        finally:
            await c.close()

    asyncio.run(go())
