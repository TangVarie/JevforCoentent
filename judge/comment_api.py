"""Read-only candidate comment endpoints; policy/auth stay at the HTTP boundary."""
from __future__ import annotations

import os
from dataclasses import replace
from typing import Literal, Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from . import comments as C
from .jev_client import JevError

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


def attach(app, *, get_bank, get_client, policy, auth, parallel):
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

    @app.post("/comment_repair_plan_for", dependencies=[Depends(auth)])
    def comment_repair_plan_for(req: CommentRequest):
        decision, post, fill, reader, ops = setup(req)
        if not req.text.strip():
            raise HTTPException(422, "text 不能为空")
        slot = _slot(req.slot, reader, ops)
        try:
            cj = C.judge_comment(get_client(), post, req.text, slot, reader, ops=ops, fill=fill,
                                 reply_to_text=req.reply_to_text, advisory=ADVISORY)
        except JevError as exc:
            raise HTTPException(502, f"Jev 调用失败：{exc}")
        return {**_view(cj, {"reader": reader, "ops": ops}, fill), "policy": decision.as_dict()}

    @app.post("/judge_thread", dependencies=[Depends(auth)])
    def judge_thread(req: ThreadRequest):
        decision, post, fill, reader, ops = setup(req)
        if any(not c.text.strip() for c in req.comments):
            raise HTTPException(422, "评论 text 不能为空")
        slots = [_slot(c.slot, reader, ops) for c in req.comments]
        named_ids = [s.id for s in slots if s is not None]
        if len(named_ids) != len(set(named_ids)):
            raise HTTPException(422, "评论位 slot.id 不许重复")
        thread = get_bank("comment_thread_v0.4")
        client = get_client()
        try:
            judged = parallel(lambda pair: C.judge_comment(
                client, post, pair[0].text, pair[1], reader, ops=ops, fill=fill,
                reply_to_text=pair[0].reply_to_text, role=pair[0].role, account=pair[0].account,
                advisory=ADVISORY), list(zip(req.comments, slots)))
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
                "calls": tj.calls + sum(cj.calls for cj in judged), "policy": decision.as_dict()}
