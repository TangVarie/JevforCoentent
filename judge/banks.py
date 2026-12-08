# -*- coding: utf-8 -*-
"""题库：两种文件格式，一种内部表示。

  · Jev 格式（本仓 banks/*.yaml）：questions[].type = choice / noul，instructions.zh，options[].label/zh，
    criteria."true"/"false"，unclear_labels，feeds，on_ambiguous。评论题库就是这种。
    可选 scope：title / body / full（2026-10-20 起，内联 project_bank 也认）。只在 /judge_draft 的平台层 / 项目层起作用：
    题干前加「只看【标题】」之类的提示，答「是」的证据从标题（title / full）或正文里选；不写 scope 的题行为不变（只从正文选句）。
  · TV 格式（banks/vendor/feature_questions_v0_1.yaml，原样 vendor，记校验和）：questions[].type = bool / choice，
    ask / yes_if / no_if / yes_examples / no_examples / options[].value/means/example / scope / evidence。
    代码特征（code:v1、G-24 的 code:v2；vendor 进来的 TV 模块两套都带）和占位题不在这里处理，那是 TV 自己的事；本仓只用 TV 模块的切片（v1）和摘要。

内部表示（Bank / Question）只关心：id、Jev 题型、题干、选项定义、看哪一段（scope）、要不要证据、歧义规则。
纪律：题干与定义一改 → bank_version 升一号 → 重跑金标准。bank_sha256 落库时随行记录（同 D-041）。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

from .spans import _tv, bank_digest

# invalid_reason 用 TV 的闭集（feature_bank.INVALID_*），账本两边同一套值
INVALID_MISSING = _tv.INVALID_MISSING                  # Jev 返回里没有这题
INVALID_OUT_OF_VOCAB = _tv.INVALID_OUT_OF_VOCAB        # 答案不在选项里 / 概率缺失
_EXEMPT_RE = re.compile(r"选「(.+?)」以外")            # 与 TV feature_bank.evidence_required 同一条规则

SCOPE_LABEL = {"title": "标题", "first_sentence": "正文第一句", "last_para": "正文最后一段",
               "body": "正文", "full": "标题和正文"}
DEFAULT_AMBIGUITY = {"choice_top_min": 0.60, "choice_margin_min": 0.20, "noul_band": [0.35, 0.65]}
# Jev 格式题的 scope（2026-10-20）。为什么加：写作台把自由文本规则编成项目层是非题后，管标题的规则（「标题要带…」）
# 答「是」时证据只会从正文里找（loop.judge_draft 的 pseudo_spans 没有标题句），回来就是 evidence_not_found：账本那一行 answer 为 NULL、
# detail 里也标着无效（critic 18；它说「算 unjudged」不准——/judge_draft 的 profile 照收这个「是」，只有账本和 detail 是无效）。
# 不开放 first_sentence / last_para：/judge_draft 给 Jev 格式题的 state 只有标题和正文两段，切不出那两段。
JEV_SCOPES = ("title", "body", "full")
JEV_SCOPE_LOOK = {"title": "只看【标题】。", "body": "只看【正文】。", "full": "看【标题】和【正文】。"}
LANG_DEFAULT = "zh"


@dataclass
class Question:
    id: str
    jtype: str                      # "choice" | "noul"
    instructions: str
    criteria: dict                  # choice: {label: 定义}; noul: {"true": 定义, "false": 定义}
    scope: Optional[str] = None     # TV 格式：title / first_sentence / last_para / body / full；Jev 格式可选 title / body / full（JEV_SCOPES）
    evidence: str = "never"         # never | on_true | on_choice_except:<值,...>
    unclear_labels: list = field(default_factory=list)
    feeds: str = ""
    on_ambiguous: str = ""
    ask: str = ""                   # 原始题干（证据选句时引用）
    version: int = 1
    aw_instruction: str = ""        # TV 格式才有：过闸后下发给写作台的正向写法（never = 永不下发）

    def needs_evidence(self, answer) -> bool:
        if self.evidence == "never" or answer is None:
            return False
        if self.evidence == "on_true":
            return answer in (True, "是")
        if self.evidence.startswith("on_choice_except:"):
            exc = [x for x in self.evidence.split(":", 1)[1].split(",") if x]
            return answer not in exc
        return False


@dataclass
class Bank:
    name: str
    version: str
    model: str
    fmt: str                        # "jev" | "tv"
    questions: list
    ambiguity: dict
    path: Optional[Path] = None
    sha256: str = ""
    fill_defaults: dict = field(default_factory=dict)   # 题干里 {占位符} 的默认值（评论题库按篇填要点、按项目填主体）

    def by_id(self) -> dict:
        return {q.id: q for q in self.questions}

    def ids(self) -> list:
        return [q.id for q in self.questions]


def bank_sha256(path: Optional[Path], raw: Optional[dict] = None) -> str:
    """落库用的题库校验和。有文件 → TV 同款规范化 digest（见 spans.bank_digest）；内联题库 → 规范化 JSON 的 sha256。"""
    if path is not None:
        return bank_digest(path.read_bytes())
    return hashlib.sha256(json.dumps(raw or {}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _fmt_examples(xs) -> str:
    xs = [str(x) for x in (xs or []) if x]
    return ("例如：" + "／".join(xs)) if xs else ""


def _tv_choice_evidence(text: str) -> str:
    """TV 的 choice 题证据规则（feature_bank.evidence_required）的通用解析：
    「不需要…」→ 永不要证据；「选『X』以外…」→ 除 X 以外都要；其余 → 任何答案都要证据。
    以前只对 product_role 硬编码，新增一道 choice 题就会和 TV 分叉。"""
    t = text.strip()
    if t.startswith("不需要"):
        return "never"
    return "on_choice_except:" + ",".join(_EXEMPT_RE.findall(t))


def _load_tv(raw: dict, path: Path, name: str) -> Bank:
    qs = []
    for q in raw.get("questions", []):
        if q.get("retired"):
            continue
        sc = q["scope"]
        look = "只看【标题】和【正文】这两段。" if sc == "full" else f"只看【{SCOPE_LABEL[sc]}】这一段。"
        if q["type"] == "bool":
            crit = {"true": ((q.get("yes_if") or "") + " " + _fmt_examples(q.get("yes_examples"))).strip(),
                    "false": ((q.get("no_if") or "") + " " + _fmt_examples(q.get("no_examples"))).strip()}
            ev = "never" if str(q.get("evidence", "")).startswith("不需要") else "on_true"
            qs.append(Question(q["id"], "noul", look + q["ask"], crit, scope=sc, evidence=ev,
                               ask=q["ask"], version=int(q.get("version", 1)), aw_instruction=str(q.get("aw_instruction") or "")))
        else:
            crit = {o["value"]: ((o.get("means") or "") + (f" 例如：{o['example']}" if o.get("example") else "")).strip()
                    for o in q["options"]}
            ev = _tv_choice_evidence(str(q.get("evidence") or ""))
            qs.append(Question(q["id"], "choice", look + q["ask"], crit, scope=sc, evidence=ev,
                               ask=q["ask"], version=int(q.get("version", 1)), aw_instruction=str(q.get("aw_instruction") or "")))
    return Bank(name=name, version=raw.get("bank_version", "?"), model=raw.get("model") or "jev-1.14.0",
                fmt="tv", questions=qs, ambiguity=raw.get("ambiguity") or dict(DEFAULT_AMBIGUITY), path=path,
                sha256=bank_sha256(path, raw))


def _load_jev(raw: dict, path: Optional[Path], name: str, lang: str = LANG_DEFAULT) -> Bank:
    qs = []
    for q in raw.get("questions", []):
        text = q["instructions"].get(lang) or q["instructions"]["zh"]
        scope = q.get("scope") or None
        # 题干前加看哪段的提示（同 TV 格式的 look + ask）；ask 留原题干，证据选句和修改单引用它。没写 scope 的题一字不变。
        shown = (JEV_SCOPE_LOOK.get(scope, "") + text) if isinstance(scope, str) else text
        if q["type"] == "choice":
            crit = {o["label"]: (o.get(lang) or o["zh"]) for o in q["options"]}
            qs.append(Question(q["id"], "choice", shown, crit, scope=scope, unclear_labels=list(q.get("unclear_labels") or []),
                               feeds=q.get("feeds", ""), on_ambiguous=q.get("on_ambiguous", ""), ask=text))
        else:
            c = q["criteria"]
            crit = {"true": c["true"].get(lang) or c["true"]["zh"], "false": c["false"].get(lang) or c["false"]["zh"]}
            qs.append(Question(q["id"], "noul", shown, crit, scope=scope, feeds=q.get("feeds", ""), evidence=str(q.get("evidence") or "never"),
                               on_ambiguous=q.get("on_ambiguous", ""), ask=text))
    return Bank(name=name, version=raw.get("bank_version", "?"), model=raw.get("model") or "jev-1.14.0",
                fmt="jev", questions=qs, ambiguity=raw.get("ambiguity") or dict(DEFAULT_AMBIGUITY), path=path,
                sha256=bank_sha256(path, raw), fill_defaults={k: str(v) for k, v in (raw.get("fill_defaults") or {}).items()})


def load_bank_data(raw: dict, name: str, lang: str = LANG_DEFAULT) -> Bank:
    """内联的 Jev 格式题库（HTTP 请求里带来的 dict，没有文件）。sha256 对规范化 JSON 算。"""
    return _load_jev(raw, None, name, lang)


def load_bank(path: str | Path, name: Optional[str] = None, lang: str = LANG_DEFAULT) -> Bank:
    path = Path(path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    name = name or path.stem
    first = (raw.get("questions") or [{}])[0]
    if "ask" in first or first.get("type") == "bool":
        return _load_tv(raw, path, name)
    return _load_jev(raw, path, name, lang)


def check_bank(bank: Bank) -> list:
    problems = []
    ids = bank.ids()
    if len(ids) != len(set(ids)):
        problems.append("题目 id 有重复")
    for key in ("choice_top_min", "choice_margin_min", "noul_band"):
        if key not in bank.ambiguity:
            problems.append(f"ambiguity 缺 {key}")
    for q in bank.questions:
        if not q.instructions:
            problems.append(f"{q.id}: 缺题干")
        if bank.fmt == "jev" and q.scope is not None and q.scope not in JEV_SCOPES:
            problems.append(f"{q.id}: scope 只能是 {' / '.join(JEV_SCOPES)}（收到 {q.scope!r}）")
        if q.jtype == "choice" and len(q.criteria) < 2:
            problems.append(f"{q.id}: 选项少于两个")
        if q.jtype == "noul" and not (q.criteria.get("true") and q.criteria.get("false")):
            problems.append(f"{q.id}: 是非题缺 true/false 定义")
        for k, v in q.criteria.items():
            if not str(v).strip():
                problems.append(f"{q.id}: 选项「{k}」定义为空")
    return problems


_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def fill_text(text: str, fill: Optional[dict]) -> str:
    """把题干 / 定义里的 {占位符} 换成本篇的值。单遍正则替换，替换进去的文本里就算带 {别的词} 也不会再被二次替换。"""
    if not fill or "{" not in text:
        return text
    return _PLACEHOLDER_RE.sub(lambda m: str(fill[m.group(1)]) if m.group(1) in fill else m.group(0), text)


_BRACED_RE = re.compile(r"\{([^{}]*)\}")


def unfilled(bank: Bank, fill: Optional[dict] = None) -> list:
    """模板里仍缺值的 {占位符} 的题（说明调用方漏给了）。只检查模板本身的占位符，避免帖子正文里自带花括号误触发 500。
    两条都只看模板原文（题干 + 各选项定义），不看填进去的值：
      · 英文标识符的占位符（{post_points}）没有值；
      · 模板里有 fill_text 填不了的花括号（{帖子要点}、{post points} 这种不是英文标识符的）：给了同名的值也填不进去，
        原样发给 Jev 就是一段没填的模板（S-18：#40（11-23 合并）改成只认英文标识符之后，这种以前认得出、后来漏掉了）。"""
    merged = dict(bank.fill_defaults); merged.update(fill or {})
    left = []
    for q in bank.questions:
        texts = [q.instructions] + [str(v) for v in q.criteria.values()]
        if any(any(m.group(1) not in merged for m in _PLACEHOLDER_RE.finditer(t)) for t in texts) \
                or any(not _PLACEHOLDER_RE.fullmatch(m.group(0)) for t in texts for m in _BRACED_RE.finditer(t)):
            left.append(q.id)
    return left


def build_questions(bank: Bank, qids: Optional[list] = None, fill: Optional[dict] = None) -> dict:
    merged = dict(bank.fill_defaults); merged.update(fill or {})
    out = {}
    for q in bank.questions:
        if qids is not None and q.id not in qids:
            continue
        out[q.id] = {"type": q.jtype, "instructions": fill_text(q.instructions, merged),
                     "criteria": {k: fill_text(str(v), merged) for k, v in q.criteria.items()}}
    return out


def _prob(v) -> Optional[float]:
    """Jev 给的概率 → float；不是数（含 true/false）、NaN / Inf、不在 0–1 之间 → None。数字字符串照旧接受。"""
    if isinstance(v, bool):
        return None
    try:
        p = float(v)
    except (TypeError, ValueError):
        return None
    return p if math.isfinite(p) and 0.0 <= p <= 1.0 else None


def interpret(bank: Bank, resp: dict, asked: Optional[list] = None) -> dict:
    """Jev 原始答案 → {qid: {answer, p(所选答案概率), p_yes(是非题), top3, ambiguous, why}}
    asked：这次真的问了的题。问了却没返回 → invalid_reason = missing（与 TV 同口径，续跑按「已答」判时不会漏）；
    是非题没有数值、选择题答案不在选项里或没有概率 → out_of_vocab，answer 与 p 都是 None（不落「无原因的 NULL 行」）。
    概率不是数、不是有限数（NaN / Inf）或不在 0–1 之间，同样走 out_of_vocab：这种数不进账本，外部语料那条线下一轮会重判。
    选择题的概率表里只要有一项是坏的，整题作废（排序和 top3 都靠它）；不要求概率表覆盖全部选项。"""
    amb = bank.ambiguity
    lo, hi = amb["noul_band"]
    raw = resp.get("answers") or {}
    out = {}
    asked_set = set(asked) if asked is not None else None
    for q in bank.questions:
        if asked_set is not None and q.id not in asked_set:
            continue
        a = raw.get(q.id)
        if not a:
            if asked_set is not None:
                out[q.id] = {"answer": None, "p": None, "ambiguous": False, "invalid_reason": INVALID_MISSING}
            continue
        if q.jtype == "noul" and (a.get("type") == "noul" or "noul" in a):
            p = _prob(a.get("noul"))
            if p is None:
                out[q.id] = {"answer": None, "p": None, "ambiguous": False, "invalid_reason": INVALID_OUT_OF_VOCAB}
                continue
            yes = p > 0.5
            reasons = [f"概率 {p:.2f} 落在 {lo}–{hi}"] if lo <= p <= hi else []
            out[q.id] = {"answer": "是" if yes else "否", "raw": yes, "p": round(max(p, 1 - p), 3),
                         "p_yes": round(p, 3), "ambiguous": bool(reasons), "why": "；".join(reasons)}
        else:
            choice = a.get("choice")
            # 概率表本身不是映射（整个返回结构坏了）照旧抛异常，由调用方按「这次调用失败」处理，不在这里改口径
            prob_map = {k: _prob(v) for k, v in (a.get("probabilities") or {}).items()}
            if any(v is None for v in prob_map.values()):
                out[q.id] = {"answer": None, "p": None, "ambiguous": False, "invalid_reason": INVALID_OUT_OF_VOCAB,
                             "raw": choice}
                continue
            probs = sorted(prob_map.items(), key=lambda kv: -kv[1])
            # 所选答案自己没有概率（只给了别的选项的）→ out_of_vocab；不拿第一名的概率顶替，那是编出来的数
            if q.jtype == "noul" or choice not in q.criteria or choice not in prob_map:
                out[q.id] = {"answer": None, "p": None, "ambiguous": False, "invalid_reason": INVALID_OUT_OF_VOCAB,
                             "raw": choice}
                continue
            p1 = probs[0][1]
            p2 = probs[1][1] if len(probs) > 1 else 0.0
            pc = prob_map[choice]                     # prob 口径 = 所选答案的概率（v1_17）；通常就是第一名
            reasons = []
            if p1 < amb["choice_top_min"]:
                reasons.append(f"第一名 {p1:.2f} < {amb['choice_top_min']}")
            if p1 - p2 < amb["choice_margin_min"]:
                reasons.append(f"前两名只差 {p1 - p2:.2f}")
            if choice in q.unclear_labels:
                reasons.append(f"选了「{choice}」")
            out[q.id] = {"answer": choice, "raw": choice, "p": round(pc, 3),
                         "confidence": a.get("confidence"), "top3": [[k, round(v, 3)] for k, v in probs[:3]],
                         "ambiguous": bool(reasons), "why": "；".join(reasons)}
    return out


def discover(dir_: str | Path) -> dict:
    """banks/ 目录下所有题库：{name: path}。vendor 里的 TV 题库也算，名字用文件名。"""
    dir_ = Path(dir_)
    found = {}
    for p in sorted(dir_.glob("*.yaml")) + sorted((dir_ / "vendor").glob("*.yaml")):
        found[p.stem] = p
    return found
