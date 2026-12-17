# -*- coding: utf-8 -*-
"""Jev 客户端的两种「半截返回」：读到一半连接断了（http.client.IncompleteRead）要和超时一样退避重试；
返回体不是合法 UTF-8 要变成 JevError（/judge_draft 回 502，不是裸 500）。全合成，不联网：urllib.request.urlopen 换成假的。"""
from __future__ import annotations

import http.client
import json
import urllib.request

import pytest

from judge import jev_client as J
from judge.jev_client import JevClient, JevError, mock_response

BODY = {"state": {"正文": "合成测试正文"}, "model": "jev-test",
        "questions": {"q1": {"type": "noul", "criteria": "合成题"}}}


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        if isinstance(self._payload, BaseException):
            raise self._payload
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _install(monkeypatch, answers: list) -> list:
    """第 n 次请求回 answers[n]（超出就一直用最后一个）：bytes = 返回体，异常 = read() 时抛。返回收到的请求体列表。"""
    seen: list = []

    def urlopen(req, timeout=None):
        body = json.loads(req.data)
        seen.append(body)
        a = answers[min(len(seen), len(answers)) - 1]
        return _Resp(a(body) if callable(a) else a)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(J.time, "sleep", lambda s: None)
    return seen


def _ok(body):
    return json.dumps(mock_response(body), ensure_ascii=False).encode("utf-8")


def _cut():
    return http.client.IncompleteRead(b'{"answers": {', 200)


def test_incomplete_read_is_retried_like_a_timeout(monkeypatch):
    seen = _install(monkeypatch, [_cut(), _ok])
    out = JevClient(api_key="synth-jev-key", retries=1).call(BODY)
    assert out == mock_response(BODY) and len(seen) == 2, "读到一半断了：退避重试一次就拿到了"


def test_incomplete_read_on_every_attempt_becomes_jev_error(monkeypatch):
    seen = _install(monkeypatch, [_cut()])
    with pytest.raises(JevError) as ei:
        JevClient(api_key="synth-jev-key", retries=1).call(BODY)
    assert len(seen) == 2 and "连不上 Jev" in str(ei.value)
    assert '{"answers"' not in str(ei.value), "半截返回体不进错误信息"


def test_invalid_utf8_body_is_a_jev_error_without_retry(monkeypatch):
    seen = _install(monkeypatch, [b"\xff\xfe\x00{not utf-8"])
    with pytest.raises(JevError, match="不是 JSON"):
        JevClient(api_key="synth-jev-key", retries=1).call(BODY)
    assert len(seen) == 1, "返回体坏了重发也一样坏：不重试，和不是 JSON 同一个口径"


@pytest.mark.parametrize("answer", [b"\xff\xfe\x00{not utf-8", _cut()], ids=["bad_utf8", "incomplete_read"])
def test_judge_draft_returns_502_not_500(monkeypatch, policy_cfg, answer):
    from fastapi.testclient import TestClient
    from judge import api as A
    monkeypatch.delenv("JUDGE_MOCK", raising=False)
    monkeypatch.delenv("JUDGE_ALLOW_ANONYMOUS", raising=False)
    monkeypatch.setenv("JUDGE_API_KEY", "synth-admin-key")
    monkeypatch.setenv("TYPESAFE_API_KEY", "synth-jev-key")
    monkeypatch.setenv("JEV_RETRIES", "1")
    _install(monkeypatch, [answer])
    c = TestClient(A.app)
    r = c.post("/judge_draft", headers={"X-Judge-Key": "synth-admin-key"},
               json={"title": "合成标题", "body": "合成测试正文，完全虚构。" * 20, "project": "TUGE"})
    assert r.status_code == 502, r.text
    assert r.json()["detail"].startswith("Jev 调用失败")
