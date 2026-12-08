from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from judge import api as A
from judge.jev_client import JevError


POST = {"project": "TUGE", "post_title": "戒烟第三天", "post_body": "戒烟第三天，嘴里没味，靠嗑瓜子撑着。", "kind": "product"}
SLOT = {"id": "q1", "speech_act": ["提问"], "must_echo": False,
        "value_ok": ["可行动信息", "判断依据", "无"], "min_detail": "无"}


class Answers:
    def __init__(self):
        self.calls = []
        self.omit = set()
        self.overrides = {}
        self.fail = False
        self.ambiguous = set()

    def call(self, body):
        self.calls.append(body)
        if self.fail:
            raise JevError("test outage")
        wanted = {"speech_act": "提问", "register": "随手口语", "reader_value": "无",
                  "detail_level": "无", "comment_intent": "补充信息", "praise_share": "少数"}
        bools = {"echoes_post": True, "has_friction": True}
        out = {}
        for qid, q in body["questions"].items():
            if qid in self.omit:
                continue
            if q["type"] == "noul":
                value = self.overrides.get(qid, bools.get(qid, False))
                out[qid] = {"type": "noul", "noul": 0.52 if qid in self.ambiguous else (0.95 if value else 0.05)}
            else:
                labels = list(q["criteria"])
                value = self.overrides.get(qid, wanted.get(qid, labels[0]))
                out[qid] = {"type": "choice", "choice": value,
                            "probabilities": {k: 0.95 if k == value else 0.01 for k in labels}}
        return {"answers": out, "usage": {"input_tokens": 1}}


@pytest.fixture
def wired(monkeypatch, policy_cfg):
    monkeypatch.setenv("JUDGE_API_KEY", "admin")
    monkeypatch.setenv("JUDGE_WRITER_API_KEYS", "writer")
    monkeypatch.setenv("JUDGE_COMMENT_TOOLS_ENABLED", "1")
    jev = Answers()
    monkeypatch.setattr(A, "JevClient", lambda **kw: jev)
    return TestClient(A.app), jev


def single(client, **changes):
    return client.post("/comment_repair_plan_for", headers={"X-Judge-Key": "writer"},
                       json={**POST, "text": "怎么买呢？", "slot": SLOT, **changes})


def test_writer_key_gets_real_comment_profile_and_unpublished_policy(wired):
    client, jev = wired
    r = single(client)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["passed"] is True and data["profile"]["speech_act"] == "提问"
    assert data["policy"]["published"] is False
    assert "ledger_rows" not in data and "written" not in data
    assert len(jev.calls) == 2


def test_slot_failure_returns_an_actionable_plan(wired):
    client, jev = wired
    jev.overrides["names_brand"] = True   # 只有显式禁名的评论位才因点名不过
    data = single(client, slot={**SLOT, "may_name_brand": False}).json()
    assert data["passed"] is False
    assert any(p["qid"] == "names_brand" and p["definition"] for p in data["plan"])


@pytest.mark.parametrize("qid,value", [("register", "文案腔"), ("reader_value", "只有评价"), ("arranged", True),
                                       ("comment_intent", "引导私信")])
def test_advisory_questions_only_hint(wired, qid, value):
    """D-112 验收口径：只提示的题不合要求时进 hints，不进 plan，不影响 passed。"""
    client, jev = wired
    jev.overrides[qid] = value
    data = single(client, slot={**SLOT, "value_ok": ["可行动信息"], "intent": "补充信息"} if qid == "reader_value"
                  else {**SLOT, "intent": "补充信息"}).json()
    assert data["passed"] is True and data["needs_review"] is False, data
    assert not any(p["qid"] == qid for p in data["plan"])
    assert any(h["qid"] == qid for h in data["hints"]), data["hints"]
    assert qid in data["advisory"] and not data["hard_fails"]


def test_arranged_hint_is_kept_alongside_gate_failures(wired):
    client, jev = wired
    jev.overrides.update(names_brand=True, arranged=True)
    data = single(client, slot={**SLOT, "may_name_brand": False}).json()
    assert data["passed"] is False and [p["qid"] for p in data["plan"]] == ["names_brand"]
    assert [h["qid"] for h in data["hints"]] == ["arranged"]


@pytest.mark.parametrize("how", ["ambiguous", "missing"])
def test_unaccepted_ops_questions_never_gate(wired, how):
    """运营侧题库整套没验收过：is_scripted 标歧义或漏答都不送复核、不判不过（D-112 口径）。"""
    client, jev = wired
    if how == "ambiguous":
        jev.ambiguous = {"is_scripted"}
    else:
        jev.omit.add("is_scripted")
    data = single(client, slot={**SLOT, "intent": "补充信息"}).json()
    assert data["passed"] is True and data["needs_review"] is False, data


def test_every_ops_question_is_advisory():
    from judge.comment_api import ADVISORY
    ops = A.get_bank("comment_ops_v0.2")
    assert {q.id for q in ops.questions} <= ADVISORY


def test_reader_bank_is_the_accepted_c4(wired):
    client, jev = wired
    single(client)
    from judge.comment_api import READER_BANK
    bank = A.get_bank(READER_BANK)
    # 12-07 起（D-192 切换）：C4 原题、bank_version 不变，只是模型换成 jev-1.14.0，所以 digest 跟着变
    assert READER_BANK == "comment_reader_v0.7" and bank.version == "cb-v0.6-candidate4"
    assert bank.model == "jev-1.14.0" and bank.sha256 == "297646dbc8faf33495c6804d1fb41348f5ec349d40ec1b3497fcba9325d8f8f0"
    old = A.get_bank("comment_reader_v0.6")    # D-112 验收的那份原样留着，合同和评测仍绑它
    assert old.model == "jev-1.13.0" and old.sha256 == "a0c04acf37cb05005ed2f3c01ae3b0410221a392da39b665b25879a678cd534d"


def test_single_ambiguity_routes_to_review(wired):
    client, jev = wired
    jev.ambiguous = {"names_brand"}
    data = single(client, slot={**SLOT, "may_name_brand": True}).json()
    assert "names_brand" in data["ambiguous"] and data["passed"] is False and data["needs_review"] is True


def thread(client, comments, **changes):
    return client.post("/judge_thread", headers={"X-Judge-Key": "writer"}, json={**POST, "comments": comments, **changes})


@pytest.mark.parametrize("how", ["ambiguous", "missing"])
def test_unaccepted_thread_questions_do_not_route_to_review(wired, how):
    """整组题库 comment_thread_v0.4 不在 D-112 范围：模型题标歧义或漏答照样报告，但不送复核、不判不过。"""
    client, jev = wired
    if how == "ambiguous":
        jev.ambiguous = {"has_friction"}
    else:
        jev.omit.add("has_friction")
    data = thread(client, [{"text": "怎么买呢"}]).json()
    assert data["needs_review"] is False and data["passed"] is True, data
    assert ("has_friction" in data["ambiguous"]) if how == "ambiguous" else data["unjudged"]


def test_thread_model_failures_are_hints_not_plan(wired):
    client, jev = wired
    jev.overrides["same_template"] = True
    data = thread(client, [{"text": "怎么买呢", "slot": {**SLOT, "id": "a"}}, {"text": "在哪买", "slot": {**SLOT, "id": "b"}}]).json()
    assert data["passed"] is True and data["hard_fails"] == [] and data["plan"] == [], data
    assert data["hints"] and "same_template" in data["advisory"]


def test_named_count_code_check_still_gates(wired):
    client, jev = wired
    jev.overrides["names_brand"] = True
    data = thread(client, [{"text": "这个牌子怎么买", "slot": {**SLOT, "id": "a"}},
                           {"text": "这个牌子在哪买", "slot": {**SLOT, "id": "b"}}], max_named=1).json()
    assert data["passed"] is False and [f[0] for f in data["hard_fails"]] == ["named_count"], data
    assert len(data["plan"]) == 1 and data["plan"][0]["slot"] in {"a", "b"}


def test_brand_question_is_allowed_without_explicit_brand_configuration(wired):
    client, jev = wired
    jev.overrides["names_brand"] = True
    data = single(client, text="样例求职这项服务怎么约呀").json()
    assert data["passed"] is True and data["needs_review"] is False, data
    assert not data["hard_fails"] and data["profile"]["names_brand"] == "是"


@pytest.mark.parametrize("limit", ["omitted", None])
def test_multiple_natural_brand_mentions_have_no_default_quota(wired, limit):
    client, jev = wired
    jev.overrides["names_brand"] = True
    changes = {} if limit == "omitted" else {"max_named": limit}
    data = thread(client, [{"text": "样例求职怎么约", "slot": {**SLOT, "id": "a"}},
                           {"text": "样例求职周末能约吗", "slot": {**SLOT, "id": "b"}}], **changes).json()
    assert data["passed"] is True and data["needs_review"] is False, data
    assert data["code"]["named"] == 2 and not data["hard_fails"]


def test_explicit_zero_brand_quota_is_preserved(wired):
    client, jev = wired
    jev.overrides["names_brand"] = True
    data = thread(client, [{"text": "样例求职怎么约", "slot": SLOT}], max_named=0).json()
    assert data["passed"] is False and data["hard_fails"][0][:3] == ["named_count", "1", "≤0"]
    assert len(data["plan"]) == 1 and data["plan"][0]["slot"] == "q1"


@pytest.mark.parametrize("slot_id", ["exp", "reply"])
@pytest.mark.parametrize("speech_act", ["亲历背书", "旁观推荐"])
def test_source_backed_experience_and_recommendation_fit_default_slots(wired, slot_id, speech_act):
    """用已提供素材的表达作路由回归，不把测试替身当作事实核验或模型质量证明。"""
    from dataclasses import asdict
    from judge.comments import default_slots
    client, jev = wired
    slot = next(s for s in default_slots() if s.id == slot_id)
    jev.overrides.update(speech_act=speech_act, names_brand=True, echoes_post=True, detail_level="具体")
    data = single(client, slot=asdict(slot), text="素材里这位同学在样例求职练了五轮模拟面试，最后一轮把项目职责讲清楚了").json()
    assert data["passed"] is True and data["needs_review"] is False, data
    assert data["profile"]["speech_act"] == speech_act and "背书体" in data["flags"]


def test_every_thread_question_is_advisory():
    from judge.comment_api import THREAD_ADVISORY
    assert {q.id for q in A.get_bank("comment_thread_v0.4").questions} <= THREAD_ADVISORY


def test_thread_uses_slot_author_role_in_both_judgments(wired):
    client, jev = wired
    r = client.post("/judge_thread", headers={"X-Judge-Key": "writer"}, json={**POST, "comments": [
        {"text": "怎么买呢", "slot": {**SLOT, "role": "贴主"}}]})
    assert r.status_code == 200
    reader_call = next(c for c in jev.calls if "speech_act" in c["questions"])
    thread_call = next(c for c in jev.calls if "has_friction" in c["questions"])
    assert reader_call["state"]["评论角色"] == "贴主"
    assert "[贴主]" in thread_call["state"]["评论列表"]


def test_advisory_ambiguity_is_reported_but_not_routed_to_review(wired):
    """运营侧 comment_intent 选了「其他」照样标歧义，但它只提示，不送复核（D-112）；门槛题歧义仍送复核（上面那条）。"""
    client, jev = wired
    jev.overrides["comment_intent"] = "其他"
    data = single(client).json()
    assert "comment_intent" in data["ambiguous"] and data["needs_review"] is False and data["passed"] is True


def test_missing_gate_answer_still_requires_review(wired):
    client, jev = wired
    jev.omit.add("echoes_post")   # 门槛题漏答
    data = single(client).json()
    assert data["needs_review"] is True and data["passed"] is False


def test_thread_propagates_individual_review_and_checks_whole_group(wired):
    client, jev = wired
    jev.overrides["speech_act"] = "亲历背书"
    jev.omit.add("echoes_post")   # 复核来自门槛题漏答，不来自亲历表达分类
    r = client.post("/judge_thread", headers={"X-Judge-Key": "writer"},
                    json={**POST, "comments": [{"text": "我用过", "role": "读者位"}, {"text": "谢谢", "role": "贴主"}]})
    data = r.json()
    assert r.status_code == 200 and data["passed"] is False and data["needs_review"] is True
    assert data["code"]["endorse"] == 2 and len(data["comments"]) == 2
    assert len(jev.calls) == 5


def test_thread_endorsement_classification_does_not_require_review(wired):
    client, jev = wired
    jev.overrides.update(speech_act="亲历背书", names_brand=True)
    data = thread(client, [{"text": "素材里的体验一"}, {"text": "素材里的体验二"}]).json()
    assert data["passed"] is True and data["needs_review"] is False, data
    assert data["code"] == {"n": 2, "named": 2, "endorse": 2}


def test_recommendation_does_not_bypass_an_explicit_question_only_slot(wired):
    client, jev = wired
    jev.overrides["speech_act"] = "旁观推荐"
    data = single(client).json()
    assert data["passed"] is False and data["needs_review"] is False, data
    assert [f[0] for f in data["hard_fails"]] == ["speech_act"]


@pytest.mark.parametrize("endpoint", ["single", "thread"])
def test_internal_stdio_comment_paths_preserve_gate_ambiguity_review(wired, monkeypatch, endpoint):
    from judge import mcp_server as M
    client, jev = wired
    jev.overrides["speech_act"] = "亲历背书"
    jev.ambiguous.add("names_brand")
    monkeypatch.setenv("JUDGE_ALLOW_LOCAL_JEV", "1")
    monkeypatch.setattr(M, "_client", lambda: jev)
    if endpoint == "single":
        data = M.comment_repair_plan_for("标题", POST["post_body"], "素材中提供的体验", {**SLOT, "speech_act": ["亲历背书"]}, project="TUGE")
    else:
        data = M.judge_thread("标题", POST["post_body"], [{"text": "素材中提供的体验"}], project="TUGE")
    assert data["needs_review"] is True, data


def test_generation_loop_preserves_gate_ambiguity_review(wired):
    from judge import comments as C
    from judge.comment_api import READER_BANK
    client, jev = wired
    jev.overrides["speech_act"] = "旁观推荐"
    jev.ambiguous.add("names_brand")
    slot = C.Slot("reply", ["旁观推荐"], must_echo=False, min_detail="无", value_ok=["无"])
    data = C.produce_comments(jev, lambda prompt, n: ["素材中的推荐"], {"title": "标题", "body": POST["post_body"]},
                              [slot], lambda post, slot: "按素材写", reader=A.get_bank(READER_BANK),
                              thread=A.get_bank("comment_thread_v0.4"), k=1, max_repairs=0, max_thread_rounds=0)
    assert data["needs_review"] is True and data["passed"] is False, data


@pytest.mark.parametrize("change", [{"project": "OKMAN"}, {"category": "处方药"}])
def test_policy_rejects_before_any_jev_call(wired, change):
    client, jev = wired
    assert single(client, **change).status_code == 403
    assert jev.calls == []


@pytest.mark.parametrize("change", [{"write": True}, {"published": True}, {"project": " "},
                                     {"slot": {**SLOT, "speech_act": ["编造体验"]}}, {"text": " "}])
def test_invalid_or_relaxing_inputs_rejected_without_spending(wired, change):
    client, jev = wired
    assert single(client, **change).status_code == 422
    assert jev.calls == []


def test_auth_and_default_gold_gate_are_fail_closed(wired, monkeypatch):
    client, jev = wired
    r = client.post("/comment_repair_plan_for", json={**POST, "text": "怎么买", "slot": SLOT})
    assert r.status_code == 401 and jev.calls == []
    monkeypatch.delenv("JUDGE_COMMENT_TOOLS_ENABLED")
    assert single(client).status_code == 503 and jev.calls == []
    assert client.get("/health").json()["comment_tools_enabled"] is False


def test_failure_is_not_a_successful_comment_check(wired):
    client, jev = wired
    jev.fail = True
    assert single(client).status_code == 502


def test_missing_advisory_answer_is_flagged_not_reviewed(wired):
    client, jev = wired
    jev.omit.add("arranged")
    data = single(client).json()
    assert data["passed"] is True and data["needs_review"] is False and "参考题漏答" in data["flags"]
