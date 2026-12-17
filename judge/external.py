# -*- coding: utf-8 -*-
"""外部语料：定时、限额地从公开平台抓「对飞轮有用」的笔记，打标入账本。

流程（每次运行）：
  读 config → 每个品类 × 关键词 × 排序 × 页：搜索（每页计一次费）→ 去重（本地 state + 账本已有的 note_id）
  → 分诊（Jev，四题，只看搜索页给的标题 / 摘要；不花抓取费）→ 留下的取全文（每条计一次费）
  → fq 题库打标（两次 Jev 调用）→ 外部笔记表 + 账本行（subject_type = external_note）→ 报告。
硬约束：预算到了就停；每品类每次 / 每月上限；互动数只进 external_notes 表，不进任何 Jev 的 state（Mode A）。

供应商：TikHub（GET /api/v1/xiaohongshu/app_v2/search_notes，Bearer；每次请求 0.01 美元；默认 10 次/秒）。
返回字段没有公开 schema，_find_notes / _pick 做防御性取值，第一次联网先 --probe 把原始 JSON 看一遍再钉。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from .banks import INVALID_MISSING, INVALID_OUT_OF_VOCAB, Bank
from .core import judge_note, judge_state, ledger_rows
from .jev_client import JevClient, JevError

def _tikhub_base() -> str:
    return ((os.environ.get("TIKHUB_BASE_URL") or "").strip() or "https://api.tikhub.io").rstrip("/")


TIKHUB_BASE = _tikhub_base()
SEARCH_PATH = "/api/v1/xiaohongshu/app_v2/search_notes"
DETAIL_PATH = "/api/v1/xiaohongshu/app_v2/get_image_note_detail"   # 官方文档：图文接口图文、视频笔记都能取到文字；视频接口只认视频
USER_AGENT = "bywood-judge/0.1 (+https://github.com/TangVarie/JevforCoentent)"
DETAIL_PROBE = 5           # 连着这么多篇取全文失败（接口报错或解析不出正文）→ 整次停，不再按篇白付费
# 连着这么多篇 Jev 调用失败（JevError）或没判成（JevIncomplete）→ 整次停：密钥失效 / 限流 / 模型改名时不再把整趟搜索付完费才变红。
# 任何一篇走完 _process_note（分诊拒绝 / 太短 / 入账本），或分诊判成之后才出别的错（取全文失败等），就清零。只会少花钱，不加任何调用。
JEV_PROBE = 10
# 同一篇连着这么多趟（算数的趟）取全文都「返回里找不到正文」（DetailUnparseable）→ 记进 seen（why = detail_unparseable），以后不再取（S-18）。
# 算数的趟 = 这一趟至少取到一篇全文、且没有因连续 DETAIL_PROBE 篇取全文失败整次停（详情接口是好的，是这一篇自己取不到）；
# 不算数的趟不加，也不因这一篇这趟没取到就清。清不看算不算数：这一篇哪一趟取到过一次全文（后面 Jev 没判成也算；同一趟先取到、
# 再碰到时找不到正文的按取到算、不加），或进了 seen，就清。这一篇的请求层报错（超时 / 5xx）不加也不清。
# 计数在 state 的 detail_fail 里，不动库。规则全在 _settle_detail_fail。
DETAIL_GIVE_UP_RUNS = 3
DETAIL_SAMPLES = 3         # 每次运行留几份详情脱敏结构进产物，字段变了能直接看（不留正文/账号）
SEARCH_SAMPLES = 1         # 每次运行留几份「一条笔记都没认出来」的搜索原始返回进产物（脱敏），格式变了能直接看
# S-18（2026-12-08）：12-07 那趟 33 个第 2 页里 32 个因「首页没有返回 search_id / search_session_id」跳过，而首页都是满的 20 条，
# 不是「没有下一页」。官方文档只说翻页时回传首页给的这两个值，没说它们在返回的哪一层。下面这份探针只记【键名骨架】
# （值一律换成类型和长度；不像字段名的键也换成占位），不记关键词、正文、账号；一趟留 SESSION_PROBES 份，进产物 session_probes
# （本机 kept.json；Actions 上传的公开诊断 diag.json 里也有，见 public_diagnostics）。
SESSION_PROBES = 1
_PROBE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
_PROBE_ID_LIKE = re.compile(r"[0-9A-Fa-f]{8,}")   # 像 id 的键（字母开头的十六进制 note_id / user_id 也算）一律换占位


def _probe_key_name(k: Any) -> str:
    """S-18 探针的键名：像字段名的留着；中文、带符号、太长、像 id（8 位以上十六进制，或带 3 个以上数字）的换成占位。"""
    if not isinstance(k, str) or not _PROBE_KEY.fullmatch(k):
        return "<键>"
    if _PROBE_ID_LIKE.fullmatch(k) or sum(c.isdigit() for c in k) >= 3:
        return "<键>"
    return k
# Jev 回了 200 却没答（missing）或答案不在选项里（out_of_vocab）：这篇「没判成」，不是「判了是否」。
# 设计内的无效（no_title / text_too_short / evidence_not_found / span_truncated）是判完了的结论，照常入账本。
JEV_INCOMPLETE = frozenset({INVALID_MISSING, INVALID_OUT_OF_VOCAB})


class BudgetExceeded(Exception):
    pass


class DeadlineReached(BudgetExceeded):
    """到了这次运行自己的截止时间（run_once 的 deadline，scripts/external_corpus.py --deadline-min）：和预算用完同一条收尾路径，
    已花钱拿到的产物和 state 照常写出、没看的下次再看。以前没有自己的截止时间，被 job 的 timeout-minutes 掐断时产物和 state 全丢、钱照花。"""


class DetailFailed(RuntimeError):
    """取全文失败：请求报错（401 / 5xx / 超时）或返回里没有正文。多半照样计费，所以连续失败要整次停。"""


class DetailUnparseable(DetailFailed):
    """详情接口返回里找不到正文（上游「服务异常」或返回格式变了）。"""


class DetailEndpointDown(RuntimeError):
    pass


class JevDown(RuntimeError):
    """连续 JEV_PROBE 篇 Jev 调用失败或没判成：整次停（run_once 里收尾，一篇没入账本就记 systemic_failure）。"""


class SearchUnparseable(RuntimeError):
    """搜索接口 HTTP 200、一条笔记都没认出来，且业务码报错（顶层 code ≠ 200，或里层 success=false / code 不是 0 或 200）。这次请求已计费。"""


class TikHubHTTPError(RuntimeError):
    """TikHub 回了非 2xx。消息里带返回体的 code / message 摘要（脱敏、截短），不带 URL、请求头和返回里别的字段。
    11-26 外部语料 64 次搜索全是「HTTP Error 400: Bad Request」，光看状态码分不清是参数、上游失败还是账户问题。"""

    def __init__(self, status: int, excerpt: str = "", *, charge_state: str = "unknown_pending"):
        self.status = status
        self.charge_state = charge_state
        super().__init__(f"HTTP {status}" + (f"：{excerpt}" if excerpt else ""))


class JevIncomplete(RuntimeError):
    """Jev 返回里缺题或答案不在选项里（invalid_reason = missing / out_of_vocab）：这篇没判成，不进 seen、不入账本，下次重判。"""


def _incomplete(items: dict, qids: Optional[tuple] = None) -> list:
    """没判成的题：["qid=missing", ...]（按题号排）。qids 给了就只看这几题。"""
    return sorted(f"{q}={it['invalid_reason']}" for q, it in items.items()
                  if (qids is None or q in qids) and (it or {}).get("invalid_reason") in JEV_INCOMPLETE)


# ── 定点金额、币种与预留账本（Task F）────────────────────────────────────

_MINOR_SCALE = 1_000_000_000   # 1 货币单位 = 10^9 最小定点单位（精确覆盖 $0.01、¥0.072、¥0.0072 等，消除浮点累加漂移）
_CURRENCY_ALIASES = {
    "USD": "USD",
    "$": "USD",
    "美元": "USD",
    "CNY": "CNY",
    "RMB": "CNY",
    "¥": "CNY",
    "￥": "CNY",
    "元": "CNY",
    "人民币": "CNY",
}
_ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def normalize_currency(currency: Any = None) -> str:
    """将币种规范化为 3 位大写代码（默认 USD；支持 RMB/元 → CNY、美元/$ → USD）。"""
    if currency is None:
        return "USD"
    raw = str(currency).strip()
    if not raw:
        return "USD"
    mapped = _CURRENCY_ALIASES.get(raw) or _CURRENCY_ALIASES.get(raw.upper())
    if mapped:
        return mapped
    upper = raw.upper()
    if _ISO_CURRENCY_RE.fullmatch(upper):
        return upper
    raise ValueError(f"不支持的币种：{currency!r}")


def _currency_label(currency: str) -> str:
    cur = normalize_currency(currency)
    if cur == "USD":
        return "美元"
    if cur == "CNY":
        return "元"
    return cur


def _to_minor(value: Any, *, is_charge: bool = False) -> int:
    """将金额转为非负整数定点单位（10^-9）。"""
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError("金额不能为布尔值")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        if value < 0:
            raise ValueError("金额不能为负数")
        return value * _MINOR_SCALE
    else:
        num = float(value)
        if num != num or num == float("inf") or num == float("-inf"):
            raise ValueError(f"非法金额：{value!r}")
        if num < 0:
            raise ValueError("金额不能为负数")
        if num == 0.0:
            return 0
        dec = Decimal(f"{num:.12f}")
    if dec < 0:
        raise ValueError("金额不能为负数")
    if dec == 0:
        return 0
    units = int((dec * _MINOR_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if is_charge and units == 0:
        return 1
    return units


def _from_minor(minor: int) -> float:
    return 0.0 if minor <= 0 else round(minor / _MINOR_SCALE, 6)


# 仅在供应商响应信封（顶层或 detail 的 message / message_zh / msg）中识别明确免单或明确扣费声明；
# 绝不检索 params 回显或笔记标题/正文，避免用户输入词包含「不扣费」误触发释放。
FREE_WAIVER_PHRASES = (
    "will not be charged",
    "not be charged",
    "won't be charged",
    "not incur a charge",
    "will not incur a charge",
    "no charge",
    "free of charge",
    "charge waived",
    "不会被扣费",
    "不会扣费",
    "不扣费",
    "不会计费",
    "不计费",
    "本次免单",
    "免单",
)

EXPLICIT_CHARGE_PHRASES = (
    "will incur a charge",
    "incur a charge",
    "will be charged",
    "has been charged",
    "本次请求将计费",
    "本次请求已计费",
    "已扣费",
    "已计费",
)


def _envelope_messages(payload: Any) -> list[str]:
    """提取供应商 JSON 信封层（顶层及 detail）的状态说明文本，忽略业务数据与参数回显。"""
    if not isinstance(payload, dict):
        return []
    texts: list[str] = []
    for k in ("message", "message_zh", "msg"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            texts.append(v.strip())
    detail = payload.get("detail")
    if isinstance(detail, str) and detail.strip():
        texts.append(detail.strip())
    elif isinstance(detail, dict):
        for k in ("message", "message_zh", "msg"):
            v = detail.get(k)
            if isinstance(v, str) and v.strip():
                texts.append(v.strip())
    return texts


def is_explicit_free_payload(payload: Any, headers: Optional[Mapping[str, Any]] = None) -> bool:
    """供应商是否在响应头或 JSON 错误信封中明确声明本次请求免单。"""
    if headers:
        for hk, hv in headers.items():
            if str(hk).lower() in ("x-tikhub-charged", "x-billing-charged", "x-charged"):
                if str(hv).strip().lower() in ("0", "false", "no", "free", "waived"):
                    return True
    said = " ".join(_envelope_messages(payload)).lower()
    return bool(said) and any(p in said for p in FREE_WAIVER_PHRASES)


def is_explicit_charged_payload(payload: Any, headers: Optional[Mapping[str, Any]] = None) -> bool:
    """供应商是否在响应头或 JSON 信封中明确声明本次请求已计费（先排除免单声明）。"""
    if is_explicit_free_payload(payload, headers):
        return False
    if headers:
        for hk, hv in headers.items():
            if str(hk).lower() in ("x-tikhub-charged", "x-billing-charged", "x-charged"):
                if str(hv).strip().lower() in ("1", "true", "yes", "charged"):
                    return True
    said = " ".join(_envelope_messages(payload)).lower()
    return bool(said) and any(p in said for p in EXPLICIT_CHARGE_PHRASES)


def classify_http_error_charge(status: int, body: bytes, headers: Optional[Mapping[str, Any]] = None) -> str:
    """对非 2xx HTTP 错误响应归类费用状态：explicit_free / confirmed / unknown_pending。

    · 信封或响应头明确声明免单 → explicit_free（释放预留，实扣 0）；
    · 信封或响应头明确声明已计费 → confirmed（转入供应商确认实扣）；
    · 其余无明确免单声明的错误（空体、非 JSON 网关页、截断体、未声明是否扣费的 4xx/5xx）
      → unknown_pending（保留预留额度，标记待核，绝不乐观当免单、也不冒充确认实扣）。
    """
    _ = status
    if is_explicit_free_payload(None, headers):
        return "explicit_free"
    if is_explicit_charged_payload(None, headers):
        return "confirmed"
    if not body:
        return "unknown_pending"
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "unknown_pending"
    if is_explicit_free_payload(payload, headers):
        return "explicit_free"
    if is_explicit_charged_payload(payload, headers):
        return "confirmed"
    return "unknown_pending"


class AttemptTicket:
    """单次可能收费出站请求的原子预留凭证（线程安全、单向幂等结算）。"""

    __slots__ = ("_budget", "token_id", "calls", "minor_amount", "_state")

    def __init__(self, budget: "Budget", token_id: int, calls: int, minor_amount: int) -> None:
        self._budget = budget
        self.token_id = token_id
        self.calls = calls
        self.minor_amount = minor_amount
        self._state = "reserved"

    @property
    def state(self) -> str:
        return self._state

    @property
    def active(self) -> bool:
        return self._state == "reserved"

    @property
    def amount(self) -> float:
        return _from_minor(self.minor_amount)

    def confirm(self) -> bool:
        """供应商确认实扣：预留转为 confirmed_spend。"""
        return self._budget._settle_ticket(self, "confirmed")

    def release_free(self) -> bool:
        """供应商明确免单：保留尝试次数，释放预留金额（不计实扣、也不冒充历史节省）。"""
        return self._budget._settle_ticket(self, "explicit_free")

    def mark_unknown(self) -> bool:
        """结果未知（超时 / 连接中断 / 无免单声明的错误）：保留预留防越界，单列 unknown_pending 待核。"""
        return self._budget._settle_ticket(self, "unknown_pending")

    def abort_unsent(self) -> bool:
        """请求尚未发往网络前本地取消：回退尝试次数与预留。"""
        return self._budget._settle_ticket(self, "aborted")


class Budget:
    """单轮外部请求预留与分项对账账本（定点运算，保持 limit_usd / calls / spent / charge 向后兼容）。"""

    def __init__(
        self,
        limit_usd: float,
        price_per_call: float = 0.01,
        calls: int = 0,
        *,
        currency: str = "USD",
    ) -> None:
        self.limit_usd = float(limit_usd)
        self.price_per_call = float(price_per_call)
        self._currency = normalize_currency(currency)
        self._limit_minor = _to_minor(self.limit_usd)
        self._price_minor = _to_minor(self.price_per_call, is_charge=self.price_per_call > 0)
        self._lock = threading.Lock()
        self._next_token = 0
        init_calls = max(0, int(calls))
        init_minor = init_calls * self._price_minor
        self._attempts = init_calls
        self._in_flight_calls = 0
        self._in_flight_minor = 0
        self._explicit_free_calls = 0
        self._explicit_free_minor = 0
        self._unknown_calls = 0
        self._unknown_minor = 0
        self._confirmed_calls = init_calls
        self._confirmed_minor = init_minor
        self._gross_reserved_minor = init_minor

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "Budget":
        cur = normalize_currency(cfg.get("currency"))
        if "budget_per_run" in cfg and cfg["budget_per_run"] is not None:
            limit = float(cfg["budget_per_run"])
        elif cur == "CNY" and cfg.get("budget_cny_per_run") is not None:
            limit = float(cfg["budget_cny_per_run"])
        else:
            limit = float(cfg.get("budget_usd_per_run", 1.0))
        if "price_per_call" in cfg and cfg["price_per_call"] is not None:
            price = float(cfg["price_per_call"])
        elif cur == "CNY" and cfg.get("price_per_call_cny") is not None:
            price = float(cfg["price_per_call_cny"])
        else:
            price = float(cfg.get("price_per_call_usd", 0.01))
        return cls(limit_usd=limit, price_per_call=price, currency=cur)

    def _held_minor_unlocked(self) -> int:
        return self._in_flight_minor + self._confirmed_minor + self._unknown_minor

    @property
    def currency(self) -> str:
        return self._currency

    @property
    def limit(self) -> float:
        return self.limit_usd

    @property
    def attempts(self) -> int:
        return self._attempts

    @property
    def calls(self) -> int:
        return self._attempts

    @calls.setter
    def calls(self, value: int) -> None:
        with self._lock:
            n = max(0, int(value))
            self._attempts = n
            self._in_flight_calls = 0
            self._in_flight_minor = 0
            self._explicit_free_calls = 0
            self._explicit_free_minor = 0
            self._unknown_calls = 0
            self._unknown_minor = 0
            self._confirmed_calls = n
            self._confirmed_minor = n * self._price_minor
            self._gross_reserved_minor = self._confirmed_minor

    @property
    def reserved(self) -> float:
        with self._lock:
            return _from_minor(self._held_minor_unlocked())

    @property
    def reserved_calls(self) -> int:
        with self._lock:
            return self._in_flight_calls + self._confirmed_calls + self._unknown_calls

    @property
    def gross_reserved(self) -> float:
        return _from_minor(self._gross_reserved_minor)

    @property
    def explicit_free(self) -> int:
        return self._explicit_free_calls

    @property
    def explicit_free_released(self) -> float:
        return _from_minor(self._explicit_free_minor)

    @property
    def unknown_pending(self) -> int:
        return self._unknown_calls

    @property
    def unknown_pending_spend(self) -> float:
        return _from_minor(self._unknown_minor)

    @property
    def confirmed_calls(self) -> int:
        return self._confirmed_calls

    @property
    def confirmed_spend(self) -> float:
        return _from_minor(self._confirmed_minor)

    @property
    def spent(self) -> float:
        """向后兼容字段：严格等于供应商确认实扣（confirmed_spend），绝不把明确免单或结果未知算作已确认花费。"""
        return self.confirmed_spend

    def can_afford(self, n: int = 1) -> bool:
        if n <= 0:
            return True
        with self._lock:
            return self._held_minor_unlocked() + n * self._price_minor <= self._limit_minor

    def reserve(self, n: int = 1) -> AttemptTicket:
        if n < 0:
            raise ValueError("预留次数不能为负数")
        with self._lock:
            charge_minor = n * self._price_minor
            if self._held_minor_unlocked() + charge_minor > self._limit_minor:
                label = _currency_label(self._currency)
                raise BudgetExceeded(f"预算 {self.limit_usd} {label}用完（已 {self._attempts} 次，预留 {self._held_minor_unlocked() / _MINOR_SCALE:.4g} {label}）")
            self._next_token += 1
            self._attempts += n
            self._in_flight_calls += n
            self._in_flight_minor += charge_minor
            self._gross_reserved_minor += charge_minor
            return AttemptTicket(self, self._next_token, n, charge_minor)

    def _settle_ticket(self, ticket: AttemptTicket, target: str) -> bool:
        with self._lock:
            if ticket._budget is not self or ticket._state != "reserved":
                return False
            ticket._state = target
            self._in_flight_calls -= ticket.calls
            self._in_flight_minor -= ticket.minor_amount
            if target == "confirmed":
                self._confirmed_calls += ticket.calls
                self._confirmed_minor += ticket.minor_amount
            elif target == "explicit_free":
                self._explicit_free_calls += ticket.calls
                self._explicit_free_minor += ticket.minor_amount
            elif target == "unknown_pending":
                self._unknown_calls += ticket.calls
                self._unknown_minor += ticket.minor_amount
            elif target == "aborted":
                self._attempts -= ticket.calls
                self._gross_reserved_minor -= ticket.minor_amount
            else:
                raise ValueError(f"未知结算状态：{target!r}")
            return True

    def charge(self, n: int = 1) -> None:
        """向后兼容的一步式扣费接口（等价于预留后立即确认实扣）。"""
        ticket = self.reserve(n)
        ticket.confirm()


# ── 供应商 ──────────────────────────────────────────────────────────────

def _pick(d: Any, *keys, default=None):
    if not isinstance(d, dict):
        return default
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return default


def _find_notes(obj: Any, depth: int = 0) -> list:
    """在返回 JSON 里找「笔记列表」：一个 list，元素是带 note_id/id 且带 title/desc 的 dict。"""
    if depth > 6:
        return []
    if isinstance(obj, list):
        def is_note(x):
            if not isinstance(x, dict):
                return False
            card = _card(x)
            return _pick(card, "note_id", "id") is not None and _pick(card, "title", "desc", "display_title", "content") is not None
        hits = [x for x in obj if is_note(x)]
        if hits:
            return hits                     # 只回认得出的笔记：列表里混进的广告位 / 非 dict 元素不再让 normalize_note 崩
        for x in obj:
            r = _find_notes(x, depth + 1)
            if r:
                return r
        return []
    if isinstance(obj, dict):
        for k in ("items", "notes", "note_list", "data", "result", "list"):
            if k in obj:
                r = _find_notes(obj[k], depth + 1)
                if r:
                    return r
        for v in obj.values():
            r = _find_notes(v, depth + 1)
            if r:
                return r
    return []


def _card(x: dict) -> dict:
    """笔记本体可能包在 note_card（web 端）或 note（app_v2 的 items[].note）里；都不是就是它自己。"""
    for k in ("note_card", "note"):
        if isinstance(x.get(k), dict):
            return x[k]
    return x


def normalize_note(n: dict, keyword: str, category: str, sort_type: str) -> dict:
    card = _card(n)
    user = _pick(card, "user", "author", default={}) or {}
    inter = _pick(card, "interact_info", "interactions", default={}) or {}
    def num(*ks):
        v = _pick(inter, *ks) if inter else None
        if v is None:
            v = _pick(card, *ks, default=0)
        t = str(v).replace(",", "").replace("+", "").strip()
        try:
            if t.endswith("万"):
                return int(float(t[:-1]) * 10000)
            if t.endswith("w") or t.endswith("W"):
                return int(float(t[:-1]) * 10000)
            return int(float(t or 0))
        except ValueError:
            return 0
    return {"note_id": str(_pick(card, "note_id", "id", default="")), "keyword": keyword, "category": category, "sort_type": sort_type,
            "title": str(_pick(card, "title", "display_title", default="") or ""), "body": str(_pick(card, "desc", "content", "body", default="") or ""),
            "note_type": str(_pick(card, "type", "note_type", default="") or ""),
            "author": str(_pick(user, "nickname", "nick_name", "name", default="") or ""),
            "author_id": str(_pick(user, "user_id", "id", default="") or ""),
            "liked": num("liked_count", "like_count", "likes"), "collected": num("collected_count", "collect_count"),
            "comments": num("comment_count", "comments_count"), "shares": num("shared_count", "share_count"),
            "publish_time": _pick(card, "time", "publish_time", "create_time"), "raw": n}


TEXT_KEYS = ("desc", "content", "note_text")


def _detail_text(raw: Any, note_id: str) -> tuple:
    """详情返回里这篇笔记的（标题, 正文）。没有公开 schema，所以整棵树找带 desc / content 的 dict：id 对得上的优先，其次正文最长的。
    10-08 实跑确认：正文在 data.data[0].note_list[0].desc（同层 id = 本篇）；同层的 share_info.content、mini_program_info.desc
    是截到 60 字的分享文案、不带 id，靠 id 优先才不会拿错。找不到返回 ("", "")。"""
    cands = []

    def walk(x: Any, depth: int) -> None:
        if depth > 8:
            return
        if isinstance(x, dict):
            body = next((x[k] for k in TEXT_KEYS if isinstance(x.get(k), str) and x[k].strip()), "")
            if body:
                own = str(_pick(x, "note_id", "id", default="") or "") == note_id
                cands.append((own, len(body), str(_pick(x, "title", "display_title", default="") or ""), body))
            for v in x.values():
                walk(v, depth + 1)
        elif isinstance(x, list):
            for v in x[:50]:
                walk(v, depth + 1)

    walk(raw, 0)
    if not cands:
        return "", ""
    _, _, title, body = max(cands, key=lambda c: (c[0], c[1]))
    return title, body


def _as_int(v: Any) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _search_business_error(raw: Any) -> str:
    """搜索返回 HTTP 200 但业务上报错时说明哪里错；没报错返回 ""。只在这页一条笔记都没认出来时才查（认得出笔记就照常用）。
    顶层 code 有值且不是 200、或 success=false；里层 data.success=false、或 data 没说 success 而 data.code 不是 0 / 200。
    （TikHub 成功时是 {code: 200, data: {code: 0, success: true, data: {items…}}}；详情接口已见过 code 200 外壳包着上游失败。）"""
    if not isinstance(raw, dict):
        return "返回不是 JSON 对象"
    if raw.get("code") is not None and _as_int(raw["code"]) != 200:
        return f"code={raw['code']}"
    if raw.get("success") is False:
        return "success=false"
    data = raw.get("data")
    if isinstance(data, dict):
        if data.get("success") is False:
            return "data.success=false"
        if data.get("success") is not True and data.get("code") is not None and _as_int(data["code"]) not in (0, 200):
            return f"data.code={data['code']}"
    return ""


# 只认整个键名或常见后缀：裸子串会误伤 author（含 auth）、design（含 sign）这类字段，整块换成 ***，形状漂移时正好丢掉要看的结构
_SECRETISH = re.compile(r"^(auth|authorization|proxy[_-]?authorization|cookies?|set[_-]?cookie|sign|key|search_?id|(?:search_?)?session_?id)$"
                        r"|(token|secret|signature|passw(or)?d|api[_-]?key|access[_-]?key|secret[_-]?key)$", re.I)


def _masked(obj: Any, api_key: str = "", depth: int = 0) -> Any:
    """原始返回脱敏后再进报错信息 / 产物：像密钥的字段值换成 ***，回显里的 API key 也换掉。"""
    if depth > 12:
        return "…"
    if isinstance(obj, dict):
        return {k: ("***" if _SECRETISH.search(str(k)) and obj[k] not in (None, "") else _masked(obj[k], api_key, depth + 1)) for k in obj}
    if isinstance(obj, list):
        return [_masked(x, api_key, depth + 1) for x in obj]
    if isinstance(obj, str) and api_key and api_key in obj:
        return obj.replace(api_key, "***")
    return obj


_EMAILISH = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_ERR_TEXT_MAX = 160          # 每个字段最多留几个字
_ERR_BODY_READ = 8192        # 报错返回体最多读几个字节


def _err_text(v: Any, api_key: str = "") -> str:
    s = " ".join(str(v).split())
    if api_key and api_key in s:
        s = s.replace(api_key, "***")
    s = _EMAILISH.sub("***@***", s)
    return s if len(s) <= _ERR_TEXT_MAX else s[:_ERR_TEXT_MAX] + "…"


def _http_error_excerpt(body: bytes, api_key: str = "") -> str:
    """报错返回体只留 code / message（含 message_zh）和 FastAPI 422 的第一条 loc / msg；脱敏（API key、邮箱）、截短。
    params、router、request 回显、账户字段一律不留：报告会进公开的 Actions 日志。不是 JSON 的（如 Cloudflare 页面）只记长度。"""
    if not body:
        return ""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return f"返回不是 JSON（{len(body)} 字节）" if len(body) < _ERR_BODY_READ else f"返回不是 JSON（超过 {_ERR_BODY_READ} 字节，只读了这么多）"
    parts: list = []
    for box in (data, data.get("detail") if isinstance(data, dict) else None):
        if isinstance(box, dict):
            for k in ("code", "message", "message_zh", "msg"):
                if box.get(k) not in (None, "") and not isinstance(box.get(k), (dict, list)):
                    parts.append(f"{k}={_err_text(box[k], api_key)}")
        elif isinstance(box, str) and box.strip() and box is not data:          # detail 是一句话（如鉴权失败）
            parts.append(f"detail={_err_text(box, api_key)}")
        elif isinstance(box, list) and box and isinstance(box[0], dict):        # FastAPI 参数校验（422）：detail 是列表
            first = box[0]
            loc = ".".join(str(x) for x in first.get("loc") or [] if isinstance(x, (str, int))) if isinstance(first.get("loc"), list) else ""
            msg = first.get("msg") if isinstance(first.get("msg"), (str, int)) else ""
            parts.append(f"loc={_err_text(loc, api_key)} msg={_err_text(msg, api_key)}")
    return "；".join(dict.fromkeys(parts)) or f"返回里没有 code / message（{len(body)} 字节）"


def _detail_diagnostic(raw: Any, api_key: str = "") -> Any:
    """详情诊断只留结构和状态值；先脱敏，再缩减，正文、昵称和未知字段的值不进诊断产物。"""
    safe = _masked(raw, api_key)

    def shape(obj: Any, key: str = "", depth: int = 0) -> Any:
        if depth > 8:
            return "…"
        if isinstance(obj, dict):
            return {k: shape(v, str(k), depth + 1) for k, v in obj.items()}
        if isinstance(obj, list):
            return [shape(v, depth=depth + 1) for v in obj[:3]]
        if obj is None or isinstance(obj, bool):
            return obj
        if key in {"code", "status", "status_code"} and isinstance(obj, (int, float)):
            return obj
        if obj == "***":
            return obj
        if isinstance(obj, str):
            return {"type": "str", "chars": len(obj)}
        return {"type": type(obj).__name__}

    return shape(safe)


def _key_skeleton(obj: Any, depth: int = 0) -> Any:
    """S-18 探针：只留键名和值的类型 / 长度。键名不像字段名（中文、长 id、带符号）的换成占位，免得把 id 当键名的映射带出来。"""
    if depth > 8:
        return "…"
    if isinstance(obj, dict):
        out: dict = {}
        for k, v in obj.items():
            name = _probe_key_name(k)
            if name in out:
                continue
            out[name] = _key_skeleton(v, depth + 1)
        return out
    if isinstance(obj, list):
        return {"list": len(obj), "first": _key_skeleton(obj[0], depth + 1)} if obj else {"list": 0}
    if obj is None or isinstance(obj, bool):
        return type(obj).__name__
    if isinstance(obj, str):
        return f"str({len(obj)})"
    return type(obj).__name__


def _public_keys(obj: Any, depth: int = 0) -> Any:
    """公开诊断用：键名照 S-18 探针换占位（像 id、中文、带符号的换成 <键>，撞名的只留第一个）；值原样，调用方先缩成类型 / 长度。"""
    if depth > 12:
        return "…"
    if isinstance(obj, dict):
        out: dict = {}
        for k, v in obj.items():
            name = _probe_key_name(k)
            if name not in out:
                out[name] = _public_keys(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [_public_keys(v, depth + 1) for v in obj]
    return obj


def _diag_hint(key: str) -> str:
    """报告、::warning:: / ::error:: 里指人去哪看诊断（2026-12-17，D-234 ROC1.0 审查）：Actions 只上传 summary.md 和
    公开诊断 diag.json（public_diagnostics），kept.json 留在 runner 上、跟着 job 删掉；本机跑 --raw 的 kept.json 里是同几份的完整版。"""
    return f"见公开诊断 diag.json 的 {key}，本机跑另见 kept.json"


def _app_session(root: Any) -> tuple[dict, str]:
    """app_v2 响应字段用驼峰，续页仍按 OpenAPI 传下划线。只读结果信封。"""
    obj = root
    for level in ("(顶层)", "data", "data.data"):
        if not isinstance(obj, dict):
            break
        for one, two in (("search_id", "search_session_id"), ("searchId", "sessionId")):
            if all(type(obj.get(k)) in (int, str) and obj[k] not in (0, "") for k in (one, two)):
                return {"search_id": str(obj[one]), "search_session_id": str(obj[two])}, level
        obj = obj.get("data")
    return {}, ""


_SESSION_KEYS = ("search_id", "search_session_id")


def _session_keys_at(obj: dict) -> dict:
    """这一层 dict 里有值的 search_id / search_session_id（可能只有其中一个）。"""
    return {k: str(obj[k]) for k in _SESSION_KEYS if isinstance(obj.get(k), (str, int)) and obj[k] not in ("", 0)}


def _session_path(obj: Any, path: str = "", depth: int = 0) -> str:
    """和 _find_session 走同一条路，回的是找到时那一层的键路径（只有键名和下标；像 id 的键名换成 <键>），报告里写「在哪找到的」。
    同 _find_session：两个键在同一层凑齐才算找到，只有其中一个的那层不报（S-18）。"""
    if depth == 0:
        _, layer = _app_session(obj)
        if layer:
            return layer
    if depth > 5:
        return ""
    if isinstance(obj, dict):
        if len(_session_keys_at(obj)) == len(_SESSION_KEYS):
            return path or "(顶层)"
        for k, v in obj.items():
            name = _probe_key_name(k)   # 键名照骨架一样换占位：路径会打进公开的 Actions 日志（Codex on #53）
            r = _session_path(v, f"{path}.{name}" if path else name, depth + 1)
            if r:
                return r
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:5]):
            r = _session_path(v, f"{path}[{i}]", depth + 1)
            if r:
                return r
    return ""


def _half_session(obj: Any, depth: int = 0) -> bool:
    """返回里有一层只有 search_id / search_session_id（或 app_v2 的 searchId / sessionId）其中一个、凑不成一对：
    _find_session 当没拿到；这里只给 session_stats 的 half_pair 计数，S-18 核验时和「一个都没有」分开看。"""
    if depth > 5:
        return False
    if isinstance(obj, dict):
        camel = [k for k in ("searchId", "sessionId") if type(obj.get(k)) in (int, str) and obj[k] not in (0, "")]
        if len(_session_keys_at(obj)) == 1 or len(camel) == 1:
            return True
        return any(_half_session(v, depth + 1) for v in obj.values())
    if isinstance(obj, list):
        return any(_half_session(v, depth + 1) for v in obj[:5])
    return False


def _find_session(obj: Any, depth: int = 0) -> dict:
    """搜索返回里的翻页会话：TikHub 要求第 2 页起回传首页给的 search_id / search_session_id（官方 OpenAPI 的「翻页说明」）。
    两个键要在同一层凑齐才算（和 _app_session 一个口径）：只拿到半对就当没拿到，不然第 2 页带着不全的参数发出去必然失败（S-18）。"""
    if depth == 0:
        pair, _ = _app_session(obj)
        if pair:
            return pair
    if depth > 5:
        return {}
    if isinstance(obj, dict):
        got = _session_keys_at(obj)
        if len(got) == len(_SESSION_KEYS):
            return got
        for v in obj.values():
            r = _find_session(v, depth + 1)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj[:5]:
            r = _find_session(v, depth + 1)
            if r:
                return r
    return {}


class TikHubClient:
    def __init__(self, api_key: Optional[str] = None, budget: Optional[Budget] = None, rps: float = 5.0, mock: bool = False):
        self.api_key = api_key or os.environ.get("TIKHUB_API_KEY", "")
        self.budget = budget or Budget(limit_usd=1.0)
        self.min_interval = 1.0 / max(rps, 0.1)
        self._last = 0.0
        self.mock = mock
        self._sessions: dict = {}          # (keyword, sort_type) → {search_id, search_session_id}，翻页时回传
        self.detail_samples: list = []     # 前 DETAIL_SAMPLES 份详情原始返回，进产物
        self.search_samples: list = []     # 前 SEARCH_SAMPLES 份「一条笔记都没认出来」的搜索返回（脱敏），进产物
        self.session_probes: list = []     # S-18：前 SESSION_PROBES 份「首页有笔记、却没找到翻页会话」的键名骨架，进产物
        # 有笔记的首页几次、其中拿到会话几次、在哪一层；half_pair = 没拿到的里面只找到半对（两个键缺一个）的次数
        self.session_stats: dict = {"first_pages": 0, "found": 0, "found_at": "", "half_pair": 0}
        if not self.api_key and not mock:
            raise RuntimeError("没有 TIKHUB_API_KEY")

    def _get(self, path: str, params: dict) -> dict:
        ticket = self.budget.reserve(1)
        if self.mock:
            ticket.confirm()
            return mock_search(params) if "search" in path else mock_detail(params)
        try:
            wait = self.min_interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            url = f"{TIKHUB_BASE}{path}?{urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})}"
            # TikHub 前面的 Cloudflare 按 UA 封 Python-urllib（Error 1010，403），必须自带 UA
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json", "User-Agent": USER_AGENT})
        except BaseException:
            ticket.abort_unsent()
            raise
        self._last = time.time()
        resp_headers = None
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                resp_headers = getattr(r, "headers", None)
                raw_bytes = r.read()
            data = json.loads(raw_bytes.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(_ERR_BODY_READ) if exc.fp is not None else b""
            except Exception:  # noqa: BLE001 — 读不到返回体就只报状态码
                body = b""
            err_headers = getattr(exc, "headers", None) or getattr(exc, "hdrs", None)
            charge_state = classify_http_error_charge(exc.code, body or b"", headers=err_headers)
            if charge_state == "explicit_free":
                ticket.release_free()
            elif charge_state == "confirmed":
                ticket.confirm()
            else:
                ticket.mark_unknown()
            try:
                excerpt = _http_error_excerpt(body or b"", self.api_key)
            except Exception:  # noqa: BLE001 — 摘要出错（如 3.11 下嵌套过深的 JSON 抛 RecursionError）也不能顶掉状态码
                excerpt = ""
            raise TikHubHTTPError(exc.code, excerpt, charge_state=charge_state) from None
        except BaseException:
            # 2xx 读取或解码失败时，响应头仍可能有供应商明确给出的计费结果。
            if ticket.active:
                if is_explicit_free_payload(None, headers=resp_headers):
                    ticket.release_free()
                elif is_explicit_charged_payload(None, headers=resp_headers):
                    ticket.confirm()
                else:
                    ticket.mark_unknown()
            raise
        if is_explicit_free_payload(None, headers=resp_headers):
            ticket.release_free()
        elif is_explicit_charged_payload(None, headers=resp_headers):
            ticket.confirm()
        elif is_explicit_free_payload(data):
            ticket.release_free()
        else:
            ticket.confirm()
        return data

    def has_session(self, keyword: str, sort_type: str) -> bool:
        return (keyword, sort_type) in self._sessions

    def search(self, keyword: str, page: int, sort_type: str, note_type: Optional[str]) -> tuple:
        params = {"keyword": keyword, "page": page, "sort_type": sort_type, "note_type": note_type}
        if page == 1:
            self._sessions.pop((keyword, sort_type), None)
        sess = self._sessions.get((keyword, sort_type))
        if page > 1 and sess:
            params.update(sess)
        raw = self._get(SEARCH_PATH, params)
        notes = _find_notes(raw)
        if not notes:
            self._keep_search_sample(keyword, page, sort_type, raw)
            # 业务码只在一条笔记都没认出来时才算数：真实外壳的里层 code 没钉过，认得出笔记的页不能因为它被扔掉
            bad = _search_business_error(raw)
            if bad:                                  # HTTP 200 的业务报错：当这页搜索失败（上层记错、不翻后面的页、全失败就红）
                raise SearchUnparseable(f"搜索业务报错（{bad}）：{json.dumps(_masked(raw, self.api_key), ensure_ascii=False)[:300]}")
        if not sess:
            found = _find_session(raw)
            if found:
                self._sessions[(keyword, sort_type)] = found
            if page == 1 and notes:
                self._note_session_probe(sort_type, len(notes), raw, bool(found))
        return notes, raw

    def _note_session_probe(self, sort_type: str, n_notes: int, raw: Any, found: bool) -> None:
        st = self.session_stats
        st["first_pages"] += 1
        if found:
            st["found"] += 1
            st["found_at"] = st["found_at"] or _session_path(raw)
            return
        if _half_session(raw):
            st["half_pair"] = st.get("half_pair", 0) + 1
        if len(self.session_probes) < SESSION_PROBES:
            self.session_probes.append({"page": 1, "sort_type": sort_type, "notes": n_notes, "skeleton": _key_skeleton(raw)})

    def _keep_search_sample(self, keyword: str, page: int, sort_type: str, raw: Any) -> None:
        if len(self.search_samples) < SEARCH_SAMPLES:
            self.search_samples.append({"keyword": keyword, "page": page, "sort_type": sort_type, "raw": _masked(raw, self.api_key)})

    def detail(self, note_id: str, note_type: str = "") -> tuple:
        """返回 ({title, desc}, 原始返回)；解析不出正文抛 DetailUnparseable（这次请求已计费）。"""
        raw = self._get(DETAIL_PATH, {"note_id": note_id})
        diagnostic = _detail_diagnostic(raw, self.api_key)
        if len(self.detail_samples) < DETAIL_SAMPLES:
            self.detail_samples.append({"note_id": note_id, "raw": diagnostic})
        title, body = _detail_text(raw, note_id)
        if not body:
            raise DetailUnparseable(f"详情里找不到正文（返回结构）：{json.dumps(diagnostic, ensure_ascii=False)[:300]}")
        return {"title": title, "desc": body}, raw


# ── mock 供应商（测试与 dry-run 用，不联网、不花钱）────────────────────────

def mock_search(params: dict) -> dict:
    kw, page, sort_type = params.get("keyword", "x"), int(params.get("page", 1)), params.get("sort_type", "general")
    base = 1000 if sort_type == "popularity_descending" else 30
    notes = []
    for i in range(20):
        import hashlib
        nid = "m" + hashlib.sha256(f"{kw}|{sort_type}|{page}|{i}".encode("utf-8")).hexdigest()[:10]
        notes.append({"note_id": nid, "title": f"{kw}第{page * 20 + i}天，说说感受", "desc": f"关于{kw}的一条摘要，讲了自己昨天在药店的经历，有点想问大家。",
                      "user": {"nickname": f"用户{i}"}, "interact_info": {"liked_count": base - i * 3, "collected_count": i, "comment_count": i % 7}, "type": "normal"})
    # 假供应商也给翻页会话，并把本次请求带没带会话参数原样回显（测试用）
    return {"code": 200, "data": {"items": notes, "search_id": f"sid-{kw}-{sort_type}", "search_session_id": f"ssid-{kw}-{sort_type}"},
            "echo": {"search_id": params.get("search_id"), "search_session_id": params.get("search_session_id"), "page": page}}


def mock_detail(params: dict) -> dict:
    return {"code": 200, "data": {"note": {"note_id": params.get("note_id"), "title": "全文标题",
            "desc": "早起第12天，写两句。昨天在便利店看到无糖茶就买了一瓶试试。喝了几口有点苦，不确定能坚持多久。有几次忘了定闹钟，睡过头还是挺懊恼的。大家试过吗？"}}}


# ── 一次运行 ──────────────────────────────────────────────────────────────

@dataclass
class RunReport:
    started: str
    calls: int = 0
    spent_usd: float = 0.0
    searched: int = 0
    candidates: int = 0
    duplicates: int = 0
    triaged_kept: int = 0          # 分诊通过（还没取全文 / 打标）
    fetched: int = 0
    dropped_short: int = 0         # 分诊通过、取了全文仍太短而丢弃
    judged: int = 0                # 打标入账本
    per_category: dict = field(default_factory=dict)
    stopped_reason: str = ""
    errors: list = field(default_factory=list)      # [(哪一步, 错误)]：单条失败不中止整次运行
    search_attempts: int = 0       # 发出的搜索请求数（含失败的）；searched 只数成功的
    processed: int = 0             # 走进分诊 / 取全文 / 打标的笔记数（含失败的）
    note_errors: int = 0
    detail_failed: int = 0         # 取全文失败的篇数（请求报错或解析不出正文；计在 note_errors 里）
    detail_unparseable: int = 0    # 其中返回里找不到正文的篇数（同一趟再碰到不再取）
    detail_given_up: int = 0       # 其中连续 DETAIL_GIVE_UP_RUNS 趟都取不到、这一趟记进 seen 不再取的篇数
    given_up_ids: list = field(default_factory=list)   # 上面那几篇的 note_id（报告的出错列表里标出来：它们进了 seen）
    detail_samples: list = field(default_factory=list)
    search_samples: list = field(default_factory=list)
    session_probes: list = field(default_factory=list)   # S-18 探针：键名骨架（见 SESSION_PROBES）
    session_stats: dict = field(default_factory=dict)    # S-18：有笔记的首页几次、其中拿到翻页会话几次、在哪一层
    warnings: list = field(default_factory=list)    # 不至于红、但要人看一眼的（某品类搜了几页一条笔记都没认出来）
    systemic_failure: str = ""     # 全部搜索或全部笔记都失败：供应商 / Jev 挂了或密钥失效，脚本要让 job 红
    kept_notes: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    # Task F：将尝试、预留、明确免单、结果未知（待核）、供应商确认实扣、有效入库及币种彻底分开
    finished: str = ""
    provider: str = "tikhub"
    currency: str = "USD"
    attempts: int = 0
    reserved: float = 0.0
    reserved_calls: int = 0
    explicit_free: int = 0
    explicit_free_released: float = 0.0
    unknown_pending: int = 0
    unknown_pending_spend: float = 0.0
    confirmed_calls: int = 0
    confirmed_spend: float = 0.0
    kept_items: int = 0

    def spend_ledger(self, cfg: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        return build_spend_ledger(self, cfg)


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"seen": {}, "monthly": {}}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def _settle_detail_fail(state: dict, seen: dict, unparseable: dict, fetched_ok: set, rep: RunReport, counted: bool) -> None:
    """一趟跑完后更新 state["detail_fail"]（note_id → {runs, at}），连续就是靠这里的清和加：
      · 清（不管这一趟算不算数）：已经有了结局、进了 seen 的（入账本 / 分诊拒绝 / 太短）；
        这一趟取到过全文的（fetched_ok，含取到之后 Jev 没判成 / 报错、没进 seen 的）—— 正文取得到，连续就断了；
      · counted 为假（这一趟一篇全文都没取到，或连续 DETAIL_PROBE 篇取全文失败整次停了）不加：分不清是这一篇的事还是详情接口的事，
        已有的计数除了第一条清掉的都原样留着；
      · 算数的趟里返回里找不到正文的（unparseable）runs + 1，到 DETAIL_GIVE_UP_RUNS 就记进 seen（why = detail_unparseable），
        以后不再分诊、不再取全文；同一趟先取到过全文（fetched_ok）的不加（第一条已经清了）；
      · 这一篇这一趟只碰到请求层报错（超时 / 5xx，不在 unparseable 里）：不加也不清。"""
    fails = state.get("detail_fail")
    if not isinstance(fails, dict):
        fails = state["detail_fail"] = {}
    for nid in [k for k in fails if k in seen or k in fetched_ok]:
        del fails[nid]
    if not counted:
        return
    for nid, where in unparseable.items():
        if nid in fetched_ok:                           # 同一趟先取到过（Jev 没判成）、再碰到时取不到：这一趟不算「取不到」
            continue
        prev = fails.get(nid)
        runs = (prev.get("runs") if isinstance(prev, dict) and isinstance(prev.get("runs"), int) else 0) + 1
        if runs >= DETAIL_GIVE_UP_RUNS:
            seen[nid] = {"cat": where["cat"], "kw": where["kw"], "at": rep.started, "kept": False, "why": "detail_unparseable"}
            fails.pop(nid, None)
            rep.detail_given_up += 1; rep.given_up_ids.append(nid)
        else:
            fails[nid] = {"runs": runs, "at": rep.started}


def triage_state(n: dict, category: str) -> dict:
    return {"说明": "下面是小红书搜索结果页上的一条笔记，只有标题、摘要和作者昵称。只根据文字判断。",
            "品类": category, "关键词": n["keyword"], "标题": n["title"] or "（无）", "摘要": n["body"][:400] or "（无）", "作者昵称": n["author"] or "（无）"}


def _process_note(n: dict, name: str, cfg: dict, provider: TikHubClient, jev: JevClient, triage_bank: Bank, fq_bank: Bank,
                  rep: RunReport, stats: dict, keep_voices: set, min_chars: int) -> str:
    """一条候选从分诊到入账本。返回结局：triage_reject / short / kept。抛 BudgetExceeded 由上层停整次运行；其它异常由上层记错继续。
    Jev 缺答 / 答案不在选项里 → JevIncomplete（上层记错、不进 seen，下次重判）：不能把「没判成」当成「分诊拒绝」或「判完了」。"""
    tr = judge_state(jev, triage_bank, n["note_id"], triage_state(n, name), subject_type="external_note")
    it = tr.items
    on_topic, voice = it.get("on_topic") or {}, it.get("voice") or {}
    # 判成了的那一题已经足以拒绝（on_topic 判成不是「是」，或 voice 判成不留的视角）就是拒绝，另一题缺不缺都一样
    if ((on_topic.get("invalid_reason") not in JEV_INCOMPLETE and on_topic.get("answer") != "是")
            or (voice.get("invalid_reason") not in JEV_INCOMPLETE and voice.get("answer") not in keep_voices)):
        return "triage_reject"
    bad = _incomplete(it, ("on_topic", "voice"))
    if bad:                                             # 判成的那题说「留」、另一题没判成：这篇没判成，下次重判
        raise JevIncomplete(f"分诊没判成（{', '.join(bad)}）")
    bad = _incomplete(it)                               # 留下的四题都要入账本 / 外部笔记表：取全文（付费）之前就查
    if bad:
        raise JevIncomplete(f"分诊没判成（{', '.join(bad)}）")
    n["triage"] = {k: v["answer"] for k, v in it.items()}
    # 一律取全文：搜索页的摘要被 TikHub 截在 60 字，拿摘要打 fq 等于只看半句话（10-08 首跑 200 篇全是 60 字片段）
    try:
        full, _ = provider.detail(n["note_id"], n["note_type"])
    except BudgetExceeded:
        raise
    except DetailFailed:
        stats["detail_calls"] += 1                      # 每品类每次的全文上限按已发请求数算（含失败 / 太短的），plan() 的最坏花费才成立
        raise
    except Exception as exc:  # noqa: BLE001 — 请求层的错（401 / 5xx / 超时）也算取全文失败，参与连续失败计数
        stats["detail_calls"] += 1
        raise DetailFailed(f"取全文失败：{type(exc).__name__}: {exc}") from exc
    stats["detail_calls"] += 1
    rep.fetched += 1; stats["fetched"] += 1
    n["title"] = str(full.get("title") or n["title"])
    n["body"] = str(full["desc"])
    rep.triaged_kept += 1; stats["triaged"] += 1        # 取全文之后才计，预算在取全文时用完的那条不算「分诊通过」，报告四列对得上
    if len(n["body"]) < min_chars:
        rep.dropped_short += 1; stats["short"] += 1
        return "short"
    raw_text = f"标题：{n['title']}\n正文：{n['body']}" if n["title"] else n["body"]
    jr = judge_note(jev, fq_bank, n["note_id"], raw_text, title_extraction="markers", subject_type="external_note")
    bad = _incomplete(jr.items)
    if bad:                                             # 全文这次已付费；下次重取一次（0.01 美元），总比账本里留一篇缺题的、被 known_ids 当成写齐强
        raise JevIncomplete(f"fq 打标没判成 {len(bad)} 题（{', '.join(bad[:5])}）")
    rep.rows.extend(ledger_rows(jr, fq_bank, run_tag="external"))
    rep.rows.extend(ledger_rows(tr, triage_bank, run_tag="external"))
    n["fq"] = {k: v.get("answer") for k, v in jr.items.items()}
    n.pop("raw", None)
    rep.kept_notes.append(n); rep.judged += 1
    stats["kept"] += 1; stats["judged"] += 1
    return "kept"


def run_once(cfg: dict, provider: TikHubClient, jev: JevClient, triage_bank: Bank, fq_bank: Bank, state: dict,
             known_ids: Optional[set] = None, dry_run: bool = False, deadline: Optional[float] = None,
             clock: Callable[[], float] = time.monotonic) -> RunReport:
    """一次运行。纪律：
      · seen 只在一条笔记有了结局（分诊拒绝 / 太短 / 入账本）之后才写；因上限、预算、报错而没看的不写，下次还会看。
        例外：取全文返回里找不到正文的，同一趟换个关键词再碰到不再取；连续 DETAIL_GIVE_UP_RUNS 个算数的趟都这样就记进 seen
        （算数 = 这一趟取到过至少一篇全文、且没被 DETAIL_PROBE 整次停；取到过一次全文或进了 seen 就清零，算不算数都清；规则见 _settle_detail_fail）。
      · dry_run 不写 seen、不调 Jev、不取全文，只数候选。
      · 每次 / 每月上限到了整个品类停搜（不再逐页付费）；预算到了整次运行停；连续 JEV_PROBE 篇 Jev 失败或没判成也整次停
        （JevDown：一篇都没入账本就记 systemic_failure、job 红）。
      · deadline（clock() 的截止读数，默认 time.monotonic）：每页搜索前、每条笔记前各查一次，到点抛 DeadlineReached，
        走预算用完那条收尾路径（stopped_reason 写明、产物和 state 照常写出）；None = 不设。
      · 单条笔记或单页搜索的异常记进 rep.errors 继续跑；意外异常也不丢产物，写进 stopped_reason。"""
    rep = RunReport(
        started=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        provider=str((cfg or {}).get("provider") or "tikhub").strip() or "tikhub",
        currency=provider.budget.currency,
    )
    month = rep.started[:7]
    keep_voices = set(cfg.get("keep_voices") or ["普通用户"])
    per_run_cap = int(cfg.get("max_keep_per_category_per_run", 40))
    per_month_cap = int(cfg.get("max_keep_per_category_per_month", 160))
    min_chars = int(cfg.get("min_body_chars", 60))
    seen = state.setdefault("seen", {})
    monthly = state.setdefault("monthly", {}).setdefault(month, {})
    known_ids = known_ids or set()

    def err(where: str, exc: Exception, stats: dict) -> None:
        rep.errors.append((where, f"{type(exc).__name__}: {exc}"))
        stats["errors"] += 1

    def check_deadline() -> None:
        if deadline is not None and clock() >= deadline:
            raise DeadlineReached("到了这次运行的截止时间（--deadline-min），整次停：已拿到的产物和 state 照常写出，没看的下次再看")

    detail_streak = 0                                   # 连续取全文失败的篇数；有一篇取到就清零
    jev_streak = 0                                      # 连续 Jev 失败 / 没判成的篇数；有一篇分诊判成就清零（JEV_PROBE）
    unparseable: dict = {}                              # 这一趟取全文返回里找不到正文的：note_id → {cat, kw}
    fetched_ok: set = set()                             # 这一趟取到过全文、之后出错没进 seen 的（Jev 没判成 / 报错）：清掉 detail_fail
    endpoint_down = jev_down = False
    try:
        for cat in cfg.get("categories") or []:
            name = cat["name"]
            stats = rep.per_category.setdefault(name, {"searched": 0, "candidates": 0, "triaged": 0, "kept": 0, "fetched": 0,
                                                       "short": 0, "judged": 0, "errors": 0, "detail_calls": 0})
            if monthly.get(name, 0) >= per_month_cap:
                stats["note"] = "本月上限已到"; continue

            def cap_reached() -> bool:
                return stats["detail_calls"] >= per_run_cap or monthly.get(name, 0) >= per_month_cap

            done = False
            for kw in cat.get("keywords") or []:
                for sort_type in cfg.get("sorts") or ["general"]:
                    for page in range(1, int(cfg.get("pages_per_sort", 1)) + 1):
                        if cap_reached():
                            done = True; break
                        check_deadline()                                # 付费搜索之前：到点就不再翻页
                        if page > 1 and not provider.has_session(kw, sort_type):
                            # 没有首页给的翻页会话就不花钱翻页：TikHub 会把它当新搜索返回首页等价结果
                            err(f"search {kw}/{sort_type}/p{page}", RuntimeError("首页没有返回 search_id / search_session_id，跳过翻页"), stats); break
                        try:
                            notes, _ = provider.search(kw, page, sort_type, cfg.get("note_type"))
                        except BudgetExceeded:
                            raise
                        except Exception as exc:  # noqa: BLE001 — 供应商一页失败不中止整次运行；这个关键词×排序余下的页也不翻
                            rep.search_attempts += 1
                            err(f"search {kw}/{sort_type}/p{page}", exc, stats); break
                        rep.search_attempts += 1
                        rep.searched += 1; stats["searched"] += 1
                        if not notes:
                            break                                       # 这页一条笔记都没认出来：后面的页也不花钱翻
                        for raw in notes:
                            if not isinstance(raw, dict):
                                continue
                            n = normalize_note(raw, kw, name, sort_type)
                            if not n["note_id"]:
                                continue
                            rep.candidates += 1; stats["candidates"] += 1          # 搜到的页整页计数，报告里看得到规模
                            if n["note_id"] in seen or n["note_id"] in known_ids or n["note_id"] in unparseable:
                                rep.duplicates += 1; continue                   # unparseable：这一趟取过、返回里没有正文，不再分诊、不再付费
                            if dry_run:
                                continue
                            if cap_reached():
                                done = True; continue                               # 到上限：本页剩下的只数不看，也不进 seen
                            check_deadline()                            # 分诊 / 取全文之前：到点这条不看、不进 seen
                            rep.processed += 1
                            fetched_before = rep.fetched
                            try:
                                outcome = _process_note(n, name, cfg, provider, jev, triage_bank, fq_bank, rep, stats, keep_voices, min_chars)
                            except BudgetExceeded:
                                raise
                            except Exception as exc:  # noqa: BLE001 — 这条不进 seen，下次再看
                                rep.note_errors += 1; err(n["note_id"], exc, stats)
                                if isinstance(exc, DetailFailed):
                                    rep.detail_failed += 1; detail_streak += 1
                                    if isinstance(exc, DetailUnparseable):
                                        unparseable[n["note_id"]] = {"cat": name, "kw": kw}
                                    if detail_streak >= DETAIL_PROBE:
                                        raise DetailEndpointDown(f"连续 {DETAIL_PROBE} 篇取全文失败（TikHub 详情接口报错或返回里找不到正文），整次停；"
                                                                 f"返回结构{_diag_hint('detail_samples')}")
                                elif rep.fetched > fetched_before:
                                    detail_streak = 0                       # 全文取到了、是后面 Jev 没判成：详情接口是好的
                                    fetched_ok.add(n["note_id"])            # 这一篇正文取得到：detail_fail 的连续断了
                                if isinstance(exc, (JevError, JevIncomplete)):
                                    jev_streak += 1
                                    if jev_streak >= JEV_PROBE:
                                        raise JevDown(f"连续 {JEV_PROBE} 篇 Jev 调用失败或没判成（密钥失效、限流或模型改名），整次停；"
                                                      f"最后一篇：{type(exc).__name__}: {str(exc)[:200]}")
                                elif isinstance(exc, DetailFailed) or rep.fetched > fetched_before:
                                    jev_streak = 0                          # 走到了取全文 = 分诊判成了：Jev 是好的
                                continue
                            jev_streak = 0
                            seen[n["note_id"]] = {"cat": name, "kw": kw, "at": rep.started, "kept": outcome == "kept", "why": outcome}
                            if outcome != "triage_reject":
                                detail_streak = 0
                            if outcome == "kept":
                                monthly[name] = monthly.get(name, 0) + 1
                        if done:
                            break
                    if done:
                        break
                if done:
                    break
            if stats["detail_calls"] >= per_run_cap:
                stats["note"] = "本次上限已到"
            elif monthly.get(name, 0) >= per_month_cap:
                stats["note"] = "本月上限已到"
    except BudgetExceeded as exc:
        rep.stopped_reason = str(exc)
    except DetailEndpointDown as exc:
        rep.stopped_reason = str(exc); endpoint_down = True
        if rep.fetched == 0:                            # 一篇全文都没取到才算系统性故障（job 红）；中途断掉只告警，已取到的照常入库
            rep.systemic_failure = str(exc)
    except JevDown as exc:
        rep.stopped_reason = str(exc); jev_down = True   # 是否记 systemic_failure 见函数末尾
    except Exception as exc:  # noqa: BLE001 — 意外异常也要把已花钱拿到的产物和 state 写出去
        rep.stopped_reason = f"异常中止：{type(exc).__name__}: {exc}"
    rep.detail_unparseable = len(unparseable)
    _settle_detail_fail(state, seen, unparseable, fetched_ok, rep, counted=rep.fetched > 0 and not endpoint_down)
    rep.finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
    b = provider.budget
    rep.currency = b.currency
    rep.attempts = b.attempts
    rep.reserved = b.reserved
    rep.reserved_calls = b.reserved_calls
    rep.explicit_free = b.explicit_free
    rep.explicit_free_released = b.explicit_free_released
    rep.unknown_pending = b.unknown_pending
    rep.unknown_pending_spend = b.unknown_pending_spend
    rep.confirmed_calls = b.confirmed_calls
    rep.confirmed_spend = b.confirmed_spend
    rep.kept_items = len(rep.kept_notes)
    rep.calls = b.calls
    rep.spent_usd = b.confirmed_spend if b.currency == "USD" else 0.0
    rep.detail_samples = list(provider.detail_samples)
    rep.search_samples = list(getattr(provider, "search_samples", []))
    rep.session_probes = list(getattr(provider, "session_probes", []))
    rep.session_stats = dict(getattr(provider, "session_stats", {}) or {})
    for name, s in rep.per_category.items():
        if s["candidates"]:
            continue
        if s["searched"] >= 2:
            rep.warnings.append(f"{name}：搜了 {s['searched']} 页，一条笔记都没认出来（关键词失效，或 TikHub 搜索返回格式变了；返回结构{_diag_hint('search_samples')}）")
        elif s["searched"] == 0 and s["errors"]:
            rep.warnings.append(f"{name}：搜索全部出错（{s['errors']} 处），这个品类本次一条没搜到")
    # 单条失败继续跑是为了不丢一整周；但「全部失败」是系统性故障（密钥失效 / 供应商或 Jev 挂了），不能悄悄绿着
    if rep.search_attempts and rep.searched == 0:
        rep.systemic_failure = f"{rep.search_attempts} 次搜索请求全部失败：TikHub 不可用、业务报错或 TIKHUB_API_KEY 失效"
    elif rep.searched and rep.candidates == 0:
        # 每页都「成功」却一条都没认出来：几十页全是真空结果不现实，多半是返回格式变了或外壳 200 里包着上游失败；白付搜索费还一直绿着
        rep.systemic_failure = rep.systemic_failure or (f"{rep.searched} 页搜索都没认出一条笔记：TikHub 搜索返回格式变了或业务报错"
                                                        f"（返回结构{_diag_hint('search_samples')}）")
    elif rep.processed and rep.note_errors == rep.processed:
        rep.systemic_failure = rep.systemic_failure or f"{rep.processed} 条笔记的分诊 / 取全文 / 打标全部失败：Jev 或 TikHub 详情接口不可用"
    if jev_down and rep.judged == 0:                    # Jev 连续失败整次停、一篇都没入账本：系统性故障（job 红）；中途断掉只告警，已判完的照常入库
        rep.systemic_failure = rep.systemic_failure or rep.stopped_reason
    return rep


# 发帖时间从 note_id 解（J-17，TV D-138）：小红书 note_id 是 24 位十六进制，前 8 位就是发帖时刻的 unix 秒。
# 和 TV librarian/external.py 的 posted_at、写作台发牌各自现解是同一个口径；以前 external_notes.publish_time 整列是空的（TikHub 搜索页不给）。
# 解出来的时刻早于小红书上线（2013 年）或晚于这次抓取 1 天以上，就当 id 规则变了，不写（留 NULL），不写一个错的时间进表。
_PUBLISH_FLOOR = datetime(2013, 1, 1, tzinfo=timezone.utc).timestamp()
_PUBLISH_SLACK_S = 86400


def publish_time_from_note_id(note_id: Any, fetched_at: Optional[str] = None) -> Optional[str]:
    """note_id 前 8 位十六进制 → 发帖时刻（UTC，ISO 8601 到秒，和 fetched_at 同格式）。解不出或不在合理范围 → None。"""
    head = str(note_id or "")[:8]
    if len(head) != 8 or any(c not in "0123456789abcdefABCDEF" for c in head):
        return None
    ts = int(head, 16)
    try:
        ceiling = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00")).timestamp() if fetched_at else time.time()
    except ValueError:
        ceiling = time.time()
    if ts < _PUBLISH_FLOOR or ts > ceiling + _PUBLISH_SLACK_S:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _publish_time(n: dict, fetched_at: str) -> Optional[str]:
    """平台给了就照存（不推算、不改格式）；没给（None / 空串）才从 note_id 解。"""
    given = n.get("publish_time")
    if given is not None and str(given).strip():
        return str(given)
    return publish_time_from_note_id(n.get("note_id"), fetched_at)


def external_note_rows(kept: list, run_id: str, fetched_at: Optional[str] = None) -> list:
    """给 truth_vault.external_notes（migrations/notes_v1_18）的行。fetched_at 显式带上，SQL 路径与 PostgREST 路径冲突更新时口径一样。
    publish_time：平台给了照存，没给就从 note_id 解（J-17）。"""
    fetched_at = fetched_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    return [{"note_id": n["note_id"], "platform": "xiaohongshu", "category": n["category"], "keyword": n["keyword"], "sort_type": n["sort_type"],
             "title": n["title"], "body": n["body"], "author": n["author"], "author_id": n["author_id"],
             "liked": n["liked"], "collected": n["collected"], "comments": n["comments"], "shares": n["shares"],
             "publish_time": _publish_time(n, fetched_at), "voice": (n.get("triage") or {}).get("voice"),
             "ad_like": (n.get("triage") or {}).get("ad_like") == "是", "has_product": (n.get("triage") or {}).get("has_product") == "是",
             "run_id": run_id, "source": "tikhub", "fetched_at": fetched_at} for n in kept]


def rows_to_sql_external(rows: list, batch: int = 100) -> str:
    if not rows:
        return "-- no rows\n"
    cols = ["note_id", "platform", "category", "keyword", "sort_type", "title", "body", "author", "author_id", "liked", "collected",
            "comments", "shares", "publish_time", "voice", "ad_like", "has_product", "run_id", "source", "fetched_at"]
    def lit(v):
        if v is None: return "NULL"
        if isinstance(v, bool): return "TRUE" if v else "FALSE"
        if isinstance(v, (int, float)): return repr(v)
        return "'" + str(v).replace("'", "''") + "'"
    out = []
    for i in range(0, len(rows), batch):
        vals = ",\n".join("(" + ", ".join(lit(r.get(c)) for c in cols) + ")" for r in rows[i:i + batch])
        upd = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c != "note_id")
        out.append(f"INSERT INTO truth_vault.external_notes ({', '.join(cols)}) VALUES\n{vals}\nON CONFLICT (note_id) DO UPDATE SET {upd};\n")
    return "\n".join(out)


# ── 分项费用账本与跨服务无密钥账户对账（Task F）──────────────────────────

_RAW_BALANCE_KEY_RE = re.compile(
    r"^(balance|balance_before|balance_after|raw_balance|current_balance|account_balance|opening_balance|closing_balance)$",
    re.I,
)


def _assert_secret_and_raw_balance_free(obj: Any, path: str = "root") -> None:
    """对账输入严禁携带任何密钥字段或账户绝对余额（仅允许脱敏统计与余额差值 balance_delta）。"""
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            ks = str(k)
            if _SECRETISH.search(ks) and v not in (None, ""):
                raise ValueError(f"对账输入严禁传递密钥或凭据字段（{path}.{ks}）")
            if _RAW_BALANCE_KEY_RE.fullmatch(ks) and v is not None:
                raise ValueError(f"对账输入严禁包含账户绝对余额（{path}.{ks}），仅允许传递余额差值 balance_delta")
            _assert_secret_and_raw_balance_free(v, f"{path}.{ks}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_secret_and_raw_balance_free(item, f"{path}[{idx}]")


def _resolved_report_ledger_values(rep: RunReport, cfg: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """统一读取 RunReport 的分项账本字段；兼容直接手工构造仅填 calls / spent_usd / kept_notes 的旧实例。"""
    cfg = cfg or {}
    cur = normalize_currency(rep.currency or cfg.get("currency"))
    prov = str(cfg.get("provider") or rep.provider or "tikhub").strip() or "tikhub"
    legacy_only = (
        rep.attempts == 0
        and rep.explicit_free == 0
        and rep.unknown_pending == 0
        and rep.confirmed_calls == 0
        and rep.reserved == 0.0
        and rep.confirmed_spend == 0.0
        and (rep.calls > 0 or rep.spent_usd > 0.0)
    )
    if legacy_only:
        attempts = int(rep.calls)
        confirmed_calls = int(rep.calls)
        confirmed_spend = _from_minor(_to_minor(rep.spent_usd))
        reserved = confirmed_spend
        reserved_calls = confirmed_calls
    else:
        attempts = int(rep.attempts)
        confirmed_calls = int(rep.confirmed_calls)
        confirmed_spend = _from_minor(_to_minor(rep.confirmed_spend))
        reserved = _from_minor(_to_minor(rep.reserved))
        reserved_calls = int(rep.reserved_calls)
    kept_items = int(rep.kept_items) if (rep.kept_items or not rep.kept_notes) else len(rep.kept_notes)
    unknown_pending = int(rep.unknown_pending)
    unknown_pending_spend = _from_minor(_to_minor(rep.unknown_pending_spend))
    explicit_free = int(rep.explicit_free)
    explicit_free_released = _from_minor(_to_minor(rep.explicit_free_released))
    return {
        "provider": prov,
        "currency": cur,
        "window_start": rep.started,
        "window_end": rep.finished or rep.started,
        "attempts": attempts,
        "reserved": reserved,
        "reserved_calls": reserved_calls,
        "explicit_free": explicit_free,
        "explicit_free_released": explicit_free_released,
        "unknown_pending": unknown_pending,
        "unknown_pending_spend": unknown_pending_spend,
        "confirmed_calls": confirmed_calls,
        "confirmed_spend": confirmed_spend,
        "kept_items": kept_items,
    }


def build_spend_ledger(rep: RunReport, cfg: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """导出单次外部语料运行的脱敏分项账本（供与 linkcheck 日检/巡查按账户对账，不互传密钥）。"""
    cfg = cfg or {}
    vals = _resolved_report_ledger_values(rep, cfg)
    shared = bool(cfg.get("shared_account", vals["provider"].lower() == "tikhub"))
    return {
        "service": str(cfg.get("service") or "jev.external_corpus"),
        "provider": vals["provider"],
        "currency": vals["currency"],
        "window_start": vals["window_start"],
        "window_end": vals["window_end"],
        "attempts": vals["attempts"],
        "reserved": vals["reserved"],
        "reserved_calls": vals["reserved_calls"],
        "explicit_free": vals["explicit_free"],
        "explicit_free_released": vals["explicit_free_released"],
        "unknown_pending": vals["unknown_pending"],
        "unknown_pending_spend": vals["unknown_pending_spend"],
        "unknown_status": "待核" if vals["unknown_pending"] > 0 else "无",
        "confirmed_calls": vals["confirmed_calls"],
        "confirmed_spend": vals["confirmed_spend"],
        "kept_items": vals["kept_items"],
        "shared_account": shared,
        "reconciliation_policy": "per_account_delta_counted_once_no_key_sharing",
        "historical_free_not_savings": True,
    }


def _convert_minor(minor: int, src_currency: str, dst_currency: str, fx_cny_per_usd: Optional[float]) -> Optional[int]:
    if src_currency == dst_currency:
        return minor
    if fx_cny_per_usd is None or fx_cny_per_usd <= 0:
        return None
    rate = Decimal(f"{float(fx_cny_per_usd):.12f}")
    if src_currency == "USD" and dst_currency == "CNY":
        return int((Decimal(minor) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if src_currency == "CNY" and dst_currency == "USD":
        return int((Decimal(minor) / rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return None


def reconcile_account_ledgers(
    entries: Iterable[Any],
    *,
    account_deltas: Optional[Mapping[str, Any]] = None,
    fx_cny_per_usd: Optional[float] = None,
) -> dict[str, Any]:
    """按供应商账户与币种聚合各服务分项账本，并与共享账户余额差（只计一次）脱敏对账。

    约束：
      1. 严禁输入任何 API 密钥 / token 或账户绝对余额（balance_before / balance_after）；
      2. 原生币种分桶（by_provider_currency / by_currency）严格按币种隔离，绝不把 USD 与 CNY 直接相加；
      3. 同一供应商共享账户（如 Jev 与 linkcheck 共用 TikHub 账户）的 balance_delta 在账户层只核计一次，
         绝不按服务重复计入，也不与分项 confirmed_spend 叠加；
      4. 结果未知项（unknown_pending）保留为「待核」，明确免单项不计实扣、也不算作成本节省。
    """
    raw_list = list(entries)
    for idx, item in enumerate(raw_list):
        if not isinstance(item, RunReport):
            if not isinstance(item, Mapping):
                raise TypeError(f"不支持的对账条目类型：{type(item).__name__}")
            _assert_secret_and_raw_balance_free(item, f"entries[{idx}]")
    if account_deltas is not None:
        _assert_secret_and_raw_balance_free(account_deltas, "account_deltas")

    normalized_rows: list[dict[str, Any]] = []
    for item in raw_list:
        row = item.spend_ledger() if isinstance(item, RunReport) else dict(item)
        cur = normalize_currency(row.get("currency"))
        prov = (str(row.get("provider") or "tikhub").strip() or "tikhub").lower()
        svc = str(row.get("service") or row.get("source") or "unknown_service").strip() or "unknown_service"
        w_start = str(row.get("window_start") or row.get("started") or "")
        w_end = str(row.get("window_end") or row.get("finished") or w_start)
        attempts = int(row.get("attempts", 0))
        explicit_free = int(row.get("explicit_free", 0))
        unknown_pending = int(row.get("unknown_pending", 0))
        kept_items = int(row.get("kept_items", 0))
        confirmed_minor = _to_minor(row.get("confirmed_spend", 0.0))
        reserved_minor = _to_minor(row.get("reserved", _from_minor(confirmed_minor)))
        if "unknown_pending_spend" in row and row["unknown_pending_spend"] is not None:
            unknown_minor = _to_minor(row["unknown_pending_spend"])
        else:
            unknown_minor = max(0, reserved_minor - confirmed_minor) if unknown_pending > 0 else 0
        if reserved_minor < confirmed_minor + unknown_minor:
            reserved_minor = confirmed_minor + unknown_minor
        normalized_rows.append({
            "service": svc,
            "provider": prov,
            "currency": cur,
            "window_start": w_start,
            "window_end": w_end,
            "attempts": attempts,
            "reserved": _from_minor(reserved_minor),
            "_reserved_minor": reserved_minor,
            "explicit_free": explicit_free,
            "unknown_pending": unknown_pending,
            "unknown_pending_spend": _from_minor(unknown_minor),
            "_unknown_minor": unknown_minor,
            "unknown_status": "待核" if unknown_pending > 0 else "无",
            "confirmed_spend": _from_minor(confirmed_minor),
            "_confirmed_minor": confirmed_minor,
            "kept_items": kept_items,
        })

    by_prov_cur: dict[tuple[str, str], dict[str, Any]] = {}
    by_cur: dict[str, dict[str, Any]] = {}
    prov_rows: dict[str, list[dict[str, Any]]] = {}

    for r in normalized_rows:
        prov_rows.setdefault(r["provider"], []).append(r)
        for bucket_map, key in ((by_prov_cur, (r["provider"], r["currency"])), (by_cur, r["currency"])):
            b = bucket_map.get(key)
            if b is None:
                b = {
                    "provider": r["provider"] if isinstance(key, tuple) else None,
                    "currency": r["currency"],
                    "services": [],
                    "window_start": r["window_start"],
                    "window_end": r["window_end"],
                    "attempts": 0,
                    "_reserved_minor": 0,
                    "explicit_free": 0,
                    "unknown_pending": 0,
                    "_unknown_minor": 0,
                    "_confirmed_minor": 0,
                    "kept_items": 0,
                }
                if not isinstance(key, tuple):
                    b.pop("provider", None)
                bucket_map[key] = b
            if r["service"] not in b["services"]:
                b["services"].append(r["service"])
            if r["window_start"] and (not b["window_start"] or r["window_start"] < b["window_start"]):
                b["window_start"] = r["window_start"]
            if r["window_end"] and (not b["window_end"] or r["window_end"] > b["window_end"]):
                b["window_end"] = r["window_end"]
            b["attempts"] += r["attempts"]
            b["_reserved_minor"] += r["_reserved_minor"]
            b["explicit_free"] += r["explicit_free"]
            b["unknown_pending"] += r["unknown_pending"]
            b["_unknown_minor"] += r["_unknown_minor"]
            b["_confirmed_minor"] += r["_confirmed_minor"]
            b["kept_items"] += r["kept_items"]

    def _finalize_bucket(b: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in b.items() if not k.startswith("_")}
        out["reserved"] = _from_minor(b["_reserved_minor"])
        out["unknown_pending_spend"] = _from_minor(b["_unknown_minor"])
        out["unknown_status"] = "待核" if b["unknown_pending"] > 0 else "无"
        out["confirmed_spend"] = _from_minor(b["_confirmed_minor"])
        return out

    prov_cur_list = [_finalize_bucket(by_prov_cur[k]) for k in sorted(by_prov_cur)]
    cur_map = {k: _finalize_bucket(by_cur[k]) for k in sorted(by_cur)}

    account_deltas = account_deltas or {}
    normalized_deltas: dict[str, Any] = {str(k).strip().lower(): v for k, v in account_deltas.items()}
    all_providers = sorted(set(prov_rows) | set(normalized_deltas))
    by_provider_account: dict[str, dict[str, Any]] = {}

    for prov in all_providers:
        rows_p = prov_rows.get(prov, [])
        currencies = sorted({r["currency"] for r in rows_p})
        services = []
        for r in rows_p:
            if r["service"] not in services:
                services.append(r["service"])
        w_starts = [r["window_start"] for r in rows_p if r["window_start"]]
        w_ends = [r["window_end"] for r in rows_p if r["window_end"]]
        total_attempts = sum(r["attempts"] for r in rows_p)
        total_free = sum(r["explicit_free"] for r in rows_p)
        total_unknown_calls = sum(r["unknown_pending"] for r in rows_p)
        total_kept = sum(r["kept_items"] for r in rows_p)

        delta_spec = normalized_deltas.get(prov)
        if delta_spec is None:
            by_provider_account[prov] = {
                "provider": prov,
                "services": services,
                "native_currencies": currencies,
                "window_start": min(w_starts) if w_starts else "",
                "window_end": max(w_ends) if w_ends else "",
                "attempts": total_attempts,
                "explicit_free": total_free,
                "unknown_pending": total_unknown_calls,
                "kept_items": total_kept,
                "account_balance_delta": None,
                "account_currency": currencies[0] if len(currencies) == 1 else None,
                "delta_counted_once": True,
                "attributed_confirmed_spend": (
                    _from_minor(sum(r["_confirmed_minor"] for r in rows_p)) if len(currencies) == 1 else None
                ),
                "pending_unknown_spend": (
                    _from_minor(sum(r["_unknown_minor"] for r in rows_p)) if len(currencies) == 1 else None
                ),
                "unattributed_delta": None,
                "status": "pending_verification" if total_unknown_calls > 0 else "no_account_delta",
            }
            continue

        if isinstance(delta_spec, Mapping):
            delta_val = delta_spec.get("balance_delta", delta_spec.get("delta"))
            if delta_val is None:
                raise ValueError(f"供应商 {prov} 的对账差值缺少 balance_delta 字段")
            currency = str(delta_spec.get("currency") or "").strip()
            if len(currencies) > 1 and not currency:
                raise ValueError(f"供应商 {prov} 跨多币种（{currencies}）时，account_deltas 须显式指定 currency")
            acct_cur = normalize_currency(currency or (currencies[0] if currencies else "USD"))
            d_start = str(delta_spec.get("window_start") or (min(w_starts) if w_starts else ""))
            d_end = str(delta_spec.get("window_end") or (max(w_ends) if w_ends else ""))
        else:
            if len(currencies) > 1:
                raise ValueError(f"供应商 {prov} 跨多币种（{currencies}）时，account_deltas 须显式指定 currency")
            delta_val = delta_spec
            acct_cur = currencies[0] if currencies else "USD"
            d_start = min(w_starts) if w_starts else ""
            d_end = max(w_ends) if w_ends else ""

        delta_minor = _to_minor(delta_val)
        conv_confirmed = 0
        conv_unknown = 0
        convertible = True
        for r in rows_p:
            c_m = _convert_minor(r["_confirmed_minor"], r["currency"], acct_cur, fx_cny_per_usd)
            u_m = _convert_minor(r["_unknown_minor"], r["currency"], acct_cur, fx_cny_per_usd)
            if c_m is None or u_m is None:
                convertible = False
                break
            conv_confirmed += c_m
            conv_unknown += u_m

        if not convertible:
            by_provider_account[prov] = {
                "provider": prov,
                "services": services,
                "native_currencies": currencies,
                "window_start": d_start,
                "window_end": d_end,
                "attempts": total_attempts,
                "explicit_free": total_free,
                "unknown_pending": total_unknown_calls,
                "kept_items": total_kept,
                "account_balance_delta": _from_minor(delta_minor),
                "account_currency": acct_cur,
                "delta_counted_once": True,
                "attributed_confirmed_spend": None,
                "pending_unknown_spend": None,
                "unattributed_delta": None,
                "status": "multi_currency_unconverted",
            }
            continue

        unattributed_minor = delta_minor - conv_confirmed
        unattributed_val = round(unattributed_minor / _MINOR_SCALE, 6)
        if total_unknown_calls == 0 and unattributed_minor == 0:
            status = "reconciled"
        elif total_unknown_calls > 0 and 0 <= unattributed_minor <= conv_unknown:
            status = "pending_verification"
        else:
            status = "unattributed_delta"

        by_provider_account[prov] = {
            "provider": prov,
            "services": services,
            "native_currencies": currencies,
            "window_start": d_start,
            "window_end": d_end,
            "attempts": total_attempts,
            "explicit_free": total_free,
            "unknown_pending": total_unknown_calls,
            "kept_items": total_kept,
            "account_balance_delta": _from_minor(delta_minor),
            "account_currency": acct_cur,
            "delta_counted_once": True,
            "attributed_confirmed_spend": _from_minor(conv_confirmed),
            "pending_unknown_spend": _from_minor(conv_unknown),
            "unattributed_delta": unattributed_val,
            "status": status,
        }

    public_entries = [{k: v for k, v in r.items() if not k.startswith("_")} for r in normalized_rows]
    return {
        "entries": public_entries,
        "by_provider_currency": prov_cur_list,
        "by_currency": cur_map,
        "by_provider_account": by_provider_account,
        "policy": {
            "shared_account_delta_counted_once": True,
            "cross_service_key_sharing": False,
            "historical_free_counted_as_savings": False,
        },
    }


_RECON_STATUS_LABELS = {
    "reconciled": "已对齐",
    "pending_verification": "待核（含结果未知请求）",
    "unattributed_delta": "存在未归因/跨服务差额（待核）",
    "multi_currency_unconverted": "多币种未提供折算汇率（分币种独立列示）",
    "no_account_delta": "仅服务分表（未提供账户余额差）",
}


def render_reconciliation_report(reconciled: Mapping[str, Any]) -> str:
    """将 reconcile_account_ledgers 的输出渲染为脱敏中文对账报告。"""
    L = [
        "# 外部供应商分项费用与共享账户对账表",
        "",
        "口径：各服务独立出表，按供应商账户核对，跨服务不互传密钥、不记录账户绝对余额；共享账户余额差只计一次；明确免单仅释放预留（不计为节省），结果未知标记为待核。",
        "",
        "## 各服务分项账本（按原生币种）",
        "",
        "| 服务 | 供应商 | 对账时间窗（UTC） | 币种 | 尝试 | 预留 | 明确免单 | 结果未知（待核） | 供应商确认实扣 | 有效入库 |",
        "|---|---|---|---|---:|---:|---:|---|---:|---:|",
    ]
    for r in reconciled.get("entries") or []:
        cur = r["currency"]
        win = f"{r['window_start']} ~ {r['window_end']}" if r.get("window_start") else "（未标时间窗）"
        unk = f"{r['unknown_pending']} 次（待核 {r['unknown_pending_spend']:.2f} {cur}）" if r["unknown_pending"] else f"0 次（0.00 {cur}）"
        L.append(
            f"| {r['service']} | {r['provider']} | {win} | {cur} | {r['attempts']} | {r['reserved']:.2f} {cur} | "
            f"{r['explicit_free']} | {unk} | {r['confirmed_spend']:.2f} {cur} | {r['kept_items']} |"
        )

    L += [
        "",
        "## 按供应商与币种小计（不同币种严格分列，不直接相加）",
        "",
        "| 供应商 | 币种 | 覆盖服务 | 尝试 | 预留 | 明确免单 | 结果未知（待核） | 供应商确认实扣 | 有效入库 |",
        "|---|---|---|---:|---:|---:|---|---:|---:|",
    ]
    for b in reconciled.get("by_provider_currency") or []:
        cur = b["currency"]
        svcs = ", ".join(b.get("services") or [])
        unk = f"{b['unknown_pending']} 次（待核 {b['unknown_pending_spend']:.2f} {cur}）" if b["unknown_pending"] else f"0 次（0.00 {cur}）"
        L.append(
            f"| {b['provider']} | {cur} | {svcs} | {b['attempts']} | {b['reserved']:.2f} {cur} | "
            f"{b['explicit_free']} | {unk} | {b['confirmed_spend']:.2f} {cur} | {b['kept_items']} |"
        )

    L += [
        "",
        "## 供应商账户余额差核对（共享账户余额差只计一次）",
        "",
        "| 供应商 | 共享服务 | 账户余额差（只计一次） | 已归因确认实扣 | 待核金额 | 未归因/跨服务差额 | 对账状态 |",
        "|---|---|---|---|---|---|---|",
    ]
    for prov, a in (reconciled.get("by_provider_account") or {}).items():
        acur = a.get("account_currency") or ""
        svcs = ", ".join(a.get("services") or []) or "（无分表）"
        d_txt = f"{a['account_balance_delta']:.2f} {acur}".strip() if a.get("account_balance_delta") is not None else "未提供"
        c_txt = f"{a['attributed_confirmed_spend']:.2f} {acur}".strip() if a.get("attributed_confirmed_spend") is not None else "分币种见上表"
        u_txt = f"{a['pending_unknown_spend']:.2f} {acur}".strip() if a.get("pending_unknown_spend") is not None else "分币种见上表"
        diff_txt = f"{a['unattributed_delta']:.2f} {acur}".strip() if a.get("unattributed_delta") is not None else "—"
        st_txt = _RECON_STATUS_LABELS.get(a.get("status", ""), str(a.get("status", "")))
        L.append(f"| {prov} | {svcs} | {d_txt} | {c_txt} | {u_txt} | {diff_txt} | {st_txt} |")
    return "\n".join(L)


def public_diagnostics(rep: RunReport) -> dict:
    """公开诊断（scripts/external_corpus.py --diag；2026-12-17，D-234 ROC1.0 审查）。公开仓的 Actions 产物任何登录用户都能下载，
    workflow 只上传 summary.md 和这一份，kept.json 留在 runner 上；报告和告警里「见 diag.json」指的就是它。
    只放本来就做成能公开的结构：session_stats、session_probes（S-18 键名骨架，不记关键词、正文、账号）、
    detail_samples（F08 的类型加长度结构，去掉 note_id）、search_samples（同样缩成类型加长度，只留页码和排序，不留关键词和原文）。
    键名一律照 S-18 探针换占位；不带笔记 id、作者昵称、user_id、正文。"""
    return {
        "session_stats": dict(rep.session_stats or {}),
        "session_probes": [dict(p) for p in rep.session_probes],
        "detail_samples": [{"raw": _public_keys(s.get("raw"))} for s in rep.detail_samples],
        "search_samples": [{"page": s.get("page"), "sort_type": s.get("sort_type"), "raw": _public_keys(_detail_diagnostic(s.get("raw")))}
                           for s in rep.search_samples],
    }


def render_report(rep: RunReport, cfg: dict, public: bool = False) -> str:
    """运行报告（md）。public=True 是公开版：出错列表不列笔记 id（原因里碰巧带的也换成 <note_id>），只留搜索位置和出错原因；
    给公开仓的 Actions 日志和公开产物用（2026-12-17，D-234 ROC1.0 审查，同 known_external_ids / TV check_public_log 口径）。
    报告本来就不带作者昵称、user_id 和正文；完整版（带 id）只写本机的 --out。"""
    vals = _resolved_report_ledger_values(rep, cfg)
    cur = vals["currency"]
    cur_label = _currency_label(cur)
    cap = cfg.get("budget_per_run", cfg.get("budget_cny_per_run" if cur == "CNY" else "budget_usd_per_run", cfg.get("budget_usd_per_run")))
    unk_txt = (
        f"{vals['unknown_pending']} 次（待核 {vals['unknown_pending_spend']:.2f} {cur_label}）"
        if vals["unknown_pending"]
        else f"0 次（0.00 {cur_label}）"
    )
    free_note = f"{vals['explicit_free']} 次（已释放预留，不计节省）" if vals["explicit_free"] else "0 次"
    win_txt = f"{vals['window_start']} ~ {vals['window_end']}"
    L = [f"# 外部语料运行报告 · {rep.started}", "",
         f"供应商 {vals['provider']} · 币种 {cur} · 尝试 {vals['attempts']} 次 · 预留 {vals['reserved']:.2f} {cur_label}（{vals['reserved_calls']} 次）"
         f" · 明确免单 {vals['explicit_free']} 次 · 结果未知（待核） {unk_txt}"
         f" · 确认实扣（花费） {vals['confirmed_spend']:.2f} {cur_label}（上限 {cap} {cur_label}） · 有效入库 {vals['kept_items']} 篇"
         + (f" · **提前停止：{rep.stopped_reason}**" if rep.stopped_reason else "")
         + (f" · **系统性故障：{rep.systemic_failure}**" if rep.systemic_failure else ""), "",
         "| 对账时间窗（UTC） | 供应商 | 币种 | 尝试 | 预留 | 明确免单 | 结果未知（待核） | 供应商确认实扣 | 有效入库 | 对账口径 |",
         "|---|---|---|---:|---|---|---|---:|---:|---|",
         f"| {win_txt} | {vals['provider']} | {cur} | {vals['attempts']} | {vals['reserved']:.2f} {cur}（{vals['reserved_calls']} 次） | "
         f"{free_note} | {unk_txt} | {vals['confirmed_spend']:.2f} {cur}（{vals['confirmed_calls']} 次） | {vals['kept_items']} 篇 | "
         "各自出表、按账户对账（共享账户余额差只计一次，跨服务不互传密钥） |", "",
         f"搜索页 {rep.searched} · 候选 {rep.candidates} · 重复 {rep.duplicates} · 分诊通过 {rep.triaged_kept} · 取全文 {rep.fetched} · 太短丢弃 {rep.dropped_short} · 打标 {rep.judged} · 账本行 {len(rep.rows)} · 出错 {len(rep.errors)}", "",
         *([f"注意：{w}" for w in rep.warnings] + [""] if rep.warnings else []),
         "| 品类 | 搜索页 | 候选 | 分诊通过 | 取全文 | 太短 | 打标 | 出错 | 备注 |", "|---|---|---|---|---|---|---|---|---|"]
    for name, s in rep.per_category.items():
        L.append(f"| {name} | {s['searched']} | {s['candidates']} | {s.get('triaged', 0)} | {s['fetched']} | {s.get('short', 0)} | {s['judged']} | {s.get('errors', 0)} | {s.get('note', '')} |")
    ss = rep.session_stats or {}
    if ss.get("first_pages"):
        L += ["", f"翻页会话（S-18）：有笔记的首页 {ss['first_pages']} 次，其中拿到 search_id / search_session_id {ss.get('found', 0)} 次"
                  + (f"（在 {ss['found_at']} 那一层）" if ss.get("found_at") else "")
                  + (f"；没拿到的里面 {ss['half_pair']} 次只找到半对（两个键缺一个，当没拿到、不翻页）" if ss.get("half_pair") else "")
                  + (f"；没拿到的那份返回只留了键名骨架，{_diag_hint('session_probes')}。" if rep.session_probes else "。")]
    if rep.detail_unparseable:
        L += ["", f"取全文返回里找不到正文 {rep.detail_unparseable} 篇（同一趟再碰到不再取）；其中连续 {DETAIL_GIVE_UP_RUNS} 趟都这样、"
                  f"这一趟记进 seen 以后不再取的 {rep.detail_given_up} 篇。"]
    if rep.errors:
        given_up = set(rep.given_up_ids)
        head = ("出错的（不进 seen，下次会再看）：" if not given_up else
                f"出错的（标了「已记进 seen」的 {len(given_up)} 篇是连续 {DETAIL_GIVE_UP_RUNS} 趟取全文找不到正文、这一趟记进 seen 以后不再取的；"
                f"其余不进 seen，下次会再看）：")

        def err_line(w: str, e: str) -> str:
            tail = "（已记进 seen，以后不再取）" if w in given_up else ""
            if public and not w.startswith("search "):          # 笔记那一类的 where 是 note_id；搜索那一类是 config 里的关键词，公开
                return f"- （一篇笔记）: {e.replace(w, '<note_id>') if w else e}{tail}"
            return f"- {w}: {e}{tail}"

        L += ["", head, ""] + [err_line(w, e) for w, e in rep.errors[:50]]
        if len(rep.errors) > 50:
            L.append(f"- …还有 {len(rep.errors) - 50} 条")
    if rep.kept_notes:
        from collections import Counter
        v = Counter((n.get("triage") or {}).get("ad_like") for n in rep.kept_notes)
        L += ["", f"留下的笔记里像广告的 {v.get('是', 0)} 篇、不像的 {v.get('否', 0)} 篇；带具体产品的 {sum(1 for n in rep.kept_notes if (n.get('triage') or {}).get('has_product') == '是')} 篇。"]
    return "\n".join(L)
