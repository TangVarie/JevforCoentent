"""Read-only candidate comment endpoints; policy/auth stay at the HTTP boundary."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace
import hashlib
import hmac
import itertools
import json
import math
import os
import threading
import time
from typing import Callable, Iterable, Literal, Optional
import weakref

from fastapi import Depends, Header, HTTPException
from pydantic import BaseModel, Field

from . import comments as C
from .banks import Bank, build_questions, interpret
from .core import JudgeResult, judge_state
from .jev_client import JevClient, JevError

# 2026-10-16 owner 验收 D-112（truth-vault DECISIONS）：写手评论工具用 C4 题库原样（digest a0c04acf…）。
# 通过与否只看四道门槛题（speech_act / names_brand / echoes_post / detail_level）及门槛漏答/歧义复核；
# 2026-11-03：默认自然点名、无整组点名配额；亲历/推荐分类不再自动送复核，事实依据由调用方核实。
# register / reader_value / arranged 只给提示。运营侧整套（comment_intent、is_scripted）没有验收过，同样只提示
# （测试钉住：运营侧题库的每道题都在这里，新加的运营题不会悄悄变成门槛）。
# 2026-12-07 owner 同意 D-192 的切换（truth-vault DECISIONS D-199 第 2 条）：改用 comment_reader_v0.7，题目和 bank_version
# 与 v0.6 一字不差，只把模型从 jev-1.13.0 换成 jev-1.14.0（digest 297646db…）。v0.6 原样留着，D-112 的合同和评测仍绑它。
READER_BANK = "comment_reader_v0.7"
ADVISORY = frozenset({"register", "reader_value", "arranged", "comment_intent", "is_scripted"})
# 整组评论区题库 comment_thread_v0.4 不在 D-112 范围、没验收过：四道模型题同样只提示（不判不过、歧义或漏答不送复核）。
# 仍然判定的只有显式配置的点名条数上限（named_count）和每条评论自己的门槛题 / 复核。测试钉住整组题库的每道题都在这里。
THREAD_ADVISORY = frozenset({"praise_share", "same_template", "has_friction", "thread_arranged"})

# 短时进程内同权限单条评论成功原答缓存（禁用 30 天全局句级结论缓存；整组配比/重复/槽位/门槛每轮重算）。
DEFAULT_COMMENT_REUSE_TTL_SEC = 300.0
MAX_COMMENT_REUSE_TTL_SEC = 900.0
DEFAULT_COMMENT_REUSE_MAX_ENTRIES = 1024

_STUB_LOCK = threading.Lock()
_STUB_COUNTER = itertools.count(1)
_STUB_WEAK_IDS: "weakref.WeakKeyDictionary[object, int]" = weakref.WeakKeyDictionary()


def _sanitize_raw_reply(resp: object, asked: Iterable[str]) -> Optional[dict]:
    """只保留闭集题号与数值概率/用量，绝不把原帖、评论原文或上游回显字段放进进程缓存。"""
    if not isinstance(resp, dict) or resp.get("error") or resp.get("degraded"):
        return None
    answers = resp.get("answers")
    if not isinstance(answers, dict):
        return None
    asked_list = list(asked)
    if not asked_list:
        return None
    clean_answers: dict[str, dict] = {}
    for qid in asked_list:
        a = answers.get(qid)
        if not isinstance(a, dict):
            return None
        entry: dict = {}
        if isinstance(a.get("type"), str):
            entry["type"] = a["type"]
        if "noul" in a:
            v = a["noul"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                return None
            entry["noul"] = float(v)
        if "choice" in a and a["choice"] is not None:
            if not isinstance(a["choice"], str):
                return None
            entry["choice"] = a["choice"]
        if "confidence" in a and a["confidence"] is not None:
            c = a["confidence"]
            if isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(float(c)):
                return None
            entry["confidence"] = float(c)
        if "probabilities" in a and a["probabilities"] is not None:
            if not isinstance(a["probabilities"], dict):
                return None
            probs: dict[str, float] = {}
            for k, pv in a["probabilities"].items():
                if not isinstance(k, str) or isinstance(pv, bool) or not isinstance(pv, (int, float)) or not math.isfinite(float(pv)):
                    return None
                probs[k] = float(pv)
            entry["probabilities"] = probs
        clean_answers[str(qid)] = entry
    clean_usage: dict[str, int | float] = {}
    raw_usage = resp.get("usage")
    if raw_usage is not None:
        if not isinstance(raw_usage, dict):
            return None
        for uk, uv in raw_usage.items():
            if isinstance(uk, str) and isinstance(uv, (int, float)) and not isinstance(uv, bool) and math.isfinite(float(uv)):
                clean_usage[uk] = uv
    out: dict = {"answers": clean_answers, "usage": clean_usage}
    if isinstance(resp.get("model"), str):
        out["model"] = resp["model"]
    return out


def _clone_raw_reply(saved: dict) -> dict:
    answers_copy: dict[str, dict] = {}
    for qid, a in saved["answers"].items():
        ac = dict(a)
        if "probabilities" in ac:
            ac["probabilities"] = dict(ac["probabilities"])
        answers_copy[qid] = ac
    out: dict = {"answers": answers_copy, "usage": dict(saved.get("usage") or {})}
    if "model" in saved:
        out["model"] = saved["model"]
    return out


def _is_fully_judged(asked: Iterable[str], items: dict) -> bool:
    asked_list = list(asked)
    return bool(asked_list) and all(
        qid in items and items[qid].get("answer") is not None and not items[qid].get("invalid_reason")
        for qid in asked_list
    )


def _stub_sequence_id(client: object) -> Optional[int]:
    with _STUB_LOCK:
        seq = getattr(client, "_jev_comment_cache_stub_id", None)
        if isinstance(seq, int):
            return seq
        try:
            seq = _STUB_WEAK_IDS.get(client)
        except TypeError:
            seq = None
        if isinstance(seq, int):
            return seq
        seq = next(_STUB_COUNTER)
        try:
            setattr(client, "_jev_comment_cache_stub_id", seq)
            return seq
        except (AttributeError, TypeError):
            pass
        try:
            _STUB_WEAK_IDS[client] = seq
            return seq
        except TypeError:
            return None


class CommentReplyCache:
    """进程内短时有界 LRU：仅在已验证鉴权主体内按完整输入 SHA-256 精确匹配复用单条评论成功原答。"""

    def __init__(
        self,
        *,
        ttl_sec: float = DEFAULT_COMMENT_REUSE_TTL_SEC,
        max_entries: int = DEFAULT_COMMENT_REUSE_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ):
        ttl = float(ttl_sec)
        if math.isnan(ttl) or ttl > MAX_COMMENT_REUSE_TTL_SEC:
            raise ValueError(
                f"单条评论原答缓存 TTL 不能超过 {MAX_COMMENT_REUSE_TTL_SEC:g} 秒（禁用 30 天全局结论缓存）"
            )
        self.ttl_sec = max(0.0, ttl)
        self.max_entries = max(0, int(max_entries))
        self._clock = clock
        self._secret = os.urandom(32)
        self._lock = threading.Lock()
        self._store: "OrderedDict[bytes, tuple[float, dict]]" = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._stores = 0
        self._evictions = 0
        self._expired = 0
        self._skipped_unauthenticated = 0
        self._skipped_degraded = 0

    def derive_auth_scope(self, role: str, raw_key: str) -> Optional[str]:
        if role not in ("admin", "writer") or not isinstance(raw_key, str) or not raw_key:
            return None
        msg = f"{role}\0{raw_key}".encode("utf-8")
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def _upstream_fingerprint(self, client: object) -> Optional[list]:
        if isinstance(client, JevClient):
            inst_call = client.__dict__.get("call")
            if inst_call is not None:
                seq = _stub_sequence_id(client)
                return ["jev_instance_override", seq, id(inst_call)] if seq is not None else None
            cls_call = getattr(type(client), "call", None)
            key_tag = hmac.new(self._secret, (client.api_key or "").encode("utf-8"), hashlib.sha256).hexdigest()
            extra_hooks = [
                [k, id(v)]
                for k, v in sorted(client.__dict__.items())
                if k not in ("mock", "api_key", "base_url", "timeout", "retries") and callable(v)
            ]
            return ["jev_client", id(type(client)), id(cls_call), bool(client.mock), str(client.base_url), key_tag, extra_hooks]
        seq = _stub_sequence_id(client)
        return ["stub_client", seq] if seq is not None else None

    def build_bank_prefix(
        self,
        *,
        auth_scope: Optional[str],
        upstream_fp: Optional[list],
        endpoint: str,
        policy_dict: dict,
        post_meta: dict,
        bank: Bank,
        questions: dict,
    ) -> Optional[str]:
        if not isinstance(auth_scope, str) or not auth_scope or upstream_fp is None:
            return None
        questions_wire_sha256 = hashlib.sha256(
            json.dumps(questions, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        prefix_payload = {
            "v": 1,
            "auth_scope": auth_scope,
            "upstream": upstream_fp,
            "endpoint": endpoint,
            "policy": policy_dict,
            "post": post_meta,
            "bank": {
                "name": bank.name,
                "version": bank.version,
                "sha256": bank.sha256,
                "model": bank.model,
                "fmt": bank.fmt,
                "ambiguity": bank.ambiguity,
            },
            "questions_wire_sha256": questions_wire_sha256,
        }
        encoded = json.dumps(prefix_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def prepare_request_banks(
        self,
        *,
        auth_scope: Optional[str],
        client: object,
        endpoint: str,
        policy_dict: dict,
        post_meta: dict,
        fill: Optional[dict],
        banks: Iterable[Bank],
    ) -> dict[int, tuple[dict, Optional[str]]]:
        verified = auth_scope if isinstance(auth_scope, str) and auth_scope else None
        enabled = verified is not None and self.ttl_sec > 0.0 and self.max_entries > 0
        upstream_fp = self._upstream_fingerprint(client) if enabled else None
        prepared: dict[int, tuple[dict, Optional[str]]] = {}
        for bank in banks:
            questions = build_questions(bank, None, fill=fill)
            prefix = (
                self.build_bank_prefix(
                    auth_scope=verified,
                    upstream_fp=upstream_fp,
                    endpoint=endpoint,
                    policy_dict=policy_dict,
                    post_meta=post_meta,
                    bank=bank,
                    questions=questions,
                )
                if enabled and upstream_fp is not None
                else None
            )
            prepared[id(bank)] = (questions, prefix)
        return prepared

    @staticmethod
    def _leaf_digest(bank_prefix_sha256: str, order: int | str, comment_meta: dict, state: dict) -> bytes:
        # state 按原插入顺序序列化进叶子摘要，保留字段顺序与全部上下文差异。
        leaf = json.dumps(
            [bank_prefix_sha256, order, [comment_meta.get("role"), comment_meta.get("account"),
                                         comment_meta.get("reply_to_text"), comment_meta.get("reply_to_slot")], state],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(leaf).digest()

    def build_key(
        self,
        *,
        auth_scope: Optional[str],
        client: object,
        endpoint: str,
        order: int | str,
        policy_dict: dict,
        post_meta: dict,
        comment_meta: dict,
        bank: Bank,
        body: dict,
    ) -> Optional[bytes]:
        if not isinstance(auth_scope, str) or not auth_scope:
            return None
        upstream_fp = self._upstream_fingerprint(client)
        if upstream_fp is None:
            return None
        if body.get("model") != bank.model or not isinstance(body.get("questions"), dict) or not isinstance(body.get("state"), dict):
            return None
        prefix = self.build_bank_prefix(
            auth_scope=auth_scope,
            upstream_fp=upstream_fp,
            endpoint=endpoint,
            policy_dict=policy_dict,
            post_meta=post_meta,
            bank=bank,
            questions=body["questions"],
        )
        if prefix is None:
            return None
        return self._leaf_digest(prefix, order, comment_meta, body["state"])

    def get(self, digest: bytes) -> Optional[dict]:
        if self.ttl_sec <= 0.0 or self.max_entries <= 0:
            return None
        now = self._clock()
        with self._lock:
            entry = self._store.get(digest)
            if entry is None:
                self._misses += 1
                return None
            expires_at, saved = entry
            if now >= expires_at:
                del self._store[digest]
                self._expired += 1
                self._misses += 1
                return None
            self._store.move_to_end(digest)
            self._hits += 1
            return _clone_raw_reply(saved)

    def put(self, digest: bytes, clean_reply: dict) -> None:
        if self.ttl_sec <= 0.0 or self.max_entries <= 0:
            return
        now = self._clock()
        saved = _clone_raw_reply(clean_reply)
        with self._lock:
            if digest in self._store:
                self._store[digest] = (now + self.ttl_sec, saved)
                self._store.move_to_end(digest)
                self._stores += 1
                return
            if len(self._store) >= self.max_entries:
                expired_keys = [k for k, (exp, _) in self._store.items() if now >= exp]
                for k in expired_keys:
                    del self._store[k]
                    self._expired += 1
            while len(self._store) >= self.max_entries and self._store:
                self._store.popitem(last=False)
                self._evictions += 1
            self._store[digest] = (now + self.ttl_sec, saved)
            self._stores += 1

    def judge_state_cached(
        self,
        client: JevClient,
        bank: Bank,
        subject_id: str,
        state: dict,
        *,
        subject_type: str = "comment",
        qids: Optional[list] = None,
        fill: Optional[dict] = None,
        auth_scope: Optional[str] = None,
        endpoint: str = "",
        order: int | str = "single",
        policy_dict: Optional[dict] = None,
        post_meta: Optional[dict] = None,
        comment_meta: Optional[dict] = None,
        prepared_banks: Optional[dict[int, tuple[dict, Optional[str]]]] = None,
    ) -> JudgeResult:
        prep = prepared_banks.get(id(bank)) if (prepared_banks is not None and qids is None) else None
        questions = prep[0] if prep is not None else build_questions(bank, qids, fill=fill)
        body = {"state": state, "model": bank.model, "questions": questions}
        if subject_type != "comment" or not isinstance(auth_scope, str) or not auth_scope:
            with self._lock:
                self._skipped_unauthenticated += 1
            t0 = time.time()
            resp = client.call(body)
            lat = [round((time.time() - t0) * 1000)]
            items = interpret(bank, resp, asked=list(questions))
            return JudgeResult(
                bank=bank.name,
                bank_version=bank.version,
                bank_sha256=bank.sha256,
                model=bank.model,
                subject_type=subject_type,
                subject_id=subject_id,
                items=items,
                usage=dict((resp if isinstance(resp, dict) else {}).get("usage") or {}),
                latency_ms=lat,
                calls=1,
                meta={"mock": bool(getattr(client, "mock", False))},
            )
        if self.ttl_sec <= 0.0 or self.max_entries <= 0:
            return judge_state(client, bank, subject_id, state, subject_type=subject_type, qids=qids, fill=fill)
        prefix = prep[1] if prep is not None else None
        if prefix is not None:
            digest: Optional[bytes] = self._leaf_digest(prefix, order, comment_meta or {}, state)
        else:
            digest = self.build_key(
                auth_scope=auth_scope,
                client=client,
                endpoint=endpoint,
                order=order,
                policy_dict=policy_dict or {},
                post_meta=post_meta or {},
                comment_meta=comment_meta or {},
                bank=bank,
                body=body,
            )
        if digest is None:
            return judge_state(client, bank, subject_id, state, subject_type=subject_type, qids=qids, fill=fill)
        cached = self.get(digest)
        if cached is not None:
            items = interpret(bank, cached, asked=list(questions))
            return JudgeResult(
                bank=bank.name,
                bank_version=bank.version,
                bank_sha256=bank.sha256,
                model=bank.model,
                subject_type=subject_type,
                subject_id=subject_id,
                items=items,
                usage=dict(cached.get("usage") or {}),
                latency_ms=[0],
                calls=1,
                meta={"mock": bool(getattr(client, "mock", False))},
            )
        t0 = time.time()
        resp = client.call(body)
        lat = [round((time.time() - t0) * 1000)]
        items = interpret(bank, resp, asked=list(questions))
        clean = _sanitize_raw_reply(resp, questions) if _is_fully_judged(questions, items) else None
        if clean is not None:
            self.put(digest, clean)
        else:
            with self._lock:
                self._skipped_degraded += 1
        return JudgeResult(
            bank=bank.name,
            bank_version=bank.version,
            bank_sha256=bank.sha256,
            model=bank.model,
            subject_type=subject_type,
            subject_id=subject_id,
            items=items,
            usage=dict((resp if isinstance(resp, dict) else {}).get("usage") or {}),
            latency_ms=lat,
            calls=1,
            meta={"mock": bool(getattr(client, "mock", False))},
        )

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._hits = 0
            self._misses = 0
            self._stores = 0
            self._evictions = 0
            self._expired = 0
            self._skipped_unauthenticated = 0
            self._skipped_degraded = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._store),
                "hits": self._hits,
                "misses": self._misses,
                "stores": self._stores,
                "evictions": self._evictions,
                "expired": self._expired,
                "skipped_unauthenticated": self._skipped_unauthenticated,
                "skipped_degraded": self._skipped_degraded,
            }


COMMENT_REPLY_CACHE = CommentReplyCache()


def clear_comment_reply_cache() -> None:
    """清空进程内单条评论临时原答缓存，立即退回每次原调用。"""
    COMMENT_REPLY_CACHE.clear()


def comment_reply_cache_stats() -> dict[str, int]:
    """返回不含任何密钥、哈希或正文的纯计数统计。"""
    return COMMENT_REPLY_CACHE.stats()


class InputModel(BaseModel):
    model_config = {"extra": "forbid"}


class CommentSlot(InputModel):
    id: str = Field(min_length=1, max_length=80)
    speech_act: list[str] = Field(min_length=1, max_length=8)
    role: str = Field(default="读者位", max_length=40)
    reply_to: Optional[str] = Field(default=None, max_length=80)
    may_name_brand: bool = True
    must_echo: bool = True
    value_ok: list[str] = Field(default_factory=lambda: ["可行动信息", "判断依据"], min_length=1, max_length=8)
    min_detail: Literal["无", "模糊", "具体"] = "模糊"
    intent: Optional[str] = Field(default=None, max_length=40)
    note: str = Field(default="", max_length=500)


class CommentPost(InputModel):
    project: str = Field(min_length=1, max_length=100)
    category: Optional[str] = None
    post_title: str = Field(default="", max_length=500)
    post_body: str = Field(min_length=1, max_length=30000)
    kind: Literal["agency", "product", "shop"] = "product"
    points: Optional[list[str]] = Field(default=None, max_length=6)


class CommentRequest(CommentPost):
    text: str = Field(min_length=1, max_length=2000)
    slot: CommentSlot
    reply_to_text: str = Field(default="", max_length=2000)


class Candidate(InputModel):
    text: str = Field(min_length=1, max_length=2000)
    id: Optional[str] = Field(default=None, max_length=80)
    role: str = Field(default="读者位", max_length=40)
    account: str = Field(default="", max_length=80)
    reply_to_text: str = Field(default="", max_length=2000)
    slot: Optional[CommentSlot] = None


class ThreadRequest(CommentPost):
    comments: list[Candidate] = Field(min_length=1, max_length=20)
    max_named: Optional[int] = Field(default=None, ge=0, le=20)


def _slot(value, reader, ops):
    if value is None:
        return None
    data = value.model_dump()
    for field, bank, qid in (("speech_act", reader, "speech_act"), ("value_ok", reader, "reader_value")):
        q = next(q for q in bank.questions if q.id == qid)
        if not set(data[field]) <= set(q.criteria):
            raise HTTPException(422, f"slot.{field} 不在题库闭集里")
    if data["intent"] is not None:
        q = next(q for q in ops.questions if q.id == "comment_intent")
        if data["intent"] not in q.criteria:
            raise HTTPException(422, "slot.intent 不在运营题库闭集里")
    return C.Slot(**data)


def _view(cj, banks, fill):
    needs_review = cj.needs_review or bool(cj.review_ambiguous())
    return {"passed": cj.passed() and not needs_review, "needs_review": needs_review,
            "profile": cj.profile(), "flags": cj.flags, "hard_fails": cj.hard_fails,
            "ambiguous": cj.ambiguous, "plan": C.comment_repair_plan(cj, banks, fill),
            "hints": C.comment_repair_plan(cj, banks, fill, hints=True), "advisory": sorted(cj.advisory),
            "calls": cj.calls, "usage": cj.usage}


def _post_cache_meta(req: CommentPost) -> dict:
    return {
        "project": req.project,
        "category": req.category,
        "title": req.post_title,
        "body_sha256": hashlib.sha256(req.post_body.encode("utf-8")).hexdigest(),
        "kind": req.kind,
        "points": list(req.points) if req.points is not None else None,
    }


def attach(app, *, get_bank, get_client, policy, auth, parallel, reply_cache: Optional[CommentReplyCache] = None):
    cache = COMMENT_REPLY_CACHE if reply_cache is None else reply_cache

    def _resolve_auth_scope(
        role: str = Depends(auth),
        x_judge_key: Optional[str] = Header(default=None),
    ) -> Optional[str]:
        # 匿名开发模式（未配 JUDGE_API_KEY）或缺失明确调用凭据时无可靠权限边界，禁止跨请求共享缓存。
        if not os.environ.get("JUDGE_API_KEY", ""):
            return None
        if not isinstance(role, str) or not isinstance(x_judge_key, str) or not x_judge_key:
            return None
        return cache.derive_auth_scope(role, x_judge_key)

    def _make_state_judge(
        auth_scope: object,
        *,
        endpoint: str,
        order: int | str,
        policy_dict: dict,
        post_meta: dict,
        resolved_role: str,
        account: str,
        reply_to_text: str,
        reply_to_slot: Optional[str],
        prepared_banks: Optional[dict[int, tuple[dict, Optional[str]]]] = None,
    ):
        verified_scope = auth_scope if isinstance(auth_scope, str) and auth_scope else None
        comment_meta = {
            "role": resolved_role,
            "account": account,
            "reply_to_text": reply_to_text,
            "reply_to_slot": reply_to_slot,
        }

        def _call(client, bank, subject_id, state, *, subject_type="comment", qids=None, fill=None):
            return cache.judge_state_cached(
                client,
                bank,
                subject_id,
                state,
                subject_type=subject_type,
                qids=qids,
                fill=fill,
                auth_scope=verified_scope,
                endpoint=endpoint,
                order=order,
                policy_dict=policy_dict,
                post_meta=post_meta,
                comment_meta=comment_meta,
                prepared_banks=prepared_banks,
            )

        return _call

    def setup(req):
        # These endpoints inspect unpublished candidate comments; the caller cannot relax this.
        decision = policy(["comment"], req.project, req.category, False)
        if os.environ.get("JUDGE_COMMENT_TOOLS_ENABLED") != "1":
            raise HTTPException(503, "评论判定服务未开启（JUDGE_COMMENT_TOOLS_ENABLED 未设为 1）")
        if not req.post_body.strip():
            raise HTTPException(422, "post_body 不能为空")
        post = {"title": req.post_title, "body": req.post_body[:600], "kind": req.kind, "points": req.points}
        reader, ops = get_bank(READER_BANK), get_bank("comment_ops_v0.2")
        return decision, post, C.fill_for(post), reader, ops

    @app.post("/comment_repair_plan_for")
    def comment_repair_plan_for(req: CommentRequest, _auth_scope: Optional[str] = Depends(_resolve_auth_scope)):
        decision, post, fill, reader, ops = setup(req)
        if not req.text.strip():
            raise HTTPException(422, "text 不能为空")
        slot = _slot(req.slot, reader, ops)
        policy_dict = decision.as_dict()
        post_meta = _post_cache_meta(req)
        try:
            client = get_client()
            prepared_banks = cache.prepare_request_banks(
                auth_scope=_auth_scope if isinstance(_auth_scope, str) else None,
                client=client,
                endpoint="/comment_repair_plan_for",
                policy_dict=policy_dict,
                post_meta=post_meta,
                fill=fill,
                banks=(reader, ops),
            )
            state_judge = _make_state_judge(
                _auth_scope,
                endpoint="/comment_repair_plan_for",
                order="single",
                policy_dict=policy_dict,
                post_meta=post_meta,
                resolved_role=slot.role if slot else "",
                account="",
                reply_to_text=req.reply_to_text,
                reply_to_slot=slot.reply_to if slot else None,
                prepared_banks=prepared_banks,
            )
            cj = C.judge_comment(client, post, req.text, slot, reader, ops=ops, fill=fill,
                                 reply_to_text=req.reply_to_text, advisory=ADVISORY, state_judge=state_judge)
        except JevError as exc:
            raise HTTPException(502, f"Jev 调用失败：{exc}")
        return {**_view(cj, {"reader": reader, "ops": ops}, fill), "policy": policy_dict}

    @app.post("/judge_thread")
    def judge_thread(req: ThreadRequest, _auth_scope: Optional[str] = Depends(_resolve_auth_scope)):
        decision, post, fill, reader, ops = setup(req)
        if any(not c.text.strip() for c in req.comments):
            raise HTTPException(422, "评论 text 不能为空")
        slots = [_slot(c.slot, reader, ops) for c in req.comments]
        named_ids = [s.id for s in slots if s is not None]
        if len(named_ids) != len(set(named_ids)):
            raise HTTPException(422, "评论位 slot.id 不许重复")
        thread = get_bank("comment_thread_v0.4")
        client = get_client()
        policy_dict = decision.as_dict()
        post_meta = _post_cache_meta(req)
        prepared_banks = cache.prepare_request_banks(
            auth_scope=_auth_scope if isinstance(_auth_scope, str) else None,
            client=client,
            endpoint="/judge_thread",
            policy_dict=policy_dict,
            post_meta=post_meta,
            fill=fill,
            banks=(reader, ops),
        )
        try:
            judged = parallel(
                lambda indexed: C.judge_comment(
                    client,
                    post,
                    indexed[1][0].text,
                    indexed[1][1],
                    reader,
                    ops=ops,
                    fill=fill,
                    reply_to_text=indexed[1][0].reply_to_text,
                    role=indexed[1][0].role,
                    account=indexed[1][0].account,
                    advisory=ADVISORY,
                    state_judge=_make_state_judge(
                        _auth_scope,
                        endpoint="/judge_thread",
                        order=indexed[0],
                        policy_dict=policy_dict,
                        post_meta=post_meta,
                        resolved_role=indexed[1][1].role if indexed[1][1] else indexed[1][0].role,
                        account=indexed[1][0].account,
                        reply_to_text=indexed[1][0].reply_to_text,
                        reply_to_slot=indexed[1][1].reply_to if indexed[1][1] else None,
                        prepared_banks=prepared_banks,
                    ),
                ),
                list(enumerate(zip(req.comments, slots))),
            )
            comments = [{**c.model_dump(exclude={"slot"}), "role": slot.role if slot else c.role}
                        for c, slot in zip(req.comments, slots)]
            tj = C.judge_thread(client, post, comments, thread, fill=fill, judged=judged, max_named=req.max_named)
        except JevError as exc:
            raise HTTPException(502, f"Jev 调用失败：{exc}")
        views = [_view(cj, {"reader": reader, "ops": ops}, fill) for cj in judged]
        ambiguous = [qid for qid, item in tj.items.items() if item.get("ambiguous")]
        gate = replace(tj, hard_fails=[f for f in tj.hard_fails if f[0] not in THREAD_ADVISORY],
                       unjudged=[u for u in tj.unjudged if u[0] not in THREAD_ADVISORY])
        hinted = [f for f in tj.hard_fails if f[0] in THREAD_ADVISORY]
        thread_review = any(q.id in ambiguous and "进人工" in q.on_ambiguous and q.id not in THREAD_ADVISORY
                            for q in thread.questions)
        needs_review = gate.needs_review or thread_review or any(v["needs_review"] for v in views)
        hard_fails = gate.hard_fails or any(cj.hard_fails for cj in judged)
        plan, hints = [], []
        if all(slots):
            plan = C.thread_repair_plan(gate, slots, judged)
            hints = C.thread_repair_plan(replace(tj, hard_fails=hinted), slots, judged) if hinted else []
        else:
            if gate.hard_fails:
                plan = [{"slot": None, "why": "请提供每条评论的 slot 目标画像，再定位需要调整的评论位"}]
            if hinted:
                hints = [{"slot": None, "why": "评论区参考题（未验收）不理想：" + "、".join(f[0] for f in hinted)}]
        return {"passed": gate.passed() and not needs_review and not hard_fails,
                "needs_review": needs_review, "hard_fails": gate.hard_fails, "unjudged": tj.unjudged,
                "profile": {q: item.get("answer") for q, item in tj.items.items()}, "code": tj.code,
                "plan": plan, "hints": hints, "advisory": sorted(THREAD_ADVISORY), "comments": views, "ambiguous": ambiguous,
                "calls": tj.calls + sum(cj.calls for cj in judged), "policy": policy_dict}
