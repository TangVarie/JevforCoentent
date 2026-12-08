# -*- coding: utf-8 -*-
"""全部用 mock，不联网。跑：python3 -m pytest -q"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from judge import banks as B  # noqa: E402
from judge import core as C  # noqa: E402
from judge import spans as S  # noqa: E402
from judge.jev_client import JevClient, mock_response  # noqa: E402

FQ = ROOT / "banks" / "vendor" / "feature_questions_v0_1.yaml"
READER = ROOT / "banks" / "comment_reader_v0.3.yaml"
OPS = ROOT / "banks" / "comment_ops_v0.2.yaml"
THREAD = ROOT / "banks" / "comment_thread_v0.2.yaml"


# ── 题库 ──

def test_vendor_checksums_match():
    sums = (ROOT / "banks" / "vendor" / "SHA256SUMS").read_text(encoding="utf-8").split()
    want = {p: h for h, p in zip(sums[0::2], sums[1::2])}
    import hashlib
    assert set(want) == {"banks/vendor/feature_questions_v0_1.yaml", "banks/vendor/tv_feature_bank.py"}   # 相对路径，ci.yml 直接 sha256sum -c
    for rel, h in want.items():
        assert hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() == h, rel


def test_workflow_files_parse_as_yaml():
    """GitHub 对解析不了的 workflow 文件是「每次 push 都起一个立刻失败的 run」，本地先拦：含 ${{ }} 的值不能放在 {…} 流式映射里。"""
    import yaml
    for p in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        assert isinstance(d, dict) and "jobs" in d and (True in d or "on" in d), p.name    # YAML 1.1 把裸 on 解析成 True
        for job in d["jobs"].values():
            assert isinstance(job.get("steps"), list) and job["steps"], p.name


def test_bank_sha256_is_tv_normalized_digest(tmp_path):
    """账本里的 bank_sha256 与 TV 的 bank_digest 同口径：冻结（改 status、写回 frozen_sha256）和闸一裁决（缩进的 gate1_status 行）
    都不改变 digest；改题目内容才变。vendor 进来的是 TV 冻结后的那份（frozen + 20 行 gate1_status，D-179：字节变了，digest 没变）。"""
    import re
    b = B.load_bank(FQ, name="feature_questions_v0_1")
    raw = FQ.read_bytes()
    assert b.sha256 == S._tv.bank_digest(raw) and b.sha256 != __import__("hashlib").sha256(raw).hexdigest()
    assert raw.endswith(b"\n") and b"\nstatus: frozen\n" in raw and b"\nstatus: draft\n" not in raw
    assert f"\nfrozen_sha256: {b.sha256}\n".encode("utf-8") in raw
    gate1 = re.compile(rb"(?m)^[ \t]+gate1_status:.*\n")
    assert len(gate1.findall(raw)) == 20

    def digest_of(data: bytes, name: str) -> str:
        p = tmp_path / f"{name}.yaml"; p.write_bytes(data)
        return B.load_bank(p, name="feature_questions_v0_1").sha256

    thawed = re.sub(rb"(?m)^frozen_sha256:.*\n", b"", raw.replace(b"\nstatus: frozen\n", b"\nstatus: draft\n", 1))
    assert b"\nfrozen_sha256:" not in thawed and b"\nstatus: draft\n" in thawed
    assert digest_of(thawed, "thawed") == b.sha256                                     # (a) 解冻 / 冻结
    no_gate1 = gate1.sub(b"", raw)
    assert not gate1.search(no_gate1) and b"\n    gate1_status:" not in no_gate1
    assert digest_of(no_gate1, "no_gate1") == b.sha256                                 # (b) 闸一裁决全删
    flipped = re.sub(rb"(?m)^([ \t]+gate1_status: )pass\b", rb"\1fail", raw, count=1)
    assert flipped != raw and digest_of(flipped, "flipped") == b.sha256                # (c) 一道题 pass → fail
    edited = raw.replace("    ask: 标题是不是一个问句？\n".encode("utf-8"), "    ask: 标题是不是一个疑问句？\n".encode("utf-8"), 1)
    assert edited != raw and digest_of(edited, "edited") != b.sha256                   # 反证：改一道题的题干，digest 要变
    inline = B.load_bank_data({"bank_version": "x-v1", "questions": [{"id": "q", "type": "noul", "instructions": {"zh": "问"},
                                                                     "criteria": {"true": {"zh": "是"}, "false": {"zh": "否"}}}]}, "inline")
    assert inline.fmt == "jev" and len(inline.sha256) == 64 and inline.path is None


@pytest.mark.parametrize("path,fmt,n", [(FQ, "tv", 20), (READER, "jev", 7), (OPS, "jev", 2), (THREAD, "jev", 4)])
def test_load_and_check(path, fmt, n):
    b = B.load_bank(path)
    assert b.fmt == fmt and len(b.questions) == n and B.check_bank(b) == []
    assert b.sha256 and b.version


def test_tv_bank_questions_carry_scope_and_evidence():
    b = B.load_bank(FQ).by_id()
    assert b["title_is_question"].scope == "title" and b["title_is_question"].jtype == "noul"
    assert b["opening_type"].jtype == "choice" and b["opening_type"].evidence == "never"
    assert b["product_role"].needs_evidence("主角") and not b["product_role"].needs_evidence("未出现")
    assert b["has_specific_time"].needs_evidence(True) and not b["has_specific_time"].needs_evidence(False)
    q = B.build_questions(B.load_bank(FQ), ["title_is_question", "opening_type"])
    assert q["title_is_question"]["type"] == "noul" and "只看【标题】" in q["title_is_question"]["instructions"]
    assert set(q["opening_type"]["criteria"]) == {"具体事件", "身份自述", "观点断言", "提问", "数据事实", "感叹情绪", "其他"}


def test_ops_bank_labels_match_tv_check_constraint():
    for path in (OPS, ROOT / "banks" / "comment_ops_v0.1.yaml"):
        labels = list(B.load_bank(path).by_id()["comment_intent"].criteria)
        assert labels == ["补充信息", "反驳质疑", "蓝词植入", "共鸣扩散", "引导私信", "其他"]     # 与 comments.comment_intent 的 CHECK 逐字相同
    # co-v0.2：蓝词植入留在闭集，定义改成只看文字能判的「点名植入」；回填的 state 不再带蓝词清单（D-079 / Mode A）
    assert "蓝词" not in B.load_bank(OPS).by_id()["comment_intent"].criteria["蓝词植入"]
    import importlib.util
    spec = importlib.util.spec_from_file_location("bf", ROOT / "scripts" / "backfill_comments.py"); bf = importlib.util.module_from_spec(spec); spec.loader.exec_module(bf)
    st = bf.state_ops({"title": "t", "raw_content": "正文", "comment_role": "运营", "comment_text": "在哪买", "blue": ["某品牌"]})
    assert "蓝词清单" not in st and "某品牌" not in json.dumps(st, ensure_ascii=False)


# ── 解读与歧义 ──

def test_interpret_noul_and_choice_thresholds():
    b = B.load_bank(READER)
    resp = {"answers": {"names_brand": {"type": "noul", "noul": 0.97},
                        "arranged": {"type": "noul", "noul": 0.43},
                        "speech_act": {"type": "choice", "choice": "亲历背书", "confidence": 0.9,
                                       "probabilities": {"亲历背书": 0.98, "旁观推荐": 0.02}},
                        "register": {"type": "choice", "choice": "文案腔", "confidence": 0.4,
                                     "probabilities": {"文案腔": 0.49, "认真分享": 0.41, "随手口语": 0.1}}}}
    it = B.interpret(b, resp)
    assert it["names_brand"]["answer"] == "是" and it["names_brand"]["p"] == 0.97 and not it["names_brand"]["ambiguous"]
    assert it["arranged"]["answer"] == "否" and it["arranged"]["p"] == 0.57 and it["arranged"]["ambiguous"]
    assert it["speech_act"]["answer"] == "亲历背书" and not it["speech_act"]["ambiguous"]
    assert it["register"]["ambiguous"] and "第一名" in it["register"]["why"]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), 1.7, -0.3, True, "很高", None, [0.9]])
def test_interpret_noul_bad_probability_is_invalid(bad):
    """是非题的概率不是有限数、不在 0–1 之间或根本不是数：按 out_of_vocab 作废，answer 与 p 都是 None。"""
    b = B.load_bank(READER)
    it = B.interpret(b, {"answers": {"names_brand": {"type": "noul", "noul": bad},
                                     "arranged": {"type": "noul", "noul": 0.9}}}, asked=["names_brand", "arranged"])
    assert it["names_brand"] == {"answer": None, "p": None, "ambiguous": False, "invalid_reason": "out_of_vocab"}
    assert it["arranged"]["answer"] == "是" and it["arranged"]["p"] == 0.9          # 同一次返回里别的题不受牵连


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 5.0, -0.1, True, "很高", None, {"x": 1}])
@pytest.mark.parametrize("where", ["chosen", "other"])
def test_interpret_choice_bad_probability_is_invalid(bad, where):
    """选择题概率表里有一项坏了（所选的或别的选项的）：整题 out_of_vocab，不抛异常，也不拿坏数排序。"""
    b = B.load_bank(READER)
    probs = {"亲历背书": 0.6, "旁观推荐": 0.3}
    probs["亲历背书" if where == "chosen" else "旁观推荐"] = bad
    it = B.interpret(b, {"answers": {"speech_act": {"type": "choice", "choice": "亲历背书", "probabilities": probs}}},
                     asked=["speech_act"])
    assert it["speech_act"]["answer"] is None and it["speech_act"]["p"] is None
    assert it["speech_act"]["invalid_reason"] == "out_of_vocab" and "top3" not in it["speech_act"]


def test_interpret_boundary_and_partial_probabilities_still_accepted():
    """0 和 1 是合法概率；数字字符串照旧接受；概率表不要求覆盖全部选项（只给一项也算数）。"""
    b = B.load_bank(READER)
    it = B.interpret(b, {"answers": {"names_brand": {"type": "noul", "noul": 1},
                                     "arranged": {"type": "noul", "noul": "0.0"},
                                     "speech_act": {"type": "choice", "choice": "亲历背书",
                                                    "probabilities": {"亲历背书": 1.0}}}})
    assert it["names_brand"]["answer"] == "是" and it["names_brand"]["p"] == 1.0
    assert it["arranged"]["answer"] == "否" and it["arranged"]["p"] == 1.0 and it["arranged"]["p_yes"] == 0.0
    assert it["speech_act"]["answer"] == "亲历背书" and it["speech_act"]["p"] == 1.0


def test_bad_probability_never_reaches_ledger_row():
    """坏概率作废后，账本行的 answer / prob 是 NULL、带原因；json 里不会出现 NaN。"""
    b = B.load_bank(READER)
    items = B.interpret(b, {"answers": {"names_brand": {"type": "noul", "noul": float("nan")},
                                        "speech_act": {"type": "choice", "choice": "亲历背书",
                                                       "probabilities": {"亲历背书": 1.7}}}},
                        asked=["names_brand", "speech_act"])
    res = C.JudgeResult(bank=b.name, bank_version=b.version, bank_sha256=b.sha256, model=b.model,
                        subject_type="comment", subject_id="s1", items=items)
    rows = C.ledger_rows(res, b, run_tag="t")
    assert len(rows) == 2
    for r in rows:
        assert r["answer"] is None and r["prob"] is None and r["invalid_reason"] == "out_of_vocab"
    json.dumps(rows, allow_nan=False)


# ── 切片与选句 ──

def test_spans_and_askable():
    b = B.load_bank(FQ)
    sp = S.build_spans('【标题】合成标题\n【正文】虚构人物在周末整理书架，用一个下午试了三种摆放顺序，记录下一次还想调整的地方。', mode="markers")
    assert sp["title"] == '合成标题'
    qids, skipped = S.askable(b, sp)
    assert len(qids) == 20 and skipped == {}
    sp2 = S.build_spans('虚构人物在周末整理书架，用一个下午试了三种摆放顺序，记录下一次还想调整的地方。', mode="markers")
    qids2, skipped2 = S.askable(b, sp2)
    assert skipped2 == {"title_is_question": "no_title"} and len(qids2) == 19
    st = S.state_from_spans(sp2)
    assert st["标题"] == "（这篇没有标题）" and "说明" in st


def test_evidence_call_and_apply():
    b = B.load_bank(FQ)
    sp = S.build_spans("标题：早起第几天最难熬？\n正文：早起第12天，写两句。昨天在便利店看到无糖茶就买了一瓶。喝了几口有点苦。", mode="markers")
    items = {"title_is_question": {"answer": "是", "raw": True}, "has_specific_time": {"answer": "是", "raw": True},
             "has_specific_place": {"answer": "否", "raw": False}, "product_role": {"answer": "解决方案", "raw": "解决方案"},
             "opening_type": {"answer": "具体事件", "raw": "具体事件"}}
    body, sent_map = C.build_evidence_call(b, sp, items)
    assert set(body["questions"]) == {"title_is_question", "has_specific_time", "product_role"}
    assert "没有" in body["questions"]["has_specific_time"]["criteria"]
    resp = {"answers": {"title_is_question": {"choice": "1", "probabilities": {"1": 0.9}},
                        "has_specific_time": {"choice": "1", "probabilities": {"1": 0.8}},
                        "product_role": {"choice": "没有", "probabilities": {"没有": 0.7}}}}
    C.apply_evidence(items, resp, sent_map)
    assert items["title_is_question"]["evidence"] == "早起第几天最难熬？"
    assert items["has_specific_time"]["evidence"].startswith("早起第12天")
    assert items["product_role"]["invalid_reason"] == "evidence_not_found" and items["product_role"]["evidence"] is None


# ── 端到端（mock）与账本 ──

def test_judge_note_mock_and_ledger_sql():
    b = B.load_bank(FQ)
    client = JevClient(mock=True)
    r = C.judge_note(client, b, "NUC_phase1_recTEST", "标题：同事搬新家送什么？\n正文： 一个新同事上周搬了新家，预算三百上下。绿植太占地方，摆件不实用。你们一般都带点什么？", with_evidence=True)
    assert r.subject_type == "note" and len(r.items) == 20 and r.calls in (1, 2)
    rows = C.ledger_rows(r, b, run_tag="shadow-test")
    # mock 判出的行 extractor 一律 mock:<模型>（传了 extractor 也不行），写库直接拒绝：假答案进不了真账本
    assert len(rows) == 20 and {x["run_tag"] for x in rows} == {"shadow-test"} and {x["extractor"] for x in rows} == {"mock:1.14.0"}
    assert {x["extractor"] for x in C.ledger_rows(r, b, extractor="jev:1.14.0")} == {"mock:1.14.0"}
    with pytest.raises(ValueError):
        C.postgrest_upsert(rows, "http://127.0.0.1:9", "k")
    r.meta["mock"] = False
    assert {x["extractor"] for x in C.ledger_rows(r, b)} == {"jev:1.14.0"}   # fq 题库没写模型，用代码默认（12-07 起 1.14.0，D-192）
    for x in rows:
        assert set(x) == set(C.LEDGER_COLUMNS) and x["bank_version"] == "fq-v0.1" and x["bank_sha256"] == b.sha256
        if x["invalid_reason"]:
            assert x["answer"] is None and x["evidence"] is None and x["prob"] is None      # 无效行 prob 也是 NULL，同 TV
        elif x["answer"] is not None:
            assert 0 <= x["prob"] <= 1
    sql = C.rows_to_sql(rows)
    assert sql.startswith("INSERT INTO truth_vault.note_feature_answers") and "ON CONFLICT (subject_type, subject_id, question_id, question_version, extractor, run_tag)" in sql
    assert "'NUC_phase1_recTEST'" in sql and sql.count("VALUES") == 1


def test_judge_state_mock_and_determinism():
    b = B.load_bank(READER)
    client = JevClient(mock=True)
    st = {"帖子标题": "x", "评论原文": "在哪里"}
    r1 = C.judge_state(client, b, "c1", st); r2 = C.judge_state(client, b, "c1", st)
    assert r1.items == r2.items and set(r1.items) == set(b.ids())
    rows = C.ledger_rows(r1, b, run_tag="primary")
    assert {x["subject_type"] for x in rows} == {"comment"}


def test_mock_response_shape():
    body = {"state": {"a": 1}, "questions": {"q1": {"type": "noul", "criteria": {"true": "t", "false": "f"}},
                                            "q2": {"type": "choice", "criteria": {"x": "1", "y": "2"}}}}
    resp = mock_response(body)
    assert 0 <= resp["answers"]["q1"]["noul"] <= 1 and resp["answers"]["q2"]["choice"] in ("x", "y")
    assert abs(sum(resp["answers"]["q2"]["probabilities"].values()) - 1) < 1e-9


# ── API ──

def test_api_health_banks_and_judge_mock(monkeypatch):
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.setenv("JUDGE_API_KEY", "k")
    from fastapi.testclient import TestClient
    from judge.api import app
    c = TestClient(app)
    h = c.get("/health").json()
    assert h["ok"] and "feature_questions_v0_1" in h["banks"] and "comment_reader_v0.3" in h["banks"]
    assert c.get("/banks").status_code == 401
    bl = c.get("/banks", headers={"X-Judge-Key": "k"}).json()
    assert all(x["problems"] == [] for x in bl)
    body = {"bank": "feature_questions_v0_1", "run_tag": "shadow-t", "subjects": [
        {"subject_type": "note", "subject_id": "n1", "raw_content": "标题：测试标题？\n正文：昨天在药店买了一盒东西，嚼了几口辣嗓子，有点想戒了。大家怎么看？"}]}
    r = c.post("/judge", json=body, headers={"X-Judge-Key": "k"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["rows"] == 20 and d["results"][0]["subject_id"] == "n1" and d["written"] is None
    body2 = {"bank": "comment_reader_v0.3", "subjects": [{"subject_type": "comment", "subject_id": "c1", "state": {"评论原文": "在哪里"}}]}
    r2 = c.post("/judge", json=body2, headers={"X-Judge-Key": "k"})
    assert r2.status_code == 200 and r2.json()["rows"] == 7
    assert c.post("/judge", json={"bank": "nope", "subjects": [{"subject_id": "x", "state": {}}]}, headers={"X-Judge-Key": "k"}).status_code == 404


# ── 生产回路（mock + Echo 生成端）──

def test_loop_compile_judge_repair_produce():
    from judge import loop as L
    client = JevClient(mock=True)
    fq = B.load_bank(FQ, name="feature_questions_v0_1")
    ph = B.load_bank(ROOT / "banks" / "platform_health_v0.1.yaml", name="platform_health_v0.1")
    hf = B.load_bank(ROOT / "banks" / "human_feel_para_v0.1.yaml", name="human_feel_para_v0.1")
    proj = L.compile_project_bank({"intents": [{"label": "烟瘾场景", "means": "想抽烟的时刻"}],
                                   "hard_rules": [{"id": "no_price", "ask": "有没有说便宜？", "yes": "说了", "no": "没说", "want": False}],
                                   "angle": {"label": "教练劝戒烟", "means": "健身房"}})
    assert proj.ids() == ["intent_of_para", "no_price", "on_angle"] and B.check_bank(proj) == []
    draft = {"title": "游泳班教练劝我先调作息", "body": "上个月报了个游泳班。\n教练问我平时是不是熬夜。\n报名花了两千出头，有点心疼。\n你们是先调作息还是边学边调？"}
    hard = {("platform_health_v0.1", "efficacy_claim"): "否", ("project", "no_price"): "否"}
    dj = L.judge_draft(client, draft, fq=fq, platform=ph, project=proj, human=hf, judge_paras="always", hard_rules=hard)
    assert set(dj.detail) == {"feature_questions_v0_1", "platform_health_v0.1", "project"}
    assert len(dj.para_items) == 4 and dj.para_stats["n"] == 4 and "intents" in dj.para_stats
    assert all("intent_of_para" in p["items"] for p in dj.para_items)
    plan = L.repair_plan(dj, {"feature_questions_v0_1": fq, "platform_health_v0.1": ph, "project": proj, "human_feel_para_v0.1": hf})
    assert isinstance(plan, list) and all("instruction" in p for p in plan)
    assert L.parse_draft("标题：甲\n正文：乙\n丙") == {"title": "甲", "body": "乙\n丙"}
    gen = L.EchoGenerator()
    prompt = "写三版：⟪标题：一\n正文：第一版正文。⟫⟪标题：二\n正文：第二版正文。⟫⟪标题：三\n正文：第三版正文。⟫"
    (best, bj), ranking = L.best_of_k(client, gen, prompt, 3, judge_kwargs=dict(fq=fq, platform=ph, hard_rules=hard), target=None)
    assert len(ranking) == 3 and best["title"] in ("一", "二", "三")
    out = L.produce(client, gen, prompt, k=2, max_repairs=1, fq=fq, platform=ph, project=proj, human=hf, hard_rules=hard)
    assert set(out) >= {"draft", "passed", "profile", "trail", "calls"} and out["trail"][0]["step"] == "best_of_k"


def test_mcp_tools_mock(monkeypatch, mcp_via_testclient):
    """稿子三个工具是 HTTP 服务的薄客户端（A-09，urlopen 打到 TestClient）；评论工具是本机路径，要显式放行。"""
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.setenv("JUDGE_PROJECT", "TUGE"); monkeypatch.setenv("JUDGE_ALLOW_LOCAL_JEV", "1")
    from judge import mcp_server as M
    names = {b["name"] for b in M.list_banks()}
    assert {"feature_questions_v0_1", "comment_reader_v0.7", "platform_health_v0.1", "human_feel_para_v0.2"} <= names
    body = "上个月报了个游泳班，第一段讲事。\n第二段讲感受，挺累的但开心。\n大家怎么看，是先调作息还是边学边调？"
    d = M.judge_draft("测试标题？", body)
    assert set(d) >= {"passed", "profile", "hard_fails", "para_stats", "policy", "plan"} and d["policy"]["project"] == "TUGE" and "ledger_rows" not in d
    plan = M.repair_plan_for("测试标题？", body)
    assert isinstance(plan["plan"], list) and plan["recorded"] == []
    assert M.judge_draft("测试标题？", "太短")["invalid_reason"] == "text_too_short"
    assert all(r.get_header("X-judge-key") == "k" for r in mcp_via_testclient) and len(mcp_via_testclient) == 4
    cs = M.judge_comments("标题", "正文", [{"id": "c1", "text": "在哪里"}, {"id": "c2", "text": "感谢老师帮我拿到结果"}])
    assert len(cs) == 2 and all("flags" in c and "speech_act" in c["items"] for c in cs) and len(mcp_via_testclient) == 4   # 评论不走 HTTP


# ── 外部语料：预算、去重、上限（mock 供应商 + mock Jev）──

def test_external_budget_dedupe_caps(tmp_path):
    from judge import external as E
    import yaml
    cfg = yaml.safe_load((ROOT / "config" / "external_corpus.yaml").read_text(encoding="utf-8"))
    cfg["categories"] = cfg["categories"][:2]; cfg["pages_per_sort"] = 1; cfg["max_keep_per_category_per_run"] = 5
    triage = B.load_bank(ROOT / "banks" / "external_triage_v0.1.yaml", name="external_triage_v0.1")
    fq = B.load_bank(FQ, name="feature_questions_v0_1")
    jev = JevClient(mock=True)
    # 1) 正常跑：每品类最多 5 篇，搜索页数 = 2 品类 × 4 词 × 2 排序 = 16 之内（到上限就不再搜）
    prov = E.TikHubClient(budget=E.Budget(limit_usd=5.0), mock=True)
    state = {"seen": {}, "monthly": {}}
    rep = E.run_once(cfg, prov, jev, triage, fq, state)
    assert all(s["kept"] <= 5 for s in rep.per_category.values()) and rep.searched <= 16 and rep.stopped_reason == ""
    assert rep.spent_usd == round(rep.calls * 0.01, 4) and len(rep.rows) == rep.judged * (20 + 4)
    kept_ids = {n["note_id"] for n in rep.kept_notes}
    assert all(state["seen"][i]["kept"] for i in kept_ids)
    # 2) 第二次跑：上次见过的全部去重（上次到上限就停搜了，所以还会有新候选），留下的不与上次重复
    prov2 = E.TikHubClient(budget=E.Budget(limit_usd=5.0), mock=True)
    rep2 = E.run_once(cfg, prov2, jev, triage, fq, state)
    assert rep2.duplicates >= 1 and not (kept_ids & {n["note_id"] for n in rep2.kept_notes})
    # 2b) 把每类上限放到很大再跑一次：这次所有候选都见过 → 全部重复、一篇不留
    cfg_big = dict(cfg); cfg_big["max_keep_per_category_per_run"] = 10**6
    E.run_once(cfg_big, E.TikHubClient(budget=E.Budget(limit_usd=50.0), mock=True), jev, triage, fq, state)
    rep2b = E.run_once(cfg_big, E.TikHubClient(budget=E.Budget(limit_usd=50.0), mock=True), jev, triage, fq, state)
    assert rep2b.duplicates == rep2b.candidates and rep2b.triaged_kept == 0
    # 3) 预算极小：提前停，报告里写原因
    prov3 = E.TikHubClient(budget=E.Budget(limit_usd=0.02), mock=True)
    rep3 = E.run_once(cfg, prov3, jev, triage, fq, {"seen": {}, "monthly": {}})
    assert "预算" in rep3.stopped_reason and rep3.calls <= 2
    # 4) 月上限：已到就整类跳过
    st4 = {"seen": {}, "monthly": {rep.started[:7]: {cfg["categories"][0]["name"]: 999}}}
    rep4 = E.run_once(cfg, E.TikHubClient(budget=E.Budget(limit_usd=5.0), mock=True), jev, triage, fq, st4)
    assert rep4.per_category[cfg["categories"][0]["name"]].get("note") == "本月上限已到"
    # 5) 外部笔记表 SQL 与账本 SQL
    sql = E.rows_to_sql_external(E.external_note_rows(rep.kept_notes, "ext-test"))
    assert sql.startswith("INSERT INTO truth_vault.external_notes") and "ON CONFLICT (note_id)" in sql
    assert {r["subject_type"] for r in rep.rows} == {"external_note"} and {r["run_tag"] for r in rep.rows} == {"external"}


def test_external_find_notes_and_normalize():
    from judge import external as E
    raw = {"code": 200, "data": {"result": {"items": [{"note_card": {"note_id": "abc", "display_title": "标题", "desc": "正文", "user": {"nickname": "n"},
                                                                     "interact_info": {"liked_count": "1.2万", "comment_count": "3"}}}]}}}
    notes = E._find_notes(raw)
    assert len(notes) == 1
    n = E.normalize_note(notes[0], "kw", "cat", "general")
    assert n["note_id"] == "abc" and n["title"] == "标题" and n["liked"] == 12000 and n["comments"] == 3 and n["author"] == "n"


# ── 评论回路：题库 v0.4 占位符 + 有脚本的假 Jev（按评论文字给答案）──

READER4 = ROOT / "banks" / "comment_reader_v0.4.yaml"
THREAD3 = ROOT / "banks" / "comment_thread_v0.3.yaml"


def test_reader_v04_equals_v03_for_fixture_case():
    """v0.4 只是把按篇变的词换成占位符；填上用例文件（合成帖子）的 fill 后，发给 Jev 的题目与 v0.3 逐字相同。"""
    cases = json.loads((ROOT / "fixtures" / "comment_cases.json").read_text(encoding="utf-8"))
    b3, b4 = B.load_bank(READER), B.load_bank(READER4)
    assert B.unfilled(b4) == ["echoes_post"] and B.unfilled(b4, cases["fill"]) == []
    assert B.build_questions(b4, fill=cases["fill"]) == B.build_questions(b3)
    t2, t3 = B.load_bank(THREAD), B.load_bank(THREAD3)
    tcases = json.loads((ROOT / "fixtures" / "thread_cases.json").read_text(encoding="utf-8"))
    assert B.build_questions(t3, fill=tcases["fill"]) == B.build_questions(t2)


class ScriptedJev:
    """按评论文字给固定答案的假 Jev：测回路的路由、修改单、best-of-k 和换位，不测模型。"""

    def __init__(self):
        self.calls = 0

    @staticmethod
    def _choice(qid, label, labels, p=0.9):
        rest = (1 - p) / max(1, len(labels) - 1)
        probs = {lab: (p if lab == label else rest) for lab in labels}
        return {"type": "choice", "choice": label, "confidence": p, "probabilities": probs}

    def call(self, body):
        self.calls += 1
        st, qs = body["state"], body["questions"]
        text = st.get("评论原文") or st.get("评论列表") or ""
        ans = {}
        if "评论列表" in st:                                   # 评论区题
            n_praise = text.count("帮我")
            n = max(1, text.count("\n") + 1)
            ans["praise_share"] = self._choice("praise_share", "多数" if n_praise / n > 0.75 else "少数" if n_praise / n < 0.25 else "一半左右", ["少数", "一半左右", "多数"])
            ans["same_template"] = {"type": "noul", "noul": 0.9 if n_praise >= 2 else 0.1}
            ans["has_friction"] = {"type": "noul", "noul": 0.9 if ("[贴主]" in text or "别信" in text) else 0.1}
            ans["thread_arranged"] = {"type": "noul", "noul": 0.8 if n_praise >= 2 else 0.2}
            return {"model": "scripted", "answers": {k: v for k, v in ans.items() if k in qs}, "usage": {}}
        endorse = "帮我" in text
        named = "样例求职" in text or "@" in text
        ask = text.endswith("？") or text.endswith("?") or text in ("在哪里",)
        sa_labels = ["提问", "质疑", "补充经验", "亲历背书", "旁观推荐", "回复答疑", "闲聊表情", "说不清"]
        if "回复对象" in st and not ask:
            sa = "回复答疑"
        elif ask:
            sa = "提问"
        elif endorse:
            sa = "亲历背书"
        elif "别信" in text:
            sa = "质疑"
        else:
            sa = "补充经验"
        ans["speech_act"] = self._choice("speech_act", sa, sa_labels, 0.95)
        ans["names_brand"] = {"type": "noul", "noul": 0.97 if named else 0.05}
        ans["echoes_post"] = {"type": "noul", "noul": 0.9 if ("投递表" in text or "五轮" in text) else 0.2}
        ans["detail_level"] = self._choice("detail_level", "具体" if "五轮" in text else "无" if (ask or endorse) else "模糊", ["无", "模糊", "具体"])
        ans["register"] = self._choice("register", "文案腔" if endorse else "随手口语" if len(text) < 12 else "认真分享", ["随手口语", "认真分享", "文案腔", "说不清"])
        ans["reader_value"] = self._choice("reader_value", "可行动信息" if named and sa == "回复答疑" else "只有评价" if endorse else "无" if ask else "判断依据",
                                           ["可行动信息", "判断依据", "只有评价", "无"])
        ans["arranged"] = {"type": "noul", "noul": 0.75 if endorse else 0.3}
        ans["comment_intent"] = self._choice("comment_intent", "补充信息" if sa in ("补充经验", "回复答疑") else "共鸣扩散" if endorse else "其他",
                                             ["补充信息", "反驳质疑", "蓝词植入", "共鸣扩散", "引导私信", "其他"])
        ans["is_scripted"] = {"type": "noul", "noul": 0.8 if endorse else 0.2}
        return {"model": "scripted", "answers": {k: v for k, v in ans.items() if k in qs}, "usage": {"input_tokens": 1, "output_tokens": 1}}


POST = {"title": "英硕回国找工作，有人和我一样没头绪吗？", "kind": "agency",       # 合成帖子，同 fixtures/comment_cases.json
        "body": "我英硕一年制，刚回来的时候连岗位名称都看不懂。报名前我追着问模拟面试是不是真人一对一。他们按岗位陪我过，四十多个岗位的投递表，模拟面试做了五轮。",
        "points": ["英硕一年制", "追着问模拟面试是不是真人一对一", "四十多个岗位的投递表", "五轮模拟面试"]}


def test_comment_defaults_allow_natural_brand_and_source_backed_experience():
    from judge import comments as CM
    slots = CM.default_slots()
    assert all(s.may_name_brand and s.wants()["names_brand"] == "不限" for s in slots)
    for sid in ("exp", "reply"):
        slot = next(s for s in slots if s.id == sid)
        assert set(CM.ENDORSE) <= set(slot.speech_act)
    configured = CM.slots_from_brief({"comment_slots": [
        {"id": "default", "speech_act": ["提问"]},
        {"id": "explicit", "speech_act": ["提问"], "may_name_brand": False}]})
    assert configured[0].may_name_brand and configured[0].wants()["names_brand"] == "不限"
    assert not configured[1].may_name_brand and configured[1].wants()["names_brand"] == "否"
    prompt = CM.comment_repair_prompt(POST, "原评论", [], next(s for s in slots if s.id == "exp"))
    assert "亲历背书" in prompt and "旁观推荐" in prompt and "不必每条都提" in prompt
    assert "不要加评价词" not in prompt and "不要新增或编造使用事实" in prompt


def test_comment_fill_and_judge_routes():
    from judge import comments as CM
    reader, ops = B.load_bank(READER4), B.load_bank(OPS)
    fill = CM.fill_for(POST)
    assert fill["subject"] == "这家机构" and "五轮模拟面试" in fill["post_points"] and fill["post_examples"].startswith("「英硕一年制」")
    assert CM.fill_for({"title": "t", "body": "戒烟第三天，嘴里没味。", "kind": "product"})["subject"] == "这个产品"
    jev = ScriptedJev()
    # 背书体：只判不算硬伤（slot=None），保留分类标记，不因分类自动送复核
    cj = CM.judge_comment(jev, POST, "一年制硕士特别需要有人陪着练面试 样例求职的老师帮我找准了发力点", None, reader, ops=ops, fill=fill)
    assert not cj.needs_review and {"背书体", "文案腔", "只有评价", "像安排的", "像脚本"} <= set(cj.flags) and cj.passed()
    # 默认经验位允许亲历/推荐和点名，其余接帖、细节等要求照常判断
    exp = CM.default_slots()[2]
    assert exp.id == "exp"
    cj2 = CM.judge_comment(jev, POST, "一年制硕士特别需要有人陪着练面试 样例求职的老师帮我找准了发力点", exp, reader, ops=ops, fill=fill)
    fails = {f[0] for f in cj2.hard_fails}
    assert fails == {"echoes_post", "register", "reader_value", "detail_level", "comment_intent"}
    plan = CM.comment_repair_plan(cj2, {"reader": reader, "ops": ops}, fill)
    assert len(plan) == len(cj2.hard_fails) and all(p["definition"] for p in plan)
    assert any("英硕一年制" in p["instruction"] for p in plan)                    # 接帖定义中的占位符已按本篇填好
    assert not any("{" in p["instruction"] for p in plan)
    # 提问位：「在哪里」过
    q1 = CM.default_slots()[0]
    cj3 = CM.judge_comment(jev, POST, "在哪里", q1, reader, ops=ops, fill=fill)
    assert cj3.passed() and cj3.profile()["speech_act"] == "提问"
    # 漏填占位符 → 报错，不会拿默认要点去判
    with pytest.raises(ValueError):
        CM.judge_comment(jev, POST, "在哪里", q1, reader, fill={"subject": "这家机构"})


def test_produce_comments_best_of_k_repair_and_thread_swap():
    from judge import comments as CM
    from judge.loop import EchoGenerator
    reader, ops, thread = B.load_bank(READER4), B.load_bank(OPS), B.load_bank(THREAD3)
    jev = ScriptedJev()
    slots = CM.default_slots(n_questions=1)          # q1 提问 · exp 补充经验 · reply 贴主回复
    # 每一位的候选放在 prompt 的 ⟪…⟫ 里（EchoGenerator 就吐这些）；exp 位第一轮全是背书体，修补时 Echo 吐出修改单 prompt 里的 ⟪…⟫ → 给它一条能过的
    cands = {"q1": ["⟪文科能不能做？⟫", "⟪在哪里⟫"],
             "exp": ["⟪一年制硕士特别需要有人陪着练面试 样例求职的老师帮我找准了发力点⟫", "⟪谢谢样例求职 帮我熬过了最慌的春招补录⟫"],
             "reply": ["⟪@样例求职 SampleJobs⟫"]}
    calls_per_slot = {}

    def prompt_for(post, slot):
        calls_per_slot[slot.id] = calls_per_slot.get(slot.id, 0) + 1
        return "\n".join(cands[slot.id])

    class RepairingEcho(EchoGenerator):
        def __call__(self, prompt, n=1):
            if "修改单" in prompt:                      # 修补：给一条按修改单改过的（接住帖子、有情境、不点名）
                return ["我也是一年制，当时也追着问了模拟面试是不是真人，后来五轮练下来才踏实"]
            return super().__call__(prompt, n)

    out = CM.produce_comments(jev, RepairingEcho(), POST, slots, prompt_for, reader=reader, thread=thread, ops=ops, k=2, max_repairs=1)
    by = {c["slot"]: c for c in out["comments"]}
    assert by["q1"]["passed"] and by["reply"]["passed"] and by["reply"]["profile"]["names_brand"] == "是"
    assert by["exp"]["passed"] and "五轮" in by["exp"]["text"] and by["exp"]["profile"]["speech_act"] == "补充经验"
    steps = [t["step"] for t in out["trail"]]
    assert "best_of_k:q1" in steps and "repair_1:exp" in steps and steps[-1].startswith("thread_")
    assert out["thread"]["items"]["has_friction"]["answer"] == "是"     # 贴主回复算摩擦
    assert out["thread"]["code"] == {"n": 3, "named": 1, "endorse": 0} and out["passed"] and out["calls"] == jev.calls
    # 成组不过 → 换位：三条背书体的组，评论区判同一句式 + 像安排的，thread_repair_plan 指到那几位
    bad = [CM.judge_comment(jev, POST, t, None, reader, fill=CM.fill_for(POST)) for t in
           ["样例求职的老师帮我讲明白了", "谢谢样例求职 帮我熬过了补录", "在哪里"]]
    unlimited = CM.judge_thread(jev, POST, [{"text": cj.text} for cj in bad], thread, fill=CM.fill_for(POST), judged=bad)
    assert unlimited.code["named"] == 2 and "named_count" not in {f[0] for f in unlimited.hard_fails}
    tj = CM.judge_thread(jev, POST, [{"text": cj.text} for cj in bad], thread, fill=CM.fill_for(POST), judged=bad, max_named=1)
    assert {f[0] for f in tj.hard_fails} >= {"same_template", "thread_arranged", "named_count"}
    plan = CM.thread_repair_plan(tj, [CM.Slot("a", ["补充经验"], may_name_brand=False),
                                    CM.Slot("b", ["补充经验"], may_name_brand=False), CM.Slot("c", ["提问"])], bad)
    # a / b 是背书体；这组没有摩擦（没有贴主回复、没有质疑）→ 提问位 c 也要重出成审慎的追问（摩擦那题也「不过就换位」）
    assert {p["slot"] for p in plan} == {"a", "b", "c"} and "摩擦" in next(p["why"] for p in plan if p["slot"] == "c")
    assert "has_friction" in {f[0] for f in tj.hard_fails}


def test_mcp_comment_tools_mock(monkeypatch):
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.setenv("JUDGE_PROJECT", "TUGE"); monkeypatch.setenv("JUDGE_ALLOW_LOCAL_JEV", "1")   # 本机路径（A-09）
    from judge import mcp_server as M
    r = M.comment_repair_plan_for("标题", "戒烟第三天，嘴里没味，靠嗑瓜子撑着。", "在哪里买的", {"id": "q1", "speech_act": ["提问"], "must_echo": False,
                                  "value_ok": ["可行动信息", "判断依据", "无"], "min_detail": "无"})
    assert set(r) >= {"passed", "plan", "profile", "hard_fails"} and "speech_act" in r["profile"]
    t = M.judge_thread("标题", "戒烟第三天，嘴里没味，靠嗑瓜子撑着。", [{"text": "在哪里买的", "role": "读者位"}, {"text": "药店就有", "role": "贴主", "reply_to_text": "在哪里买的"}])
    assert set(t) >= {"passed", "items", "code", "comments"} and t["code"]["n"] == 2 and "praise_share" in t["items"]


# ── API：鉴权 fail-closed、并行与部分失败、/judge_draft ──

def test_api_auth_fail_closed(monkeypatch):
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.delenv("JUDGE_API_KEY", raising=False); monkeypatch.delenv("JUDGE_ALLOW_ANONYMOUS", raising=False)
    from fastapi.testclient import TestClient
    from judge.api import app
    c = TestClient(app)
    assert c.get("/health").json()["auth"] == {"mode": "unconfigured", "required": False, "writer_keys": 0}
    assert c.get("/banks").status_code == 503                                  # 没配 key：拒绝，不放行
    assert c.get("/banks", headers={"X-Judge-Key": "anything"}).status_code == 503
    monkeypatch.setenv("JUDGE_ALLOW_ANONYMOUS", "1")
    assert c.get("/banks").status_code == 200 and c.get("/health").json()["auth"]["mode"] == "anonymous"
    monkeypatch.setenv("JUDGE_API_KEY", "k")
    assert c.get("/banks").status_code == 401 and c.get("/banks", headers={"X-Judge-Key": "k"}).status_code == 200


def test_api_judge_parallel_partial_errors_and_rows(monkeypatch):
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.setenv("JUDGE_API_KEY", "k"); monkeypatch.setenv("JUDGE_WORKERS", "3")
    from fastapi.testclient import TestClient
    from judge import api as A
    c = TestClient(A.app); H = {"X-Judge-Key": "k"}
    subs = [{"subject_type": "note", "subject_id": f"n{i}", "raw_content": f"标题：测试{i}？\n正文：昨天在药店买了一盒东西，嚼了几口辣嗓子，有点想戒了。大家怎么看第{i}次？"} for i in range(6)]
    d = c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": subs, "run_tag": "t"}, headers=H).json()
    assert [r["subject_id"] for r in d["results"]] == [f"n{i}" for i in range(6)] and d["errors"] == 0   # 并行仍按原顺序返回
    assert d["rows"] == 120 and len(d["ledger_rows"]) == 120 and d["ledger_rows"][0]["run_tag"] == "t"
    r = c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": [dict(subs[0], title_extraction="nope")]}, headers=H)
    assert r.status_code == 422                                                # 形状错误整批先拒，不调 Jev
    # 真实的 JevError 路径：judge_note 在线程里抛，_judge_one 只让那个 subject 带 error；n0/n1 用 Barrier 证明确实并行
    # （串行时 n0 会在 Barrier 上超时，被 _judge_one 兜成第二个 error，errors 变 2，测试就红）
    import threading
    from judge.jev_client import JevError
    barrier = threading.Barrier(2, timeout=5)
    real_note = A.judge_note

    def wrapped(client, bank, subject_id, raw, **kw):
        if subject_id in ("n0", "n1"):
            barrier.wait()
        if subject_id == "n2":
            raise JevError("boom")
        return real_note(client, bank, subject_id, raw, **kw)

    monkeypatch.setattr(A, "judge_note", wrapped)
    d2 = c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": subs}, headers=H).json()
    assert d2["errors"] == 1 and d2["results"][2] == {"subject_type": "note", "subject_id": "n2", "error": "Jev 调用失败：boom"}
    assert d2["rows"] == 100 and [r["subject_id"] for r in d2["results"]] == [f"n{i}" for i in range(6)]
    # 不是 JevError 的异常也只影响那一个 subject，标成「判定失败」
    monkeypatch.setattr(A, "judge_note", lambda client, bank, subject_id, raw, **kw: (_ for _ in ()).throw(KeyError("noul")) if subject_id == "n1" else real_note(client, bank, subject_id, raw, **kw))
    d3 = c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": subs[:3]}, headers=H).json()
    assert d3["errors"] == 1 and d3["results"][1]["error"].startswith("判定失败（KeyError）")
    # 全部失败才 502
    monkeypatch.setattr(A, "judge_note", lambda *a, **k: (_ for _ in ()).throw(JevError("down")))
    assert c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": subs[:2]}, headers=H).status_code == 502
    # write=true：mock 模式一律 422（假答案不进账本）；非 mock 而没配 Supabase → 503；都在调 Jev 之前
    monkeypatch.delenv("SUPABASE_URL", raising=False); monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    calls = []
    monkeypatch.setattr(A, "judge_note", lambda *a, **k: calls.append(1) or real_note(*a, **k))
    assert c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": subs[:1], "write": True}, headers=H).status_code == 422 and calls == []
    monkeypatch.setenv("JUDGE_MOCK", "0")
    assert c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": subs[:1], "write": True}, headers=H).status_code == 503 and calls == []
    # write=true 又 with_evidence=false：答「是」没证据的行按 TV 契约是无效行，直接 422
    assert c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": subs[:1], "write": True, "with_evidence": False}, headers=H).status_code == 422 and calls == []


def test_api_judge_draft_with_brief(monkeypatch, policy_cfg):
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.setenv("JUDGE_API_KEY", "k")
    from fastapi.testclient import TestClient
    from judge.api import app
    c = TestClient(app); H = {"X-Judge-Key": "k"}
    body = {"title": "游泳班教练劝我先调作息", "body": "上个月报了个游泳班。\n教练问我平时是不是熬夜。\n报名花了两千出头，有点心疼。\n你们是先调作息还是边学边调？",
            "subject_id": "11111111-2222-3333-4444-555555555555", "project": "TUGE",
            "brief": {"intents": [{"label": "烟瘾场景", "means": "想抽烟的时刻"}],
                      "hard_rules": [{"id": "must_ask", "ask": "有没有向读者提问？", "yes": "问了", "no": "没问", "want": True}]},
            "judge_paras": "always", "run_tag": "aw-shadow"}
    d = c.post("/judge_draft", json=body, headers=H).json()
    assert set(d) >= {"passed", "profile", "hard_fails", "plan", "para_stats", "detail", "ledger_rows", "banks", "hard_rules", "ignored_banks"}
    assert set(d["detail"]) == {"feature_questions_v0_1", "platform_health_v0.1", "project"} and d["para_stats"]["n"] == 4
    assert "must_ask" in d["detail"]["project"] and "efficacy_promise" in d["detail"]["feature_questions_v0_1"]
    rows = d["ledger_rows"]
    # 整篇的行 subject_id 就是这篇；判段的行也进账本（codex review on #2），subject_id 带 :p<段号>，主键不撞
    sid = body["subject_id"]
    assert rows and {r["subject_id"] for r in rows} == {sid} | {f"{sid}:p{i}" for i in range(1, 5)}
    assert {r["subject_type"] for r in rows} == {"aw_version"}
    from judge.hidden import all_hidden
    from judge.api import get_bank
    hf_bank = get_bank("human_feel_para_v0.2"); hid = all_hidden({hf_bank.name: hf_bank})
    assert hid and {r["question_id"] for r in rows if r["subject_id"] != sid} == {"intent_of_para"} | (set(hf_bank.ids()) - hid)
    assert d["rows"] > len(rows)                       # 暗题的行写账本，但不回给调用方
    assert {r["run_tag"] for r in rows} == {"aw-shadow"} and any(r["question_id"] == "must_ask" for r in rows)
    # brief 的 want 接到了判定：期望「是」，答案不是「是」就是硬伤，修改单里有它（mock 对这段稿的答案是确定的）
    assert d["hard_rules"]["project:must_ask"] == "是"
    ans = d["detail"]["project"]["must_ask"]["answer"]
    hf = [f for f in d["hard_fails"] if f[1] == "must_ask"]
    assert (len(hf) == 1 and hf[0][:3] == ["project", "must_ask", ans]) == (ans != "是")
    # 再发一次、want 取答案的反面：mock 对同一 state + 题目的答案是确定的，所以这次必有硬伤、修改单必有它（无条件断言）
    body_opp = dict(body, brief={"hard_rules": [dict(body["brief"]["hard_rules"][0], want=(ans != "是"))]})
    d_opp = c.post("/judge_draft", json=body_opp, headers=H).json()
    assert d_opp["detail"]["project"]["must_ask"]["answer"] == ans and d_opp["hard_rules"]["project:must_ask"] != ans
    assert [f[:3] for f in d_opp["hard_fails"] if f[1] == "must_ask"] == [["project", "must_ask", ans]] and not d_opp["passed"]
    assert any(p["qid"] == "must_ask" and p["now"] == ans for p in d_opp["plan"])
    # HTTP hard_rules 的布尔值按同一口径归一：false → 「否」，不会把答「否」判成硬伤
    d2 = c.post("/judge_draft", json=dict(body, hard_rules={"platform_health_v0.1:medical_authority": False, "feature_questions_v0_1:product_role": "未出现"}), headers=H).json()
    assert d2["hard_rules"]["platform_health_v0.1:medical_authority"] == "否" and d2["hard_rules"]["feature_questions_v0_1:product_role"] == "未出现"
    assert not any(f[1] == "medical_authority" and f[2] == "否" for f in d2["hard_fails"])
    # 形状错误是 422 不是 500；同名覆盖、两种项目题库同时给、一份题库都没有，都是 422
    assert c.post("/judge_draft", json=dict(body, hard_rules={"bad": "否"}), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(body, hard_rules={"a:b": 3}), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(body, judge_paras="sometimes"), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(body, brief={"hard_rules": [{"id": "x"}]}), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(body, brief={"hard_rules": [{"id": "intent_of_para", "ask": "?"}], "intents": [{"label": "a"}]}), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(body, project_bank={"questions": None}), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(body, project_bank={"questions": []}), headers=H).status_code == 422       # 与 brief 同时给
    assert c.post("/judge_draft", json=dict(body, project_bank_name="platform_health_v0.1"), headers=H).status_code == 422
    assert c.post("/judge_draft", json={"title": "t", "body": "b", "banks": [], "project": "TUGE"}, headers=H).status_code == 422
    d3 = c.post("/judge_draft", json={"title": "t", "body": "正文有二十个字以上才不会被当成太短的稿子来跳题。", "project": "TUGE", "banks": ["feature_questions_v0_1", "comment_reader_v0.4", "external_triage_v0.1"]}, headers=H).json()
    assert d3["ignored_banks"] == ["comment_reader_v0.4", "external_triage_v0.1"] and set(d3["detail"]) == {"feature_questions_v0_1"}
    # Codex 评审那七条：同名题库传两次不再 500；空项目题库 / 空 brief、跨层题号撞车、只有意图题没人感题库、
    # 指到不存在的题库或题号的 hard_rules、write=true 却没给自己的 subject_id，都是 422
    d4 = c.post("/judge_draft", json={"title": "t", "body": body["body"], "project": "TUGE", "banks": ["feature_questions_v0_1", "feature_questions_v0_1"]}, headers=H)
    assert d4.status_code == 200 and set(d4.json()["detail"]) == {"feature_questions_v0_1"}
    base = {"title": "t", "body": body["body"], "project": "TUGE", "banks": ["feature_questions_v0_1"]}
    assert c.post("/judge_draft", json=dict(base, banks=[], project_bank={"questions": []}), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(base, banks=[], brief={}), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(base, brief={"hard_rules": [{"id": "efficacy_promise", "ask": "?"}]}), headers=H).status_code == 422
    assert c.post("/judge_draft", json=dict(base, brief={"intents": [{"label": "a"}]}), headers=H).status_code == 422          # 只有意图题、没人感题库
    assert c.post("/judge_draft", json=dict(base, brief={"intents": [{"label": "a"}]}, banks=["feature_questions_v0_1", "human_feel_para_v0.1"]), headers=H).status_code == 200
    assert c.post("/judge_draft", json=dict(base, hard_rules={"platform_health_v0.1:efficacy_claim": "否"}), headers=H).status_code == 422   # 这次没加载平台层
    assert c.post("/judge_draft", json=dict(base, hard_rules={"feature_questions_v0_1:efficacy_cliam": "否"}), headers=H).status_code == 422  # 题号拼错
    d5 = c.post("/judge_draft", json=base, headers=H).json()
    assert set(d5["hard_rules"]) == {"feature_questions_v0_1:efficacy_promise"}                                                  # 默认硬约束只留加载了的层
    assert c.post("/judge_draft", json=dict(base, write=True), headers=H).status_code == 422                                   # subject_id 还是默认的 draft
    assert c.post("/judge_draft", json=dict(base, subject_id="  "), headers=H).status_code == 422


def test_repair_plan_uses_configured_want_for_choice_rules():
    """修改单的「要改成什么」用判这篇时配置的期望答案（choice 题可以是任一选项），定义取目标选项的定义。"""
    from judge import loop as L
    client = JevClient(mock=True)
    fq = B.load_bank(FQ, name="feature_questions_v0_1")
    draft = {"title": "游泳班教练劝我先调作息", "body": "上个月报了个游泳班。\n教练问我平时是不是熬夜。\n报名花了两千出头，有点心疼。\n你们是先调作息还是边学边调？"}
    ans = L.judge_draft(client, draft, fq=fq).profile["product_role"]
    want = next(lab for lab in fq.by_id()["product_role"].criteria if lab != ans)      # 取一个和答案不同的选项 → 必是硬伤
    dj = L.judge_draft(client, draft, fq=fq, hard_rules={("feature_questions_v0_1", "product_role"): want})
    assert dj.wants == {("feature_questions_v0_1", "product_role"): want} and [tuple(f[:3]) for f in dj.hard_fails] == [("feature_questions_v0_1", "product_role", ans)]
    plan = L.repair_plan(dj, {"feature_questions_v0_1": fq}, validated={"product_role"})
    assert plan[0]["want"] == want and plan[0]["definition"] == fq.by_id()["product_role"].criteria[want] and f"要改成「{want}」" in plan[0]["instruction"]
    # 没过闸二的 fq 题：硬伤照记，但修改单只给依据句，不给题干和定义（通用层的题不原样塞进生成端的 prompt）
    p0 = L.repair_plan(dj, {"feature_questions_v0_1": fq})[0]
    assert p0["definition"] == "" and fq.by_id()["product_role"].ask not in p0["instruction"] and "合规硬约束" in p0["instruction"]
    # 是非题：期望「否」答「是」→ 定义取「否」那一侧；没记录期望时才按是非翻转
    ph = B.load_bank(ROOT / "banks" / "platform_health_v0.1.yaml", name="platform_health_v0.1")
    dj2 = L.DraftJudgement(hard_fails=[("platform_health_v0.1", "fear_sell", "是", 0.9, None)], wants={("platform_health_v0.1", "fear_sell"): "否"})
    p2 = L.repair_plan(dj2, {"platform_health_v0.1": ph})[0]
    assert p2["want"] == "否" and p2["definition"] == ph.by_id()["fear_sell"].criteria["false"]
    p3 = L.repair_plan(L.DraftJudgement(hard_fails=[("platform_health_v0.1", "fear_sell", "是", 0.9, None)]), {"platform_health_v0.1": ph})[0]
    assert p3["want"] == "否"


# ── 外部语料：翻页会话、单条失败不中止、seen 只记有结局的 ──

def test_tikhub_pagination_carries_session():
    from judge import external as E
    prov = E.TikHubClient(budget=E.Budget(limit_usd=1.0), mock=True)
    _, raw1 = prov.search("戒烟", 1, "general", None)
    assert raw1["echo"]["search_id"] is None
    _, raw2 = prov.search("戒烟", 2, "general", None)
    assert raw2["echo"] == {"search_id": "sid-戒烟-general", "search_session_id": "ssid-戒烟-general", "page": 2}
    _, raw3 = prov.search("戒烟", 2, "popularity_descending", None)      # 另一种排序是另一个会话，首页还没搜过就不带
    assert raw3["echo"]["search_id"] is None


def test_tikhub_request_sends_own_user_agent(monkeypatch):
    # Cloudflare 按 UA 封 Python-urllib：漏了 UA，每个请求都是 403（Error 1010），一篇也抓不到
    from judge import external as E
    seen = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"{}"

    def fake_urlopen(req, timeout=None):
        seen["ua"] = req.get_header("User-agent")
        return Resp()

    monkeypatch.setattr(E.urllib.request, "urlopen", fake_urlopen)
    E.TikHubClient(api_key="k", budget=E.Budget(limit_usd=1.0))._get(E.SEARCH_PATH, {"keyword": "戒烟"})
    assert seen["ua"] and not seen["ua"].startswith("Python-urllib")


def test_tikhub_detail_text_from_nested_response():
    from judge import external as E
    body = "戒烟第20天。" + "白天还好，晚上饭后最难熬，" * 5
    raw = {"code": 200, "data": {"code": 0, "data": [{"note_list": [{"id": "n1", "title": "全文标题", "desc": body}],
                                                     "comment_list": [{"id": "c1", "content": "评论" * 200}]}]}}
    assert E._detail_text(raw, "n1") == ("全文标题", body)          # id 对得上的优先，不被更长的评论抢走
    assert E._detail_text({"code": 200, "data": {"message": "服务异常"}}, "n1") == ("", "")


def test_external_always_fetches_full_text_caps_requests_and_stops_on_failing_detail():
    # 10-08 首跑：摘要被截在 60 字、刚好够 min_body_chars 就不取全文，200 篇全拿半句话打标；取了全文的又一篇都没解析出来
    from judge import external as E
    import yaml
    cfg = yaml.safe_load((ROOT / "config" / "external_corpus.yaml").read_text(encoding="utf-8"))
    cfg["categories"] = cfg["categories"][:1]; cfg["pages_per_sort"] = 1; cfg["max_keep_per_category_per_run"] = 3
    cfg["min_body_chars"] = 10                                       # 摘要本身已经够长，也要取全文
    triage = B.load_bank(ROOT / "banks" / "external_triage_v0.1.yaml", name="external_triage_v0.1")
    fq = B.load_bank(FQ, name="feature_questions_v0_1")
    rep = E.run_once(cfg, E.TikHubClient(budget=E.Budget(limit_usd=5.0), mock=True), JevClient(mock=True), triage, fq, {"seen": {}, "monthly": {}})
    full = E.mock_detail({})["data"]["note"]["desc"]
    assert rep.judged == 3 and rep.fetched == rep.triaged_kept and all(n["body"] == full for n in rep.kept_notes)
    assert len(rep.detail_samples) == min(E.DETAIL_SAMPLES, rep.fetched)

    # 全文上限按请求数算：全文都太短也只取 cap 篇，不会一直付费取下去（plan() 的最坏花费按它算）
    rep_short = E.run_once(dict(cfg, min_body_chars=10_000), E.TikHubClient(budget=E.Budget(limit_usd=5.0), mock=True),
                           JevClient(mock=True), triage, fq, {"seen": {}, "monthly": {}})
    assert rep_short.fetched == rep_short.dropped_short == 3 and rep_short.judged == 0

    cfg10 = dict(cfg, max_keep_per_category_per_run=10)            # 上限高于 DETAIL_PROBE，才轮得到连续失败那道闸

    class Garbled(E.TikHubClient):                                   # 详情照样计费，但返回里没有正文
        def _get(self, path, params):
            if path == E.DETAIL_PATH:
                self.budget.charge(1)
                return {"code": 200, "data": {"message": "服务异常"}}
            return super()._get(path, params)

    class Down(E.TikHubClient):                                      # 前 ok_first 次详情正常，之后接口直接报错（401 / 5xx）
        ok_first = 0
        detail_calls = 0

        def _get(self, path, params):
            if path == E.DETAIL_PATH:
                self.detail_calls += 1
                if self.detail_calls > self.ok_first:
                    self.budget.charge(1)
                    raise RuntimeError("HTTP Error 503: Service Unavailable")
            return super()._get(path, params)

    for prov in (Garbled(budget=E.Budget(limit_usd=5.0), mock=True), Down(budget=E.Budget(limit_usd=5.0), mock=True)):
        st = {"seen": {}, "monthly": {}}
        rep2 = E.run_once(cfg10, prov, JevClient(mock=True), triage, fq, st)
        assert rep2.detail_failed == E.DETAIL_PROBE and rep2.fetched == 0 and rep2.judged == 0   # 连续 5 篇就停，不按篇白付费
        assert "取全文失败" in rep2.systemic_failure and rep2.stopped_reason
        assert not any(v["why"] != "triage_reject" for v in st["seen"].values())                   # 失败的不进 seen，下次还会看
    assert len(rep2.detail_samples) == 0                             # 请求层报错没有原始返回可留
    # 中途才断：已取到的照常入库，只告警、不算系统性故障
    mid = Down(budget=E.Budget(limit_usd=5.0), mock=True)
    mid.ok_first = 2                                                 # 先取到两篇全文，之后详情接口挂掉
    rep3 = E.run_once(cfg10, mid, JevClient(mock=True), triage, fq, {"seen": {}, "monthly": {}})
    assert rep3.fetched == 2 and rep3.judged == 2 and rep3.detail_failed == E.DETAIL_PROBE
    assert rep3.stopped_reason and rep3.systemic_failure == ""


def test_external_errors_and_seen_discipline():
    from judge import external as E
    import yaml
    cfg = yaml.safe_load((ROOT / "config" / "external_corpus.yaml").read_text(encoding="utf-8"))
    cfg["categories"] = cfg["categories"][:1]; cfg["pages_per_sort"] = 2; cfg["max_keep_per_category_per_run"] = 3
    triage = B.load_bank(ROOT / "banks" / "external_triage_v0.1.yaml", name="external_triage_v0.1")
    fq = B.load_bank(FQ, name="feature_questions_v0_1")

    class Flaky(E.TikHubClient):
        def search(self, keyword, page, sort_type, note_type):
            if keyword == cfg["categories"][0]["keywords"][0] and page == 1:     # 第一页就炸
                raise RuntimeError("HTTP 502 from provider")
            return super().search(keyword, page, sort_type, note_type)

    state = {"seen": {}, "monthly": {}}
    rep = E.run_once(cfg, Flaky(budget=E.Budget(limit_usd=5.0), mock=True), JevClient(mock=True), triage, fq, state)
    assert rep.stopped_reason == "" and len(rep.errors) == 2 and all("502" in e for _, e in rep.errors)   # 两种排序的第一页都炸，记两条错继续
    assert rep.searched >= 1 and rep.judged == 3 and rep.per_category[cfg["categories"][0]["name"]]["note"] == "本次上限已到"
    # seen 里只有有结局的：kept / triage_reject / short；到上限后没看的候选不在里面
    whys = {v["why"] for v in state["seen"].values()}
    assert whys <= {"kept", "triage_reject", "short"} and sum(v["kept"] for v in state["seen"].values()) == 3
    assert rep.candidates > len(state["seen"])
    # dry_run 不写 seen
    st2 = {"seen": {}, "monthly": {}}
    rep2 = E.run_once(cfg, E.TikHubClient(budget=E.Budget(limit_usd=5.0), mock=True), JevClient(mock=True), triage, fq, st2, dry_run=True)
    assert rep2.candidates > 0 and st2["seen"] == {} and rep2.judged == 0
    # 报告能渲染，带出错与分诊通过两列
    md = E.render_report(rep, cfg)
    assert "出错" in md and "分诊通过" in md
    # 单条笔记在取全文时报错：记进 errors、不进 seen（下次还会看）、账本里没有它的半截行；四个计数对得上
    class DetailFails(E.TikHubClient):
        failed = []

        def detail(self, note_id, note_type=""):
            if not self.failed:
                self.failed.append(note_id); raise RuntimeError("detail 502")
            return super().detail(note_id, note_type)

    st3 = {"seen": {}, "monthly": {}}
    prov3 = DetailFails(budget=E.Budget(limit_usd=5.0), mock=True)
    rep3 = E.run_once(cfg, prov3, JevClient(mock=True), triage, fq, st3)
    bad = prov3.failed[0]
    assert bad not in st3["seen"] and any(w == bad and "502" in e for w, e in rep3.errors)
    assert not any(r["subject_id"] == bad for r in rep3.rows)
    assert rep3.triaged_kept == rep3.judged + rep3.dropped_short
    assert len(st3["seen"]) == rep3.judged + rep3.dropped_short + sum(1 for v in st3["seen"].values() if v["why"] == "triage_reject")
    assert rep3.systemic_failure == ""
    # 系统性故障不能悄悄绿着：所有搜索都失败 / 所有笔记都失败 → systemic_failure（脚本据此让 job 红）
    class Dead(E.TikHubClient):
        def search(self, *a, **k):
            raise RuntimeError("HTTP 401 key expired")

    rep4 = E.run_once(cfg, Dead(budget=E.Budget(limit_usd=5.0), mock=True), JevClient(mock=True), triage, fq, {"seen": {}, "monthly": {}})
    assert rep4.searched == 0 and rep4.search_attempts > 0 and "搜索请求全部失败" in rep4.systemic_failure and "系统性故障" in E.render_report(rep4, cfg)

    class DeadJev:
        def call(self, body):
            from judge.jev_client import JevError
            raise JevError("Jev 503")

    st5 = {"seen": {}, "monthly": {}}
    rep5 = E.run_once(cfg, E.TikHubClient(budget=E.Budget(limit_usd=5.0), mock=True), DeadJev(), triage, fq, st5)
    assert rep5.processed > 0 and rep5.note_errors == rep5.processed and "全部失败" in rep5.systemic_failure and st5["seen"] == {}


def test_banks_lists_latest_version_only_unless_all(monkeypatch):
    """审计 C-09 (TV D-103): /banks 默认只列每个家族的最新版; 老版本文件留着 (账本里有它们的 sha), ?all=1 才列。"""
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.setenv("JUDGE_API_KEY", "k")
    from fastapi.testclient import TestClient
    from judge.api import app, latest_banks
    c = TestClient(app); H = {"X-Judge-Key": "k"}
    rows = c.get("/banks", headers=H).json()
    names = {x["name"] for x in rows}
    assert "comment_reader_v0.7" in names and not ({"comment_reader_v0.3", "comment_reader_v0.4", "comment_reader_v0.6"} & names)   # 12-07 D-192 切换后 v0.7 是最新
    assert "comment_thread_v0.4" in names and not ({"comment_thread_v0.2", "comment_thread_v0.3"} & names)
    assert "human_feel_para_v0.2" in names and "human_feel_para_v0.1" not in names
    assert "ssll_critic_v0.1" in names and "feature_questions_v0_1" in names      # 只有一版 / _v0_1 写法的照常列
    assert all(x["superseded"] is False for x in rows)
    assert next(x for x in rows if x["name"] == "comment_thread_v0.4")["supersedes"] == ["comment_thread_v0.2", "comment_thread_v0.3"]
    full = c.get("/banks", params={"all": 1}, headers=H).json()
    assert {"comment_reader_v0.3", "comment_reader_v0.4", "comment_thread_v0.2", "human_feel_para_v0.1"} <= {x["name"] for x in full}
    assert {x["name"] for x in full if x["superseded"]} == {x["name"] for x in full} - names
    assert latest_banks(["a_v0.1", "a_v0.10", "a_v0.2", "b", "c_v1_0"]) == {"a_v0.10": ["a_v0.1", "a_v0.2"], "b": [], "c_v1_0": []}



def test_writer_key_is_scoped_to_banks_and_non_writing_judge_draft(monkeypatch, policy_cfg):
    """审计 A-09 的另一半 (codex review on #7, P1): 发到写手机器的 key 不能换来 /judge (任意 subject / write=true / 带暗题的账本行)。
    写手 key 只够 /banks 和 /judge_draft, 后者 write 一律 403、ledger_rows 一律 None; 管理 key 一切照旧。"""
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.setenv("JUDGE_API_KEY", "k-admin"); monkeypatch.setenv("JUDGE_WRITER_API_KEYS", "w1, w2")
    from fastapi.testclient import TestClient
    from judge.api import app
    c = TestClient(app); W = {"X-Judge-Key": "w2"}; A = {"X-Judge-Key": "k-admin"}
    assert c.get("/health").json()["auth"] == {"mode": "key", "required": True, "writer_keys": 2}
    assert c.get("/banks", headers=W).status_code == 200
    assert c.get("/banks", headers={"X-Judge-Key": "w3"}).status_code == 401
    body = {"bank": "feature_questions_v0_1", "run_tag": "shadow-t", "subjects": [
        {"subject_type": "note", "subject_id": "n1", "raw_content": "标题：测试标题？\n正文：昨天在药店买了一盒东西，嚼了几口辣嗓子，有点想戒了。大家怎么看？"}]}
    assert c.post("/judge", json=body, headers=W).status_code == 403, "写手 key 够不着 /judge"
    assert c.post("/judge", json=body, headers=A).status_code == 200
    draft = {"title": "t", "body": "上个月报了个游泳班，第一段讲事。\n第二段讲感受，挺累的但开心。\n大家怎么看，是先调作息还是边学边调？",
             "project": "TUGE", "subject_id": "v1", "return_rows": True}
    r = c.post("/judge_draft", json={**draft, "write": True}, headers=W)
    assert r.status_code == 403 and "write" in r.json()["detail"], r.text
    r = c.post("/judge_draft", json=draft, headers=W)
    assert r.status_code == 200 and r.json()["ledger_rows"] is None and "plan" in r.json(), r.text
    r = c.post("/judge_draft", json=draft, headers=A)
    assert r.status_code == 200 and isinstance(r.json()["ledger_rows"], list), r.text


def test_run_gold_fmt_writes_invalid_answers_instead_of_crashing():
    """Codex on #36: 概率越界的答案现在 p 是 None, 报告的格式化不能在这儿崩。"""
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location(
        "run_gold_for_fmt", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "run_gold.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.fmt({"answer": "是", "p": 0.91, "ambiguous": False}) == "是 0.91"
    assert mod.fmt({"answer": "否", "p": 0.55, "ambiguous": True}).endswith("⚠歧义")
    out = mod.fmt({"answer": None, "p": None, "ambiguous": False, "invalid": "out_of_vocab"})
    assert out.startswith("无效") and "out_of_vocab" in out
    assert mod.fmt({"answer": None, "p": None}).startswith("无效")
