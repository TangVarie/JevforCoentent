# -*- coding: utf-8 -*-
"""Card N 单元测试：短时进程内同权限单条评论成功原答复用（整组配比/槽位/修改单每轮重算，全合成样本，零联网）。"""
from __future__ import annotations

from dataclasses import replace
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from judge import api as A
from judge import comment_api as CA
from judge.jev_client import JevClient, JevError, mock_response

ADMIN_KEY = "synth-admin-key-n01"
WRITER_A = "synth-writer-key-n02"
WRITER_B = "synth-writer-key-n03"

SYNTH_POST = {
    "project": "SYNTH_A",
    "post_title": "合成示例标题：三周准备记录",
    "post_body": "合成示例正文：只用于离线测试程序路径，完全虚构。" * 12,
    "kind": "agency",
}
SYNTH_SLOT = {
    "id": "q1",
    "speech_act": ["提问"],
    "must_echo": False,
    "value_ok": ["可行动信息", "判断依据", "无"],
    "min_detail": "无",
}


class SpyMockClient(JevClient):
    """基于确定性 mock_response 的调用计数客户端，可按钩子注入故障或残缺响应。"""

    def __init__(self, counter: list[dict], hook=None):
        super().__init__(mock=True)
        self._counter = counter
        self._hook = hook

    def call(self, body: dict) -> dict:
        self._counter.append(body)
        if self._hook is not None:
            override = self._hook(body)
            if override is not None:
                return override
        return mock_response(body)


@pytest.fixture(autouse=True)
def _clean_comment_cache():
    CA.clear_comment_reply_cache()
    yield
    CA.clear_comment_reply_cache()


@pytest.fixture
def synth_policy(tmp_path, monkeypatch):
    from judge import policy as P

    p = tmp_path / "data_policy.yaml"
    p.write_text(
        "rx_categories: [合成受限品类]\nrx_projects: [SYNTH_RX]\nrx_cleared: []\nproject_layer_cleared: [SYNTH_A]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(P, "CONFIG", p)
    return p


@pytest.fixture
def keyed_env(monkeypatch, synth_policy):
    monkeypatch.setenv("JUDGE_MOCK", "1")
    monkeypatch.setenv("JUDGE_API_KEY", ADMIN_KEY)
    monkeypatch.setenv("JUDGE_WRITER_API_KEYS", f"{WRITER_A}, {WRITER_B}")
    monkeypatch.setenv("JUDGE_COMMENT_TOOLS_ENABLED", "1")
    monkeypatch.delenv("JUDGE_ALLOW_ANONYMOUS", raising=False)
    calls: list[dict] = []
    monkeypatch.setattr(A, "JevClient", lambda **kw: SpyMockClient(calls))
    return TestClient(A.app), calls


def _comments_20(edited_k: int = 0) -> list[dict]:
    return [
        {"text": f"第{i}条合成候选评论文字。" + ("二次修订补充。" if i < edited_k else "")}
        for i in range(20)
    ]


@pytest.mark.parametrize("edited_k,expected_r2_calls", [(0, 1), (1, 3), (4, 9), (5, 11), (10, 21), (20, 41)])
def test_two_round_thread_edit_counts_and_exact_output_parity(keyed_env, edited_k, expected_r2_calls):
    """20 条评论改 0/1/4/5/10/20 条：改 4 条时两轮调用 41 + 9 = 50（基线 82 -> 50），且响应与无缓存冷跑逐字一致。"""
    client, calls = keyed_env
    headers = {"X-Judge-Key": WRITER_A}

    # 先算一份彻底清空缓存后的目标轮无缓存基准输出
    CA.clear_comment_reply_cache()
    ref_res = client.post(
        "/judge_thread",
        headers=headers,
        json={**SYNTH_POST, "comments": _comments_20(edited_k)},
    )
    assert ref_res.status_code == 200, ref_res.text
    uncached_reference = ref_res.json()
    assert len(calls) == 41

    # 正式两轮配对：第 1 轮冷启动 20 条（41 次调用），第 2 轮改 edited_k 条
    CA.clear_comment_reply_cache()
    calls.clear()
    r1 = client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": _comments_20(0)})
    assert r1.status_code == 200, r1.text
    r1_calls = len(calls)
    assert r1_calls == 41

    calls.clear()
    r2 = client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": _comments_20(edited_k)})
    assert r2.status_code == 200, r2.text
    r2_calls = len(calls)
    assert r2_calls == expected_r2_calls
    if edited_k == 4:
        assert r1_calls + r2_calls == 50
    assert r2.json() == uncached_reference


@pytest.mark.parametrize(
    "mutation",
    [
        {"post_title": "合成示例标题：已改标题"},
        {"post_body": "前段正文已改动。" + SYNTH_POST["post_body"]},
        {"post_body": ("固定前缀合成句子。" * 80) + "尾部第720字外新增改动。"},
        {"kind": "product"},
        {"points": ["合成要点甲", "合成要点乙"]},
        {"project": "SYNTH_A", "category": "合成品类"},
        {"project": "SYNTH_B"},
    ],
)
def test_post_context_change_invalidates_all_single_comment_entries(keyed_env, mutation):
    """帖子标题、正文（含 600 字截断边界之外的尾部修改）、主体类型、要点、项目或品类变化时必须全量重判（41 + 41 = 82）。"""
    client, calls = keyed_env
    headers = {"X-Judge-Key": WRITER_A}
    base_post = {**SYNTH_POST, "post_body": ("固定前缀合成句子。" * 80) + "原始尾部文字。"}

    calls.clear()
    r1 = client.post("/judge_thread", headers=headers, json={**base_post, "comments": _comments_20(0)})
    assert r1.status_code == 200
    assert len(calls) == 41

    calls.clear()
    r2 = client.post("/judge_thread", headers=headers, json={**base_post, **mutation, "comments": _comments_20(0)})
    assert r2.status_code == 200
    assert len(calls) == 41


def test_comment_order_role_account_and_reply_target_invalidation(keyed_env):
    """顺序对调、角色变化、账号变化或回复对象文字变化均不复用旧位置原答。"""
    client, calls = keyed_env
    headers = {"X-Judge-Key": WRITER_A}
    c0 = {"text": "第一条合成提问：怎么安排练习节奏？", "role": "读者位", "account": "u1"}
    c1 = {"text": "第二条合成回复：每周两次模拟即可。", "role": "贴主", "account": "u2", "reply_to_text": c0["text"]}

    calls.clear()
    assert client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": [c0, c1]}).status_code == 200
    assert len(calls) == 5

    # 顺序互换（order 0<->1 均变化）-> 单条 4 次 + 整组 1 次 = 5 次全重判
    calls.clear()
    assert client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": [c1, c0]}).status_code == 200
    assert len(calls) == 5

    # 第 0 条不动、第 1 条改回复对象（换回复对象场景）-> 第 0 条命中省 2 次，第 1 条重判 2 次 + 整组 1 次 = 3 次
    CA.clear_comment_reply_cache()
    calls.clear()
    assert client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": [c0, c1]}).status_code == 200
    assert len(calls) == 5
    calls.clear()
    c1_new_target = {**c1, "reply_to_text": "另一条完全不同的提问原文？"}
    assert client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": [c0, c1_new_target]}).status_code == 200
    assert len(calls) == 3

    # 仅改账号或角色 -> 该条必须重判
    calls.clear()
    c0_new_role = {**c0, "role": "运营"}
    assert client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": [c0_new_role, c1_new_target]}).status_code == 200
    assert len(calls) == 3


@pytest.mark.parametrize(
    "bank_change",
    [
        {"sha256": "f" * 64},
        {"version": "cb-v0.6-candidate4-next"},
        {"model": "jev-1.15.0-synth"},
        {"ambiguity": {"choice_top_min": 0.75, "choice_margin_min": 0.25, "noul_band": [0.30, 0.70]}},
    ],
)
def test_bank_digest_version_model_and_ambiguity_change_invalidates_cache(keyed_env, monkeypatch, bank_change):
    """题库摘要、题库版本、模型版本或歧义阈值任一变化时，单条原答缓存立即失效（82 -> 82）。"""
    client, calls = keyed_env
    headers = {"X-Judge-Key": WRITER_A}

    calls.clear()
    assert client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": _comments_20(0)}).status_code == 200
    assert len(calls) == 41

    for bname in (CA.READER_BANK, "comment_ops_v0.2"):
        orig_bank = A.get_bank(bname)
        monkeypatch.setitem(A._BANK_CACHE, bname, replace(orig_bank, **bank_change))
    calls.clear()
    assert client.post("/judge_thread", headers=headers, json={**SYNTH_POST, "comments": _comments_20(0)}).status_code == 200
    assert len(calls) == 41


def test_cross_auth_and_anonymous_callers_never_share_cached_replies(keyed_env, monkeypatch):
    """不同写手 key、写手与管理 key、匿名模式（含伪造未校验头）与直接函数调用均严格隔离（0 次跨主体命中）。"""
    client, calls = keyed_env
    payload = {**SYNTH_POST, "comments": _comments_20(0)}

    # WRITER_A 预热
    calls.clear()
    assert client.post("/judge_thread", headers={"X-Judge-Key": WRITER_A}, json=payload).status_code == 200
    assert len(calls) == 41

    # 同一角色但不同凭据 WRITER_B：0 次跨权限命中（仍发 41 次）
    calls.clear()
    assert client.post("/judge_thread", headers={"X-Judge-Key": WRITER_B}, json=payload).status_code == 200
    assert len(calls) == 41

    # 管理凭据 ADMIN_KEY：0 次跨角色命中（仍发 41 次）
    calls.clear()
    assert client.post("/judge_thread", headers={"X-Judge-Key": ADMIN_KEY}, json=payload).status_code == 200
    assert len(calls) == 41

    # 匿名开发模式（未配 JUDGE_API_KEY，显式 JUDGE_ALLOW_ANONYMOUS=1）：无可靠权限边界，即便附带伪造 X-Judge-Key 也不读写缓存
    CA.clear_comment_reply_cache()
    monkeypatch.delenv("JUDGE_API_KEY", raising=False)
    monkeypatch.setenv("JUDGE_ALLOW_ANONYMOUS", "1")
    for hdrs in ({}, {"X-Judge-Key": WRITER_A}):
        calls.clear()
        assert client.post("/judge_thread", headers=hdrs, json=payload).status_code == 200
        assert len(calls) == 41
        calls.clear()
        assert client.post("/judge_thread", headers=hdrs, json=payload).status_code == 200
        assert len(calls) == 41
    stats = CA.comment_reply_cache_stats()
    assert stats["stores"] == 0 and stats["hits"] == 0 and stats["skipped_unauthenticated"] > 0


def test_ttl_expiry_bounded_lru_eviction_and_30_day_cache_rejection(synth_policy, monkeypatch):
    """严格短时 TTL 过期、有界 LRU 淘汰，且结构性拒绝 30 天长缓存配置。"""
    with pytest.raises(ValueError):
        CA.CommentReplyCache(ttl_sec=86400 * 30)

    now = [1000.0]
    cache = CA.CommentReplyCache(ttl_sec=120.0, max_entries=4, clock=lambda: now[0])
    app = FastAPI()
    calls: list[dict] = []
    monkeypatch.setenv("JUDGE_API_KEY", ADMIN_KEY)
    monkeypatch.setenv("JUDGE_COMMENT_TOOLS_ENABLED", "1")

    CA.attach(
        app,
        get_bank=A.get_bank,
        get_client=lambda: SpyMockClient(calls),
        policy=A._policy,
        auth=lambda x_judge_key=ADMIN_KEY: "admin",
        parallel=A._parallel,
        reply_cache=cache,
    )
    tc = TestClient(app)
    hdrs = {"X-Judge-Key": ADMIN_KEY}

    # 单条端点每次写 reader + ops 共 2 条缓存记录；max_entries=4 恰好容纳两条不同评论（cA, cB）
    r_a1 = tc.post("/comment_repair_plan_for", headers=hdrs, json={**SYNTH_POST, "text": "合成评论甲：怎么预约？", "slot": SYNTH_SLOT})
    assert r_a1.status_code == 200 and len(calls) == 2
    calls.clear()
    r_b1 = tc.post("/comment_repair_plan_for", headers=hdrs, json={**SYNTH_POST, "text": "合成评论乙：周末能约吗？", "slot": SYNTH_SLOT})
    assert r_b1.status_code == 200 and len(calls) == 2
    assert cache.stats()["size"] == 4

    # 访问评论甲刷新其 LRU 顺序，再插入评论丙（2 条）-> 应淘汰最久未用的评论乙，保留评论甲
    now[0] += 10.0
    calls.clear()
    assert tc.post("/comment_repair_plan_for", headers=hdrs, json={**SYNTH_POST, "text": "合成评论甲：怎么预约？", "slot": SYNTH_SLOT}).status_code == 200
    assert len(calls) == 0

    calls.clear()
    assert tc.post("/comment_repair_plan_for", headers=hdrs, json={**SYNTH_POST, "text": "合成评论丙：需要准备什么？", "slot": SYNTH_SLOT}).status_code == 200
    assert len(calls) == 2
    assert cache.stats()["evictions"] == 2 and cache.stats()["size"] == 4

    # 评论甲仍在缓存中（0 次调用），评论乙已被 LRU 淘汰（重调 2 次）
    calls.clear()
    assert tc.post("/comment_repair_plan_for", headers=hdrs, json={**SYNTH_POST, "text": "合成评论甲：怎么预约？", "slot": SYNTH_SLOT}).status_code == 200
    assert len(calls) == 0
    calls.clear()
    assert tc.post("/comment_repair_plan_for", headers=hdrs, json={**SYNTH_POST, "text": "合成评论乙：周末能约吗？", "slot": SYNTH_SLOT}).status_code == 200
    assert len(calls) == 2

    # 推进时钟跨过 TTL（+121s）-> 全部过期重判
    now[0] += 121.0
    calls.clear()
    assert tc.post("/comment_repair_plan_for", headers=hdrs, json={**SYNTH_POST, "text": "合成评论乙：周末能约吗？", "slot": SYNTH_SLOT}).status_code == 200
    assert len(calls) == 2 and cache.stats()["expired"] >= 2


def test_thread_ratios_named_quota_and_slot_rules_recompute_every_round(monkeypatch, synth_policy):
    """即使 3/4 评论命中单条原答缓存，整组点名配额、背书计数、槽位禁名规则与修改单仍每轮全量重算。"""
    monkeypatch.setenv("JUDGE_API_KEY", ADMIN_KEY)
    monkeypatch.setenv("JUDGE_WRITER_API_KEYS", WRITER_A)
    monkeypatch.setenv("JUDGE_COMMENT_TOOLS_ENABLED", "1")
    calls: list[dict] = []

    def rule_hook(body: dict) -> dict:
        text = body["state"].get("评论原文", "")
        named = "样例品牌" in text
        out = {}
        for qid, q in body["questions"].items():
            if q["type"] == "noul":
                val = True if (qid == "names_brand" and named) or qid in ("echoes_post", "has_friction") else False
                out[qid] = {"type": "noul", "noul": 0.94 if val else 0.06}
            else:
                labels = list(q["criteria"])
                pick = {"speech_act": "提问", "register": "随手口语", "reader_value": "判断依据",
                        "detail_level": "具体", "comment_intent": "补充信息", "praise_share": "少数"}.get(qid, labels[0])
                out[qid] = {"type": "choice", "choice": pick, "probabilities": {k: 0.94 if k == pick else 0.01 for k in labels}}
        return {"model": "mock", "answers": out, "usage": {"input_tokens": 2}}

    monkeypatch.setattr(A, "JevClient", lambda **kw: SpyMockClient(calls, hook=rule_hook))
    tc = TestClient(A.app)
    hdrs = {"X-Judge-Key": WRITER_A}
    slots = [{**SYNTH_SLOT, "id": f"s{i}"} for i in range(4)]

    # 第 1 轮：仅 s1 点名，max_named=1 -> 整组通过（4*2 + 1 = 9 次调用）
    r1_comments = [
        {"text": "请问准备周期多久？", "slot": slots[0]},
        {"text": "样例品牌周末能预约吗？", "slot": slots[1]},
        {"text": "平时下班后练习来得及吗？", "slot": slots[2]},
        {"text": "需要提前准备简历初稿吗？", "slot": slots[3]},
    ]
    r1 = tc.post("/judge_thread", headers=hdrs, json={**SYNTH_POST, "comments": r1_comments, "max_named": 1})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["passed"] is True and d1["code"]["named"] == 1 and d1["hard_fails"] == []
    assert len(calls) == 9

    # 第 2 轮：只把 s2 改成也带品牌（3 条未改命中省 6 次，仅发 2 + 1 = 3 次），但整组 named_count 升至 2 > 1 -> 必须翻转为不通过！
    calls.clear()
    r2_comments = list(r1_comments)
    r2_comments[2] = {"text": "样例品牌平时下班后练习来得及吗？", "slot": slots[2]}
    r2 = tc.post("/judge_thread", headers=hdrs, json={**SYNTH_POST, "comments": r2_comments, "max_named": 1})
    assert r2.status_code == 200
    d2 = r2.json()
    assert len(calls) == 3
    assert d2["passed"] is False and d2["code"]["named"] == 2
    assert [f[0] for f in d2["hard_fails"]] == ["named_count"]
    assert len(d2["plan"]) == 1 and d2["plan"][0]["slot"] in {"s1", "s2"}

    # 对照无缓存重算结果逐字一致
    CA.clear_comment_reply_cache()
    d2_uncached = tc.post("/judge_thread", headers=hdrs, json={**SYNTH_POST, "comments": r2_comments, "max_named": 1}).json()
    assert d2 == d2_uncached

    # 第 3 轮：4 条文字全不改（0 次单条调用，仅 1 次整组调用），但把 s1 的 slot.may_name_brand 改为 False -> 单条硬伤翻转整组结论
    calls.clear()
    r3_comments = list(r2_comments)
    r3_comments[1] = {"text": r2_comments[1]["text"], "slot": {**slots[1], "may_name_brand": False}}
    r3 = tc.post("/judge_thread", headers=hdrs, json={**SYNTH_POST, "comments": r3_comments})
    assert r3.status_code == 200
    d3 = r3.json()
    assert len(calls) == 1
    assert d3["passed"] is False and d3["comments"][1]["passed"] is False
    assert [f[0] for f in d3["comments"][1]["hard_fails"]] == ["names_brand"]


def test_failures_unjudged_and_echoed_sensitive_text_never_enter_cache(monkeypatch, synth_policy):
    """异常失败、缺题未判/越界概率响应绝不入缓存；即便上游回显敏感原文也先剥离干净。"""
    monkeypatch.setenv("JUDGE_API_KEY", ADMIN_KEY)
    monkeypatch.setenv("JUDGE_WRITER_API_KEYS", WRITER_A)
    monkeypatch.setenv("JUDGE_COMMENT_TOOLS_ENABLED", "1")
    calls: list[dict] = []
    mode = ["fail"]

    def fault_hook(body: dict) -> dict | None:
        if mode[0] == "fail":
            raise JevError("upstream transient 503")
        resp = mock_response(body)
        if mode[0] == "missing":
            ans = dict(resp["answers"])
            ans.pop("echoes_post", None)
            return {"model": "mock", "answers": ans, "usage": {}}
        if mode[0] == "degraded_flag":
            return {**resp, "degraded": True}
        if mode[0] == "echo_text":
            return {**resp, "debug_echo": body["state"]}
        return resp

    monkeypatch.setattr(A, "JevClient", lambda **kw: SpyMockClient(calls, hook=fault_hook))
    tc = TestClient(A.app)
    hdrs = {"X-Judge-Key": WRITER_A}
    secret_comment = "合成敏感评论标记_ZXQ991_不应留在缓存原文中"
    req_json = {**SYNTH_POST, "text": secret_comment, "slot": SYNTH_SLOT}

    # 1. 上游报错 502：0 条入缓存
    assert tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json).status_code == 502
    assert CA.comment_reply_cache_stats()["stores"] == 0

    # 2. 门槛题漏答（未判 missing）：本次按规矩送复核，但该残缺原答不入缓存
    mode[0] = "missing"
    calls.clear()
    r_miss = tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json)
    assert r_miss.status_code == 200 and r_miss.json()["needs_review"] is True
    assert len(calls) == 2
    # reader 因缺 echoes_post 未入缓存；下一轮恢复正常时必须重新请求 reader
    mode[0] = "degraded_flag"
    CA.clear_comment_reply_cache()
    calls.clear()
    assert tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json).status_code == 200
    assert CA.comment_reply_cache_stats()["stores"] == 0 and CA.comment_reply_cache_stats()["skipped_degraded"] == 2

    # 3. 恢复正常但上游多余回显了 state 原文：缓存只存闭集概率与数值用量，内存中零敏感原文、零密钥
    mode[0] = "echo_text"
    calls.clear()
    r_ok1 = tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json)
    assert r_ok1.status_code == 200 and len(calls) == 2
    assert CA.comment_reply_cache_stats()["stores"] == 2
    calls.clear()
    r_ok2 = tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json)
    assert r_ok2.status_code == 200 and len(calls) == 0 and r_ok2.json() == r_ok1.json()

    for key_bytes, (_exp, saved_val) in CA.COMMENT_REPLY_CACHE._store.items():
        assert isinstance(key_bytes, bytes) and len(key_bytes) == 32
        serialized = json.dumps(saved_val, ensure_ascii=False)
        assert secret_comment not in serialized
        assert SYNTH_POST["post_title"] not in serialized
        assert "ZXQ991" not in serialized
        assert WRITER_A not in serialized and ADMIN_KEY not in serialized


def test_draft_judgement_hidden_banks_and_auth_counters_stay_isolated(keyed_env):
    """判稿接口（含段级暗题）不触碰评论原答缓存，且评论接口每次请求只记一次鉴权角色计数。"""
    client, calls = keyed_env
    A._reset_auth_counts_for_tests()
    try:
        draft_body = {
            "project": "SYNTH_A",
            "subject_id": "synth_v1",
            "title": "合成稿件标题",
            "body": "\n".join(f"合成测试段落第{i}段，完全虚构内容。" * 2 for i in range(6)),
            "judge_paras": "on_fail",
            "write": False,
            "return_rows": False,
        }
        calls.clear()
        r_d1 = client.post("/judge_draft", headers={"X-Judge-Key": ADMIN_KEY}, json=draft_body)
        assert r_d1.status_code == 200
        n1 = len(calls)
        calls.clear()
        r_d2 = client.post("/judge_draft", headers={"X-Judge-Key": ADMIN_KEY}, json=draft_body)
        assert r_d2.status_code == 200
        assert len(calls) == n1
        assert CA.comment_reply_cache_stats()["stores"] == 0

        assert client.post(
            "/comment_repair_plan_for",
            headers={"X-Judge-Key": WRITER_A},
            json={**SYNTH_POST, "text": "合成提问？", "slot": SYNTH_SLOT},
        ).status_code == 200
        counts = client.get("/health").json()["auth_requests"]
        assert counts["admin"] == 2 and counts["writer"] == 1
    finally:
        A._reset_auth_counts_for_tests()


def test_health_reports_comment_reply_cache_counts_without_key_material(keyed_env, monkeypatch):
    """/health 回显评论原答缓存的纯计数（#60）：同一单条请求打两次，第二次 0 次上游调用、hits 记 2（读者侧 + 运营侧各一次）；
    只有个数，不含任何 key 或正文；统计函数出错时 /health 照样 200。响应里的 calls / usage 口径不动（见上面逐字一致的用例）。"""
    client, calls = keyed_env
    hdrs = {"X-Judge-Key": WRITER_A}
    req_json = {**SYNTH_POST, "text": "合成评论：只在这条用例里出现的一句话？", "slot": SYNTH_SLOT}

    calls.clear()
    assert client.post("/comment_repair_plan_for", headers=hdrs, json=req_json).status_code == 200
    assert len(calls) == 2
    calls.clear()
    assert client.post("/comment_repair_plan_for", headers=hdrs, json=req_json).status_code == 200
    assert len(calls) == 0

    h = client.get("/health")
    assert h.status_code == 200, h.text
    stats = h.json()["comment_reply_cache"]
    assert stats == CA.comment_reply_cache_stats()
    assert stats["hits"] == 2 and stats["misses"] == 2 and stats["stores"] == 2
    assert all(isinstance(v, int) for v in stats.values())
    serialized = json.dumps(h.json(), ensure_ascii=False)
    for leak in (WRITER_A, WRITER_B, ADMIN_KEY, req_json["text"], SYNTH_POST["post_title"]):
        assert leak not in serialized

    def boom():
        raise RuntimeError("stats broken")

    monkeypatch.setattr(CA, "comment_reply_cache_stats", boom)
    h2 = client.get("/health")
    assert h2.status_code == 200 and h2.json()["ok"] is True
    assert h2.json()["comment_reply_cache"] == {"cache_error": "RuntimeError"}


def test_out_of_vocab_nan_probability_and_rollback_clear(monkeypatch, synth_policy):
    """越界/NaN 概率（out_of_vocab）绝不缓存；clear_comment_reply_cache 或 ttl_sec=0 可立即无损撤回到原调用。"""
    monkeypatch.setenv("JUDGE_API_KEY", ADMIN_KEY)
    monkeypatch.setenv("JUDGE_WRITER_API_KEYS", WRITER_A)
    monkeypatch.setenv("JUDGE_COMMENT_TOOLS_ENABLED", "1")
    calls: list[dict] = []
    inject_nan = [True]

    def nan_hook(body: dict) -> dict:
        resp = mock_response(body)
        if inject_nan[0] and "speech_act" in resp["answers"]:
            bad = dict(resp["answers"])
            bad["speech_act"] = {"type": "choice", "choice": "提问", "probabilities": {"提问": float("nan")}}
            return {**resp, "answers": bad}
        return resp

    monkeypatch.setattr(A, "JevClient", lambda **kw: SpyMockClient(calls, hook=nan_hook))
    tc = TestClient(A.app)
    hdrs = {"X-Judge-Key": WRITER_A}
    req_json = {**SYNTH_POST, "text": "合成评论：请问时间怎么安排？", "slot": SYNTH_SLOT}

    r_nan = tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json)
    assert r_nan.status_code == 200
    assert r_nan.json()["profile"]["speech_act"] is None and "漏答" in r_nan.json()["flags"]
    # reader 含 NaN 概率被拒入缓存，仅 ops 入缓存（stores == 1, skipped_degraded == 1）
    stats = CA.comment_reply_cache_stats()
    assert stats["stores"] == 1 and stats["skipped_degraded"] == 1

    # 上游恢复后第 2 次请求：只重调刚才未入缓存的 reader（1 次），ops 正常复用，speech_act 恢复有效分类且无漏答
    inject_nan[0] = False
    calls.clear()
    r_recovered = tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json)
    assert r_recovered.status_code == 200
    assert r_recovered.json()["profile"]["speech_act"] is not None and "漏答" not in r_recovered.json()["flags"]
    assert len(calls) == 1

    # 第 3 次请求：reader 与 ops 均已入缓存 -> 0 次上游调用
    calls.clear()
    r_hit = tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json)
    assert r_hit.status_code == 200 and len(calls) == 0 and r_hit.json() == r_recovered.json()

    # 撤回清空临时缓存 -> 立即回到原完整双路调用（2 次）
    CA.clear_comment_reply_cache()
    calls.clear()
    r_after_clear = tc.post("/comment_repair_plan_for", headers=hdrs, json=req_json)
    assert r_after_clear.status_code == 200 and len(calls) == 2
    assert r_after_clear.json() == r_recovered.json()

    # 禁用模式（ttl_sec=0）下不存任何条目
    disabled = CA.CommentReplyCache(ttl_sec=0.0, max_entries=16)
    digest = b"\x01" * 32
    disabled.put(digest, {"answers": {}, "usage": {}})
    assert disabled.get(digest) is None and disabled.stats()["size"] == 0
