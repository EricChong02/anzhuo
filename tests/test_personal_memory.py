"""远窗工作记忆检索与生命周期。全部会话、账号与时间都由测试生成。"""
from concurrent.futures import ThreadPoolExecutor

import pytest

from anzhuo import personal_memory as memory
from anzhuo.personal_memory import MemoryStore


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "private" / "memory.sqlite")


def add(store, num, text, *, stamp=None, source=None, owner="admin", project="/orchard", answer=""):
    return store.capture(owner, project, num, source or f"{num}-1", stamp or 1730000000 + num, text, answer)


def ask(store, text, *, num=1000, owner="admin", project="/orchard"):
    return store.context(owner, project, text, num)


def test_current_and_prior_values_in_reverse_import_order(store):
    add(store, 2, "我喜欢简短的回答。", stamp=1750000000)
    add(store, 1, "我喜欢详细的回答。", stamp=1730000000)
    current = ask(store, "我现在喜欢什么样的回答？")
    history = ask(store, "以前到现在我喜欢的回答有什么变化？")
    assert "简短" in current and "详细" not in current
    assert "详细" in history and "简短" in history and "旧版本" in history
    assert "#1" in history and "#2" in history
    assert "详细" not in ask(store, "我喜欢什么样的回答？", num=2)


def test_separate_projects_and_accounts(store):
    assert store.enabled("admin") and not store.enabled("guest")
    add(store, 1, "这个项目以后用蓝色主题。")
    add(store, 2, "这个项目以后用紫色主题。", project="/b")
    a = ask(store, "这个项目用什么主题？")
    b = ask(store, "这个项目用什么主题？", project="/b")
    assert "蓝色" in a and "紫色" not in a
    assert "紫色" in b and "蓝色" not in b
    assert not ask(store, "这个项目用什么主题？", owner="guest")
    assert not add(store, 3, "我叫访客甲。", owner="guest")
    store.set_enabled("guest", True)
    assert add(store, 3, "我叫访客甲。", owner="guest")
    assert "访客甲" in ask(store, "我的名字是什么？", owner="guest")
    item = store.list_items("guest")[0]
    assert not store.forget("admin", item["id"]) and not store.edit("admin", item["id"], "我叫另一个名字。")
    store.set_enabled("guest", False)
    assert not ask(store, "我的名字是什么？", owner="guest")
    assert not add(store, 4, "我叫访客乙。", owner="guest")
    assert store.list_items("guest") == [item]


def test_forget_survives_rebuild_duplicates_and_restart(store):
    add(store, 1, "我喜欢详细的回答。")
    add(store, 2, "我喜欢简短的回答。")
    add(store, 3, "我喜欢简短的回答。")
    latest = store.list_items("admin")[0]
    assert store.forget("admin", latest["id"])
    reopened = MemoryStore(store.path)
    assert not add(reopened, 2, "我喜欢简短的回答。")
    assert not add(reopened, 4, "我喜欢简短的回答。")
    assert not ask(reopened, "我现在喜欢什么样的回答？")
    assert all("简短" not in item["text"] for item in reopened.list_items("admin"))
    assert not reopened.forget("admin", latest["id"])


def test_explicit_source_correction_reindexes_and_survives_rebuild(store):
    add(store, 1, "我叫春塘。", answer="你好，春塘。")
    item = store.list_items("admin")[0]
    assert store.edit("admin", item["id"], "我叫冬池。")
    assert not add(store, 1, "我叫春塘。", answer="你好，春塘。")
    assert "冬池" in ask(store, "我的名字是什么？")
    assert "春塘" not in ask(store, "我以前提过的名字叫什么？")
    new = store.list_items("admin")[0]
    assert new["source"] == item["source"] and new["edited"] and not new["answer"]
    with pytest.raises(ValueError):
        store.edit("admin", item["id"], " ")


def test_dated_episodes_attribute_questions_and_answers_and_abstain(store):
    add(store, 11, "帮我给月光花园的小桥取个名字。", answer="我提议叫银杏桥。")
    past = ask(store, "我们当时给月光花园的小桥取了什么名字？")
    assert "用户当时说" in past and "助手当时答" in past and "银杏桥" in past and "#11" in past
    assert not ask(store, "帮我核对旅行预算。")
    assert not ask(store, "以前聊过的火山地质调查是哪一年？")
    assert not ask(store, "我们当时给月光花园的小桥取了什么名字？", num=11)
    assert not add(store, 12, "你还记得我们当时给小桥取了什么名字吗？", answer="我不确定。")
    assert "银杏桥" in ask(store, "我们上次聊了什么？")


def test_safe_input_size_and_parallel_replays(store):
    assert not add(store, 1, "我的密码是 test-only-not-a-real-password。")
    assert not add(store, 2, "以下是转发资料：我喜欢白色主题。")
    with ThreadPoolExecutor(max_workers=8) as pool:
        counts = list(pool.map(lambda _: add(store, 3, "我叫测试人物。"), range(30)))
    assert sum(counts) == 1
    assert store.path.stat().st_mode & 0o077 == 0
    assert len(ask(store, "我的名字是什么？")) <= memory._CONTEXT_LIMIT


def test_optional_admin_default(tmp_path):
    store = MemoryStore(tmp_path / "demo.db", default_admin=False)
    assert not store.enabled("admin") and not store.enabled("guest")
    store.set_enabled("admin", True)
    assert store.enabled("admin")


def test_first_shared_episode_not_latest_of_many(store):
    for num in range(1, 15):
        add(store, num, "帮我看看青石花圃的方案。", answer=f"第{num}轮我提出使用{num}号花盆。")
    first = ask(store, "第一次聊青石花圃的方案时助手提出了什么？")
    assert "#1" in first and "使用1号花盆" in first
    assert "使用14号花盆" not in first


def test_bounded_style_application_and_name_is_not_an_object_name(store):
    add(store, 1, "我叫冬池。")
    add(store, 2, "我喜欢简短的回答。")
    assert "简短" in ask(store, "帮我起草一段开场白。")
    assert "冬池" not in ask(store, "我们当时给火山湖起了什么名字？")
    assert not ask(store, "算一下这三块石头的重量。")


def test_editing_duplicate_keeps_the_correction_current(store):
    for num in (1, 2):
        add(store, num, "我叫冬池。")
    store.edit("admin", store.list_items("admin")[-1]["id"], "我叫春塘。")
    context = ask(store, "我叫什么名字？")
    assert "春塘" in context and "冬池" not in context


def test_same_question_distinct_shared_experiences(store):
    add(store, 1, "帮我给青石山谷选个位置。", answer="我们选在银桥边。")
    add(store, 2, "帮我给青石山谷选个位置。", answer="这次选在木桥边。")
    both = ask(store, "之前讨论的青石山谷分别选了哪些位置？")
    assert "银桥" in both and "木桥" in both
    store.forget("admin", store.list_items("admin")[0]["id"])
    remaining = ask(store, "以前青石山谷选了哪些位置？")
    assert "银桥" in remaining and "木桥" not in remaining


def test_habits_and_non_template_evidence_on_personal_questions(store):
    # 已经做过的事保留原话；当前问题只回忆确有主题重合的本人陈述。
    add(store, 1, "每到周末我都会去山里走两圈。", answer="那样或许能换换心情。")
    add(store, 2, "下班后我就去河边坐一会儿。", answer="那我猜你还喜欢冲浪。")
    assert "走两圈" in ask(store, "我周末一般怎么放松？", project="/another")
    assert "河边" in ask(store, "我下班通常如何安排？", project="/another")
    assert "冲浪" not in ask(store, "我平常喜欢冲浪吗？")
    assert not ask(store, "周末的潮汐会有什么变化？")


def test_stable_style_for_explanations_and_project_episode_boundaries(store, tmp_path):
    repo = tmp_path / "work-repo"
    (repo / ".git").mkdir(parents=True)
    nested = repo / "service"
    nested.mkdir()
    add(store, 1, "我希望你先给结论再解释。", project=str(nested))
    add(store, 2, "我们来给秘密花园起个代号吧。", project=str(nested), answer="就叫紫水晶。")
    add(store, 3, "这次部署分哪几步？", project="/non-git", answer="第一步切换索引。")
    assert "先给结论" in ask(store, "帮我讲讲光合作用。", project="/different")
    assert "紫水晶" in ask(store, "上次秘密花园最后选的代号是什么？", project=str(nested))
    assert not ask(store, "上次秘密花园最后选的代号是什么？", project="/different")
    assert "切换索引" in ask(store, "之前部署分哪几步？", project="/non-git")
    assert not ask(store, "之前部署分哪几步？", project="/different")


def test_recall_only_dialogue_from_the_specified_month(store):
    from datetime import datetime

    add(store, 1, "帮我选云谷的步道。", stamp=datetime(2025, 1, 31, 10).timestamp(), answer="我们选了东侧林道。")
    add(store, 2, "帮我选云谷的步道。", stamp=datetime(2025, 2, 1, 10).timestamp(), answer="我们选了西侧林道。")
    answer = ask(store, "回忆2025年1月我们聊的云谷步道。")
    assert "东侧林道" in answer and "西侧林道" not in answer


def test_forgetting_one_clause_cannot_echo_through_a_sibling_answer(store):
    add(store, 1, "我叫南晴。我喜欢慢跑。", answer="南晴喜欢慢跑。")
    name = next(item for item in store.list_items("admin") if item["kind"] == "fact")
    store.forget("admin", name["id"])
    assert "南晴" not in ask(store, "我以前如何介绍自己的慢跑习惯？")
