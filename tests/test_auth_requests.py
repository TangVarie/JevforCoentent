# -*- coding: utf-8 -*-
"""/health 按角色数请求（S-21 ②）：只有角色名和个数，每个要鉴权的请求记一次，/health 自己不算。全合成 key，不联网。"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from judge import api as A  # noqa: E402

ADMIN, W1, W2 = "k-admin-zq81", "w-first-zq82", "w-second-zq83"
ZERO = dict.fromkeys(A.AUTH_COUNTER_KEYS, 0)


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.setenv("JUDGE_API_KEY", ADMIN)
    monkeypatch.setenv("JUDGE_WRITER_API_KEYS", f"{W1}, {W2}"); monkeypatch.delenv("JUDGE_ALLOW_ANONYMOUS", raising=False)
    A._reset_auth_counts_for_tests()
    yield TestClient(A.app)
    A._reset_auth_counts_for_tests()


def _counts(c) -> dict:
    out = c.get("/health").json()["auth_requests"]
    return {k: v for k, v in out.items() if k != "since"}


def test_health_counts_requests_per_role(keyed, policy_cfg):
    c = keyed
    assert c.get("/banks", headers={"X-Judge-Key": W2}).status_code == 200
    assert c.get("/banks", headers={"X-Judge-Key": ADMIN}).status_code == 200
    assert c.get("/banks", headers={"X-Judge-Key": "not-a-key"}).status_code == 401
    assert c.get("/banks").status_code == 401
    body = {"bank": "feature_questions_v0_1", "subjects": [
        {"subject_type": "note", "subject_id": "n1", "raw_content": "标题：测试标题？\n正文：昨天在药店买了一盒东西，嚼了几口辣嗓子，有点想戒了。"}]}
    assert c.post("/judge", json=body, headers={"X-Judge-Key": W1}).status_code == 403
    draft = {"title": "t", "body": "上个月报了个游泳班，第一段讲事。\n第二段讲感受，挺累的但开心。\n大家怎么看？", "project": "TUGE", "subject_id": "v1"}
    assert c.post("/judge_draft", json=draft, headers={"X-Judge-Key": ADMIN}).status_code == 200
    assert _counts(c) == {"admin": 2, "writer": 2, "writer_denied": 1, "anonymous": 0, "rejected": 2, "unconfigured": 0}
    health = c.get("/health").json()
    assert health["auth"] == {"mode": "key", "required": True, "writer_keys": 2}       # auth 那一块不变（老测试按相等比）


def test_auth_counted_once_per_request(keyed):
    """/judge 和 /compile_rules 走 require_key（里面调一次 require_any_key）：一个请求只 +1。body 不对的 422 也照记（问的是 key 有没有人用）。"""
    c = keyed
    H = {"X-Judge-Key": ADMIN}
    assert c.post("/judge", json={"bank": "feature_questions_v0_1", "subjects": []}, headers=H).status_code == 422
    assert _counts(c) == {**ZERO, "admin": 1}
    assert c.post("/compile_rules", json={}, headers=H).status_code == 422
    assert _counts(c) == {**ZERO, "admin": 2}
    assert c.post("/compile_rules", json={}, headers={"X-Judge-Key": W1}).status_code == 403
    assert _counts(c) == {**ZERO, "admin": 2, "writer": 1, "writer_denied": 1}


def test_health_itself_not_counted(keyed):
    c = keyed
    for _ in range(5):
        assert c.get("/health").status_code == 200
    assert _counts(c) == ZERO


def test_unconfigured_and_anonymous_counted_separately(monkeypatch):
    monkeypatch.setenv("JUDGE_MOCK", "1"); monkeypatch.delenv("JUDGE_API_KEY", raising=False); monkeypatch.delenv("JUDGE_ALLOW_ANONYMOUS", raising=False)
    A._reset_auth_counts_for_tests()
    c = TestClient(A.app)
    assert c.get("/banks").status_code == 503
    assert _counts(c) == {**ZERO, "unconfigured": 1}
    monkeypatch.setenv("JUDGE_ALLOW_ANONYMOUS", "1")
    A._reset_auth_counts_for_tests()
    assert c.get("/banks").status_code == 200
    assert _counts(c) == {**ZERO, "anonymous": 1}, "匿名放行按 admin 走，但不算进 admin"
    A._reset_auth_counts_for_tests()


def test_auth_requests_has_no_key_material(keyed):
    c = keyed
    for k in (ADMIN, W1, W2, "not-a-key"):
        c.get("/banks", headers={"X-Judge-Key": k})
    out = c.get("/health").json()
    assert set(out["auth_requests"]) == {"since", *A.AUTH_COUNTER_KEYS}
    assert all(isinstance(v, int) for k, v in out["auth_requests"].items() if k != "since")
    text = json.dumps(out, ensure_ascii=False)
    for k in (ADMIN, W1, W2, "not-a-key"):
        assert k not in text
        h = hashlib.sha256(k.encode("utf-8")).hexdigest()
        assert all(h[i:i + 8] not in text for i in range(0, 57)), "key 的 hash 片段也不许出现"


def test_auth_logs_first_writer_once_and_summary_on_shutdown(keyed, caplog):
    caplog.set_level(logging.INFO, logger="judge.auth")
    with TestClient(A.app) as c:
        A._reset_auth_counts_for_tests()
        caplog.clear()
        assert c.get("/banks", headers={"X-Judge-Key": W1}).status_code == 200
        assert c.get("/banks", headers={"X-Judge-Key": W2}).status_code == 200
        first = [r for r in caplog.records if r.name == "judge.auth" and "writer-role key used" in r.getMessage()]
        assert len(first) == 1 and A.auth_requests()["since"] in first[0].getMessage()
        assert W1 not in first[0].getMessage() and W2 not in first[0].getMessage()
    summary = [r for r in caplog.records if r.name == "judge.auth" and r.getMessage().startswith("auth summary: ")]
    assert len(summary) == 1
    logged = json.loads(summary[0].getMessage()[len("auth summary: "):])
    assert logged == A.auth_requests() and logged["writer"] == 2


def test_since_is_tz_aware_utc_and_not_in_future():
    since = A.auth_requests()["since"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", since)
    t = datetime.fromisoformat(since)
    assert t.tzinfo is not None and t.utcoffset() == timedelta(0)
    assert t <= datetime.now(timezone.utc)
