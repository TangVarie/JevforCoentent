# -*- coding: utf-8 -*-
"""S-18 探针（2026-12-08）：首页有笔记、却没找到 search_id / search_session_id 时，留一份【键名骨架】进产物，报告里写一行计数。

12-07 那趟 33 个第 2 页里 32 个因「首页没有返回会话」跳过，首页都是满的 20 条。官方文档没说这两个值在返回的哪一层，
所以下一趟正常的定时跑顺手把那份返回的骨架留下来（不多花一次调用）。骨架只有键名和值的类型 / 长度：
不留关键词、正文、昵称、id，也不把 id 当键名的映射带出来（报告会打进公开的 Actions 日志，产物也在公开库里）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from judge import banks as B  # noqa: E402
from judge import external as E  # noqa: E402
from judge.jev_client import JevClient  # noqa: E402

FQ = ROOT / "banks" / "vendor" / "feature_questions_v0_1.yaml"
SECRET_TEXT = "只在正文里出现的一句话"
ID_KEY = "5f3a9c0e7b2d4a1c9e8f7a6b"
HEX_ID_KEY = "af3a9c0e7b2d4a1c9e8f7a6b"     # 字母开头的十六进制 id：能过字段名的正则，也要换占位（Codex on #53）
MIXED_ID_KEY = "aBc12De34Fg56"              # 大小写混着的编号


def _banks():
    return (B.load_bank(ROOT / "banks" / "external_triage_v0.1.yaml", name="external_triage_v0.1"),
            B.load_bank(FQ, name="feature_questions_v0_1"))


def _cfg() -> dict:
    cfg = yaml.safe_load((ROOT / "config" / "external_corpus.yaml").read_text(encoding="utf-8"))
    cfg["categories"] = cfg["categories"][:1]
    assert int(cfg["pages_per_sort"]) >= 2
    return cfg


def _no_session_page(params):
    """首页 20 条、认得出笔记，但没有 search_id / search_session_id（12-07 看到的情形）；外加一个拿 id 当键名的映射。"""
    raw = E.mock_search(params)
    data = raw["data"]
    data.pop("search_id"); data.pop("search_session_id")
    raw.pop("echo")
    data["items"][0]["desc"] = SECRET_TEXT
    data["user_map"] = {ID_KEY: {"nickname": "某个昵称"}, "中文键": 1, HEX_ID_KEY: 2, MIXED_ID_KEY: 3}
    data["searchRequestId"] = "abc123"
    return raw


def _provider(payload_for):
    class P(E.TikHubClient):
        def _get(self, path, params):
            if path == E.SEARCH_PATH:
                self.budget.charge(1)
                return json.loads(json.dumps(payload_for(params)))
            return super()._get(path, params)
    return P(budget=E.Budget(limit_usd=6.0), mock=True)


def test_no_session_first_page_leaves_one_key_skeleton_and_a_count_line():
    triage, fq = _banks()
    cfg = _cfg()
    prov = _provider(_no_session_page)
    rep = E.run_once(cfg, prov, JevClient(mock=True), triage, fq, {"seen": {}, "monthly": {}})
    n_pairs = len(cfg["categories"][0]["keywords"]) * len(cfg["sorts"])
    assert rep.session_stats["first_pages"] >= 1 and rep.session_stats["found"] == 0 and rep.session_stats["found_at"] == ""
    assert rep.session_stats["first_pages"] <= n_pairs
    assert len(rep.session_probes) == E.SESSION_PROBES == 1
    probe = rep.session_probes[0]
    assert set(probe) == {"page", "sort_type", "notes", "skeleton"} and probe["page"] == 1 and probe["notes"] == 20
    sk = probe["skeleton"]
    assert sk["data"]["items"]["list"] == 20 and sk["data"]["items"]["first"]["desc"].startswith("str(")
    assert sk["data"]["searchRequestId"] == "str(6)", "驼峰的会话字段名要看得见：下一步就是照它改 _find_session"
    assert set(sk["data"]["user_map"]) == {"<键>"}, "拿 id / 中文当键名的映射只留占位"
    dumped = json.dumps(rep.session_probes, ensure_ascii=False)
    for leak in (SECRET_TEXT, ID_KEY, HEX_ID_KEY, MIXED_ID_KEY, "某个昵称", "中文键", "abc123", cfg["categories"][0]["keywords"][0]):
        assert leak not in dumped
    report = E.render_report(rep, cfg)
    assert f"有笔记的首页 {rep.session_stats['first_pages']} 次，其中拿到 search_id / search_session_id 0 次" in report
    assert "session_probes" in report and SECRET_TEXT not in report
    assert any("跳过翻页" in str(e) for _, e in rep.errors), "没会话照旧不付费翻第 2 页"


def test_healthy_run_counts_where_the_session_was_found_and_keeps_no_probe():
    triage, fq = _banks()
    rep = E.run_once(_cfg(), E.TikHubClient(budget=E.Budget(limit_usd=6.0), mock=True), JevClient(mock=True), triage, fq,
                     {"seen": {}, "monthly": {}})
    st = rep.session_stats
    assert st["first_pages"] >= 1 and st["found"] == st["first_pages"] and st["found_at"] == "data"
    assert rep.session_probes == []
    assert f"其中拿到 search_id / search_session_id {st['found']} 次（在 data 那一层）。" in E.render_report(rep, _cfg())


PAIR = {"search_id": "s", "search_session_id": "t"}


def test_skeleton_and_path_helpers():
    raw = {"code": 200, "data": {"data": {"items": [], "search_id": "s"}}, "x": [{"y": None, "z": True, "n": 3}]}
    # 只拿到半对（两个键缺一个）当没找到：第 2 页带着不全的参数发出去必然失败；_session_path 也不把半对报成「找到了」
    assert E._find_session(raw) == {} and E._session_path(raw) == "" and E._half_session(raw)
    assert E._find_session({"search_session_id": "s"}) == {} and E._session_path({"search_session_id": "s"}) == ""
    assert E._session_path({"data": {"items": [{"a": 1}, {"search_id": "s"}]}}) == ""
    # 信封层只有 search_id、笔记条目里恰好有 search_session_id：分在两层，不拼成一对，也不拿条目里那一个
    split = {"data": {"search_id": "s", "items": [{"search_session_id": "t"}]}}
    assert E._find_session(split) == {} and E._session_path(split) == "" and E._half_session(split)
    assert E._session_path({"search_id": ""}) == "" and E._find_session({"search_id": ""}) == {}
    assert not E._half_session({"search_id": ""}) and not E._half_session({"data": {"items": [{"a": 1}]}})
    # 嵌套层两键齐：照常找到、报那一层（信封外更深的一层走递归兜底）
    assert E._find_session({"code": 200, "data": {"data": {"items": [], **PAIR}}}) == PAIR
    assert E._session_path({"code": 200, "data": {"data": {"items": [], **PAIR}}}) == "data.data"
    deep = {"data": {"items": [{"a": 1}, dict(PAIR)]}}
    assert E._find_session(deep) == PAIR and E._session_path(deep) == "data.items[1]" and not E._half_session(deep)
    assert E._find_session({"data": {"result": {"inner": dict(PAIR)}}}) == PAIR
    # 会话挂在拿 id 当键名的映射下面：路径里那一段也换占位，不把 id 带进报告（Codex on #53）
    for idk in (HEX_ID_KEY, ID_KEY, MIXED_ID_KEY, "中文键"):
        nested = {"data": {idk: dict(PAIR)}}
        assert E._find_session(nested) == PAIR
        assert E._session_path(nested) == "data.<键>"
        assert E._session_path({idk: dict(PAIR)}) == "<键>"
        assert E._find_session({"data": {idk: {"search_id": "s"}}}) == {}
    for k in ("search_id", "searchSessionId", "items", "note_card", "image_list_v2", "x"):
        assert E._probe_key_name(k) == k
    for k in (HEX_ID_KEY, ID_KEY, MIXED_ID_KEY, "deadbeef", "user_123", "中文", "a-b", "x" * 42, 7):
        assert E._probe_key_name(k) == "<键>"
    sk = E._key_skeleton(raw)
    assert sk == {"code": "int", "data": {"data": {"items": {"list": 0}, "search_id": "str(1)"}},
                  "x": {"list": 1, "first": {"y": "NoneType", "z": "bool", "n": "int"}}}


def test_half_pair_first_page_is_not_a_session_and_is_counted_separately():
    """首页只给了 search_id、没给 search_session_id（S-18 12-07 那 1 个第 2 页 HTTP 400 的形态）：当没拿到会话、不付费翻第 2 页，
    session_stats 另记 half_pair，报告里写出来，和「一个都没有」分开。"""
    triage, fq = _banks()
    cfg = _cfg()
    sent: list = []

    def half(params):
        sent.append(dict(params))
        raw = _no_session_page(params)
        raw["data"]["search_id"] = "half-only"
        return raw

    prov = _provider(half)
    rep = E.run_once(cfg, prov, JevClient(mock=True), triage, fq, {"seen": {}, "monthly": {}})
    st = rep.session_stats
    assert st["first_pages"] >= 1 and st["found"] == 0 and st["found_at"] == "" and st["half_pair"] == st["first_pages"]
    assert all(p["page"] == 1 for p in sent), "半对不算会话：第 2 页一次都不发"
    assert any("跳过翻页" in str(e) for _, e in rep.errors)
    report = E.render_report(rep, cfg)
    assert f"没拿到的里面 {st['half_pair']} 次只找到半对" in report and "half-only" not in report


def test_app_v2_pair_roundtrips_without_reusing_an_old_cursor():
    calls = []

    def answer(params):
        calls.append(dict(params))
        payload = _no_session_page(params)
        if len(calls) == 1:
            payload["data"].update(searchId="cursor-test", sessionId="sid-test")
        return payload

    client = _provider(answer)
    client.search("coffee", 1, "general", None)
    assert client.session_stats["found_at"] == "data"
    client.search("coffee", 2, "general", None)
    assert calls[1]["search_id"] == "cursor-test"
    assert calls[1]["search_session_id"] == "sid-test"
    assert "sessionId" not in calls[1]
    client.search("coffee", 1, "general", None)
    assert not client.has_session("coffee", "general")
    assert E._find_session({"data": {"searchId": "x", "items": [{"sessionId": "y"}]}}) == {}
    assert E._find_session({"data": {"searchId": "x", "sessionId": True}}) == {}
    assert E._masked({"sessionId": "sid-test", "searchId": "cursor-test"}) == {
        "sessionId": "***", "searchId": "***"}
