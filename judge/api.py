# -*- coding: utf-8 -*-
"""HTTP 服务：/judge · /judge_draft · /compile_rules · /comment_repair_plan_for · /judge_thread · /banks · /health。

  POST /judge   （一个题库、一批 subject；特征层 / 评论 / 外部语料都走这里）
    legacy：眼下唯一的 HTTP 调用方是三省六部已停用的老提示词流水线（D-217，10-26 以后没跑过）；写作台走 /judge_draft，
    外部语料脚本在进程内直接调 judge/。owner 确认老流水线不再恢复之前不下线（ssll_critic_v0.1 题库因账本 sha 可追溯照留）。
    {
      "bank": "feature_questions_v0_1",          # banks/ 下的文件名（不带 .yaml）
      "run_tag": "shadow-2026-09",               # 落库时用；不落库可省
      "write": false,                            # true = 直接写 note_feature_answers（需要 SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY）
      "return_rows": true,                       # 把账本行原样带回（调用方自己落库时用）
      "with_evidence": true,                     # note 类：是否做「依据是哪一句」
      "project": "TUGE", "category": "教育",        # 有未发布 subject（aw_version / ssll_sample）时必填 project，见「数据出境」
      "subjects": [
        {"subject_type": "note", "subject_id": "NUC_phase1_recv…", "raw_content": "…", "title_extraction": "markers"},
        {"subject_type": "comment", "subject_id": "…", "state": {"帖子标题": "…", "评论原文": "…"},
         "fill": {"subject": "这个产品", "post_points": "…"}}   # 题干里的占位符（评论题库 v0.4 / v0.3 按篇填）
      ]
    }
    subjects 并行判（JUDGE_WORKERS，默认 4 路），单个 subject 的 Jev 失败只让它自己带 error，不拖累整批；全部失败才 502。
    返回每个 subject 的 items（答案、概率、歧义、证据）、歧义题列表、用量与延迟；write=true 时另返回写入行数。
    write=true 时 with_evidence 必须为 true（TV 契约：答「是」要有证据，否则账本 answer 为 NULL）。
    Jev 格式题库（subject 给 state 的那种）在这里不做证据调用，with_evidence 管不到：题目带证据要求（evidence: on_true / on_choice_except:…）的，
    答「是」（choice 题是豁免值以外的选项）没有依据句，一律记 evidence_not_found、账本 answer 为 NULL，不会以「是」通过（S-20 ④ / AU-F03）。
    这类题要拿到带依据句的有效「是」，走 /judge_draft（平台层 / 项目层有要证据的答案时会再发一次证据调用）。

  POST /judge_draft   （一篇稿子、多层题库、带修改单；写作台 commit_drafts 挂的是它）
    {
      "title": "…", "body": "…", "subject_id": "<versions.id>", "subject_type": "aw_version",
      "project": "<项目代号，必填>", "category": "<可选，TV 统一词表>",
      "banks": ["feature_questions_v0_1", "platform_health_v0.1", "human_feel_para_v0.2"],   # 默认就是这三层
      "brief": {"intents": [...], "hard_rules": [{"id": "no_price", "ask": "…", "want": false}], "angle": {...}},   # 可选：按 brief 现编项目题库
      "project_bank": {…Jev 格式题库内容…},       # 可选：或直接内联一份项目题库
      "hard_rules": {"platform_health_v0.1:efficacy_claim": "否"},   # 可选：不给用默认（平台三题 + fq efficacy_promise 为「否」）+ brief 的 want
      "target": {"opening_type": "具体事件"}, "validated": ["opening_type"],   # 可选：目标画像 / 过了闸二的 fq 题
      "judge_paras": "on_fail", "run_tag": "primary", "write": false, "return_rows": true
    }
    返回 passed / profile / hard_fails / unjudged / ambiguous / para_stats / plan（修改单）/ recorded（未过闸二只记录的目标题）/
    detail / policy / 账本行。暗题（judge/hidden.py）不出现在 profile / detail / plan 等任何字段里；账本行照带全部题，调用方不得转给写手。
    subject_type 只能是 aw_version / ssll_sample（一篇稿子一定按未发布稿过数据出境）。judge_paras = on_fail 时篇级没有硬伤也会判暗题
    （write=false 且这季暗题都不在修改单的段级检查里时不判：结果不进账本、也不给写手看，判了只花钱）；
    段级结果（subject_id = <稿 id>:p<N>）与篇级一起落账本。

  POST /compile_rules   （写作台的自由文本规则 → 写后检查；只认管理 key；2026-10-20，逻辑在 judge/rules.py）
    {"project": "<项目代号，必填>", "category": "<可选>",
     "rules": [{"id": "<规则 id>", "text": "<规则原文，≤4000 字>", "severity": "hard" | "soft"}, …]}      # 1..60 条，id 不重复
    返回 {"rules": [{"id", "sha"（原文 sha256 前 12 位）, "verdict": "code" | "questions" | "not_checkable",
                     "code": null | {"kind": "forbidden_word" | "forbidden_regex" | "required_phrase" | "max_len", …},
                     "questions": [{"qid": "<规则缩写>_<sha6>_<n>_<题目指纹6>", "ask", "pass_if": "是" | "否", "scope": "title" | "body" | "full", "note"}],
                     "coverage": "full" | "partial" | null（not_checkable 为 null）, "uncovered": "<partial 时漏了哪些要求，否则空串>",
                     "why", ["error"]}],
          "project_bank": <Jev 格式题库，可原样作为 /judge_draft 的内联 project_bank> | null,
          "errors", "model", "calls", "usage", "latency_ms", "policy"}
    规则原文是项目层内容：处方药没清出境 / 项目层没放行 → 403（调生成端之前）。单条编不出只让那一条带 error；一条都没编出 → 502。
    编出的题只作建议：发 /judge_draft 时别写进 hard_rules / brief（那样会进 passed）。JUDGE_MOCK=1 用不联网的 MockRuleGenerator。

  数据出境（judge/policy.py，config/data_policy.yaml，docs/00 #7）
    未发布稿（aw_version / ssll_sample）必须带 project；处方药项目没清出境 → 403，detail 以 "policy:" 开头（调用方记 policy_blocked、不重试）；
    项目层没放行 → 整层去掉，回显在 policy.dropped_banks / dropped_hard_rules。公开内容（note / external_note / comment）不受限。
    2026-10-20 起 project_layer_cleared = ["*"]（owner 拍板所有项目放行项目层）；处方药闸不变、照旧先执行。
  JUDGE_MOCK=1 时判出来的行 extractor 是 mock:<模型>，任何 write=true 一律 422：假答案绝不进真账本。

鉴权：X-Judge-Key 必须等于 JUDGE_API_KEY（管理 key）或 JUDGE_WRITER_API_KEYS 里的一把（写手 key，逗号分隔，可多把以便轮换）；
  写手 key 可用 GET /banks、POST /judge_draft 和两个只读评论端点（不回账本行；评论参数不接受 write / published）—— 发到服务端之外的机器上的凭据不能换来 /judge 的任意 subject、
  write=true 和带暗题的账本行（审计 A-09，codex review on #7）。没配 JUDGE_API_KEY 时默认一律 503 拒绝（fail-closed），本地开发显式设 JUDGE_ALLOW_ANONYMOUS=1。
/health 不鉴权（Railway 探活），只回布尔与题库名，不回密钥。Jev 密钥不出服务端；调用方自己 fail-open。
  另回 auth_requests（S-21 ②）= 本进程起来以后按角色数的请求数：{since, admin, writer, writer_denied, anonymous, rejected, unconfigured}。
  每个要鉴权的请求只记一次（在 require_any_key 里；写手 key 打 /judge、/compile_rules 被 403 的另记一次 writer_denied），/health 自己不算；
  只有角色名和个数，不含任何 key、key 的 hash 或第几把；重新部署 / 重启就清零（since 是这个进程开始数的 UTC 时刻）。
  第一次用到写手 key 时日志记一行「auth: writer-role key used (first since …)」，关停时记一行「auth summary: {…}」。
  另回 comment_reply_cache = 评论单条原答缓存（#60，judge/comment_api.py）本进程的计数 {size, hits, misses, stores, evictions, expired,
  skipped_unauthenticated, skipped_degraded}：只有个数，不含 key、哈希、正文；同样随进程清零。命中时评论端点响应里的 calls / usage 照旧按原答报
  （口径没改），实际少发了几次上游调用看这里的 hits。
  另回 policy_sha256 = config/data_policy.yaml 文件字节的 sha256，和仓里 `sha256sum config/data_policy.yaml` 对得上就是同一份（J-10）。
  数据出境配置 / 暗题配置缺失或坏了（审计 11-02 F15）：服务起不来（启动时两份都先校验）；运行中 /health 每次重新校验两份，哪份坏了都回 503、ok=false、
  config_error 说清哪里坏；别的端点只在读到坏的那份时回 503，在调 Jev 之前就返回（/judge 和评论端点不读暗题配置，/banks 不读数据出境配置，
  不读的那份坏了它们照常）—— 不再静默回落成「没有处方药项目」「没有暗题」。
"""
from __future__ import annotations

import concurrent.futures as cf
import hmac
import json
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import __version__
from . import policy as P
from . import relay as _relay
from . import rules as _rules
from . import spans as sp
from .banks import Bank, check_bank, discover, load_bank, unfilled
from .core import LedgerWriteError, enforce_evidence, judge_note, judge_state, ledger_rows, postgrest_upsert, result_to_dict
from .draft import DraftSetupError, setup_draft
from .hidden import HiddenConfigError, all_hidden, check_config as _check_hidden_config
from .jev_client import JevClient, JevError
from .loop import judge_draft as _judge_draft, redact, repair_plan

BANKS_DIR = Path((os.environ.get("JUDGE_BANKS_DIR") or "").strip() or (Path(__file__).resolve().parent.parent / "banks"))
DEFAULT_DRAFT_BANKS = ("feature_questions_v0_1", "platform_health_v0.1", "human_feel_para_v0.2")
TITLE_MODES = set(getattr(sp._tv, "TITLE_EXTRACTION_MODES", ("column", "markers", "none")))
_BANK_CACHE: dict = {}


def get_bank(name: str) -> Bank:
    if name in _BANK_CACHE:
        return _BANK_CACHE[name]
    found = discover(BANKS_DIR)
    if name not in found:
        raise HTTPException(404, f"没有这个题库：{name}（有：{sorted(found)}）")
    bank = load_bank(found[name], name=name)
    problems = check_bank(bank)
    if problems:
        raise HTTPException(500, f"题库 {name} 有问题：{problems}")
    _BANK_CACHE[name] = bank
    return bank


# ── 鉴权（fail-closed，同 TV service_auth）────────────────────────────────

def auth_mode() -> str:
    if os.environ.get("JUDGE_API_KEY", ""):
        return "key"
    if os.environ.get("JUDGE_ALLOW_ANONYMOUS") == "1":
        return "anonymous"
    return "unconfigured"


def writer_keys() -> list:
    """受限 key（JUDGE_WRITER_API_KEYS，逗号分隔；名字沿用——2026-10-09 起写手经写作台 deskcore 判稿、不再持 key，
    这把发给起 judge.mcp_server 的内部 / 运维机器）：只够 GET /banks、POST /judge_draft（不写）和两个只读评论端点
    /comment_repair_plan_for、/judge_thread（judge/comment_api.py 的鉴权用 require_any_key）。"""
    return [k.strip() for k in os.environ.get("JUDGE_WRITER_API_KEYS", "").split(",") if k.strip()]


# 按角色数请求（S-21 ②）：本进程起来以后，每个要鉴权的请求在 require_any_key 里记一次（只记一次），/health 回显。
# 只有角色名和个数：不记 key、不记 key 的 hash、不分是哪一把写手 key。重新部署 / 进程重启就清零，since 是这个进程开始数的时刻（UTC）。
# 生产是单个 uvicorn 进程（Procfile 没有 --workers），所以这就是全服务的数；同步端点跑在线程池里，计数要加锁。
AUTH_COUNTER_KEYS = ("admin", "writer", "writer_denied", "anonymous", "rejected", "unconfigured")
_auth_lock = threading.Lock()
_auth_counts = dict.fromkeys(AUTH_COUNTER_KEYS, 0)
_auth_since = datetime.now(timezone.utc).isoformat(timespec="seconds")
_auth_log = logging.getLogger("judge.auth")


def _auth_inc(key: str) -> None:
    with _auth_lock:
        _auth_counts[key] += 1
        first_writer = key == "writer" and _auth_counts[key] == 1
    if first_writer:
        _auth_log.warning("auth: writer-role key used (first since %s)", _auth_since)


def auth_requests() -> dict:
    """{"since": 本进程开始数的 UTC 时刻, admin / writer / writer_denied / anonymous / rejected / unconfigured: 个数}。
    writer_denied = 写手 key 打到只认管理 key 的端点（403），这个请求同时也记了一次 writer。"""
    with _auth_lock:
        return {"since": _auth_since, **_auth_counts}


def _reset_auth_counts_for_tests() -> None:
    with _auth_lock:
        for k in _auth_counts:
            _auth_counts[k] = 0


def _key_role(x_judge_key: Optional[str]) -> Optional[str]:
    given = (x_judge_key or "").encode("utf-8")
    if hmac.compare_digest(given, os.environ.get("JUDGE_API_KEY", "").encode("utf-8")):
        return "admin"
    for k in writer_keys():
        if hmac.compare_digest(given, k.encode("utf-8")):
            return "writer"
    return None


def require_any_key(x_judge_key: Optional[str] = Header(default=None)) -> str:
    """管理 key 或写手 key 都过，回 "admin" / "writer"（匿名模式回 admin）。"""
    mode = auth_mode()
    if mode == "unconfigured":
        _auth_inc("unconfigured")
        raise HTTPException(503, "JUDGE_API_KEY 未配置：服务默认拒绝所有请求；本地开发请显式设 JUDGE_ALLOW_ANONYMOUS=1")
    if mode == "anonymous":
        _auth_inc("anonymous")          # 匿名模式按 admin 放行，但单独计数，不算进 admin
        return "admin"
    role = _key_role(x_judge_key)
    if role is None:
        _auth_inc("rejected")
        raise HTTPException(401, "X-Judge-Key 不对")
    _auth_inc(role)
    return role


def require_key(x_judge_key: Optional[str] = Header(default=None)) -> str:
    """只有管理 key 过：/judge 收任意 subject、能 write=true、回带全部题（含暗题）的账本行，写手 key 不该够得着（审计 A-09）。"""
    role = require_any_key(x_judge_key)
    if role != "admin":
        _auth_inc("writer_denied")      # 这个请求在 require_any_key 里已经记过一次 writer
        raise HTTPException(403, "这把是写手 key（JUDGE_WRITER_API_KEYS），只够 GET /banks、POST /judge_draft（不写）、/comment_repair_plan_for 和 /judge_thread；/judge 和 /compile_rules 要服务端的 JUDGE_API_KEY")
    return role


def workers() -> int:
    try:
        return max(1, int(os.environ.get("JUDGE_WORKERS", "4")))
    except ValueError:
        return 4


def _client() -> JevClient:
    try:
        return JevClient(mock=os.environ.get("JUDGE_MOCK") == "1")
    except JevError as exc:
        raise HTTPException(503, str(exc))


def _write_rows(rows: list) -> int:
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not (url and key):
        raise HTTPException(503, "没配 SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY，不能写库")
    return postgrest_upsert(rows, url, key)


def _write_or_report(rows: list) -> tuple[int, Optional[str]]:
    """写账本; 写到一半失败不把整个请求变成 500 (TV 审计 2026-10-08 B-06)。

    Jev 的钱已经付了、答案已经算出来了, 账本写失败是**下游**的事: 回 200, ``written`` 是**已确认**写进去的
    行数 (下限: 炸掉那一批可能已提交, 见 LedgerWriteError.uncertain), ``write_error`` 说清写了多少、第几批炸的,
    调用方拿 ``ledger_rows`` 自己补写或重跑 (upsert 幂等, 多写一遍不重复)。
    503 (没配密钥) 照旧抛 —— 那是配置问题, 不是半写。
    """
    try:
        return _write_rows(rows), None
    except HTTPException:
        raise
    except LedgerWriteError as exc:
        return exc.written, str(exc)
    except Exception as exc:  # noqa: BLE001 — ValueError (mock 行) 等: 一行没写
        return 0, f"账本一行没写: {type(exc).__name__}: {exc}"


# ── /judge ───────────────────────────────────────────────────────────────

class Subject(BaseModel):
    subject_type: str = "note"
    subject_id: str
    raw_content: Optional[str] = None
    title_extraction: str = "markers"
    title_col: Optional[str] = None
    state: Optional[dict] = None
    qids: Optional[list] = None
    fill: Optional[dict] = None


class JudgeRequest(BaseModel):
    bank: str
    subjects: list[Subject] = Field(min_length=1, max_length=200)
    run_tag: str = "primary"
    write: bool = False
    with_evidence: bool = True
    extractor: Optional[str] = None
    return_rows: bool = True
    project: Optional[str] = None           # 有未发布 subject 时必填（数据出境）
    category: Optional[str] = None
    published: Optional[bool] = None        # 显式 false = 按未发布稿处理（例如三省六部预埋评论：subject_type 是 comment，但帖子没发）


def _validate_subjects(bank: Bank, subjects: list) -> None:
    """输入形状先整批校验完再调 Jev，422 不会在跑了一半时才出现。"""
    for s in subjects:
        if bank.fmt == "tv":
            if s.raw_content is None:
                raise HTTPException(422, f"{s.subject_id}: TV 格式题库需要 raw_content")
            if s.title_extraction not in TITLE_MODES:
                raise HTTPException(422, f"{s.subject_id}: title_extraction 只能是 {sorted(TITLE_MODES)}")
        else:
            if s.state is None:
                raise HTTPException(422, f"{s.subject_id}: Jev 格式题库需要 state")
            left = unfilled(bank, s.fill)
            if left:
                raise HTTPException(422, f"{s.subject_id}: 题库 {bank.name} 的占位符没填全：{left}（用 fill 给）")


def _judge_one(client: JevClient, bank: Bank, s: Subject, with_evidence: bool):
    """一个 subject 的判定。任何异常都只让这一个 subject 带 error（Jev 调用失败 / 返回解析失败分开标），不拖累整批。"""
    try:
        if bank.fmt == "tv":
            return judge_note(client, bank, s.subject_id, s.raw_content, title_extraction=s.title_extraction,
                              title_col=s.title_col, with_evidence=with_evidence, subject_type=s.subject_type)
        r = judge_state(client, bank, s.subject_id, s.state, subject_type=s.subject_type, qids=s.qids, fill=s.fill)
        # TV 守卫 3 同样适用于 Jev 格式题库（AU-F03）：这条路不做证据调用，evidence: on_true 的题答「是」就是没证据 → evidence_not_found，
        # 和 judge_note、/judge_draft 一个口径，不让无依据的「是」进账本。
        enforce_evidence(bank, r.items)
        return r
    except JevError as exc:
        return {"subject_type": s.subject_type, "subject_id": s.subject_id, "error": f"Jev 调用失败：{exc}"}
    except Exception as exc:  # noqa: BLE001 — 例如 Jev 200 但 answers 形状异常
        return {"subject_type": s.subject_type, "subject_id": s.subject_id, "error": f"判定失败（{type(exc).__name__}）：{exc}"}


def _write_config_or_503() -> None:
    """write=true 时先查写库配置，别等 Jev 钱花完了才 503；mock 模式一律不许写。"""
    if os.environ.get("JUDGE_MOCK") == "1":
        raise HTTPException(422, "JUDGE_MOCK=1：mock 判出来的是假答案，不能写进账本（去掉 write 或关掉 mock）")
    if not (os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_ROLE_KEY")):
        raise HTTPException(503, "没配 SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY，不能写库（write=true 之前先配）")


def _policy(subject_types, project, category, published=None) -> "P.Decision":
    try:
        return P.decide(subject_types, project, category, published=published)
    except P.PolicyBlocked as exc:
        raise HTTPException(403, str(exc))
    except P.PolicyInputError as exc:
        raise HTTPException(422, str(exc))


def _parallel(fn, items: list) -> list:
    n = min(workers(), len(items))
    if n <= 1:
        return [fn(x) for x in items]
    with cf.ThreadPoolExecutor(max_workers=n) as ex:
        return list(ex.map(fn, items))


CONFIG_ERRORS = (P.PolicyConfigError, HiddenConfigError)


def check_configs() -> dict:
    """数据出境配置和暗题配置各校验一遍（审计 11-02 F15），回 {"policy_sha256": …}。坏了抛 PolicyConfigError / HiddenConfigError。"""
    sha = P.config_sha256()
    _check_hidden_config()
    return {"policy_sha256": sha}


@asynccontextmanager
async def _lifespan(_app):
    # 启动先校验两份配置：坏了直接抛，uvicorn 起不来，Railway 的 /health 探活过不了，这次部署失败、旧版本照常服务。
    check_configs()
    yield
    # 关停（Railway 重新部署时 uvicorn 收到 SIGTERM）前把本进程的按角色计数打进日志：/health 的数随进程清零，这行是备份
    _auth_log.warning("auth summary: %s", json.dumps(auth_requests(), sort_keys=True))


app = FastAPI(title="judge", version=__version__, lifespan=_lifespan)


@app.exception_handler(P.PolicyConfigError)
@app.exception_handler(HiddenConfigError)
async def _config_error(_request, exc):
    # 运行中配置坏了（文件被删 / 改坏）：读到坏配置的端点 503，读配置在调 Jev 之前，所以一次 Jev 都不调；不回落成空配置。
    # 不读那份配置的端点不受影响（/judge 和评论端点不读暗题配置，/banks 不读数据出境配置）；/health 自己校验两份。
    return JSONResponse(status_code=503, content={"detail": f"config: {exc}"})


@app.get("/health")
def health():
    mode = auth_mode()
    out = {"ok": True, "version": __version__, "banks": sorted(discover(BANKS_DIR)),
           "auth": {"mode": mode, "required": mode == "key", "writer_keys": len(writer_keys())},
           "auth_requests": auth_requests(),   # S-21 ②：本进程按角色的请求数（只有角色名和个数），重新部署清零
           "workers": workers(),
           "jev_key": bool(os.environ.get("TYPESAFE_API_KEY")), "mock": os.environ.get("JUDGE_MOCK") == "1",
           "write_enabled": bool(os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_ROLE_KEY")),
           "comment_tools_enabled": os.environ.get("JUDGE_COMMENT_TOOLS_ENABLED") == "1",
           # /compile_rules 的生成端：只回模型名和「有没有密钥」，不回密钥
           "compile": {"model": "mock" if os.environ.get("JUDGE_MOCK") == "1" else _rules.model_name(),
                       "key": bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MOONSHOT_API_KEY"))}}
    # 备用中转站（D-148）：只回模式 / 有没有配 / 手动开关 / 熔断状态和本进程计数，不回地址、不回密钥；出错也不能让 /health 500
    try:
        out["relay"] = _relay.health(include_counts=True)
    except Exception as exc:  # noqa: BLE001
        out["relay"] = {"relay_error": type(exc).__name__}
    # 评论单条原答缓存（#60）：只回计数，不回 key、哈希、正文；出错也不能让 /health 500
    try:
        from .comment_api import comment_reply_cache_stats
        out["comment_reply_cache"] = comment_reply_cache_stats()
    except Exception as exc:  # noqa: BLE001
        out["comment_reply_cache"] = {"cache_error": type(exc).__name__}
    try:
        out.update(check_configs())
    except CONFIG_ERRORS as exc:
        # 配置坏了 /health 就不绿（Railway 部署探活失败）；policy_sha256 不给坏文件算
        out.update(ok=False, policy_sha256=None, config_error=str(exc))
        return JSONResponse(status_code=503, content=out)
    return out


_BANK_VERSION = re.compile(r"^(?P<family>.+?)_v(?P<major>\d+)[._](?P<minor>\d+)$")


def latest_banks(names) -> dict[str, list[str]]:
    """{每个家族的最新版: [被它取代的老版本]} (审计 C-09, TV D-103)。家族 = 名字去掉 _vX.Y / _vX_Y 的部分; 没版本号的自成一族。
    老版本文件不删: 账本里有它们的 bank_sha256, 删了历史行对不上; 只是默认不再列给调用方。"""
    fam: dict[str, list[tuple[tuple[int, int], str]]] = {}
    for n in names:
        m = _BANK_VERSION.match(n)
        key = m.group("family") if m else n
        ver = (int(m.group("major")), int(m.group("minor"))) if m else (0, 0)
        fam.setdefault(key, []).append((ver, n))
    out: dict[str, list[str]] = {}
    for members in fam.values():
        members.sort()
        out[members[-1][1]] = [n for _, n in members[:-1]]
    return out


@app.get("/banks", dependencies=[Depends(require_any_key)])
def banks(all: bool = False):
    """题库清单。默认只列每个家族的最新版本 (老版本在 supersedes 里点名; ?all=1 全列, 审计 C-09)。
    暗题（judge/hidden.py）只报个数不报题号：调用方可能把这份清单转给写手。"""
    from .hidden import hidden_ids
    found = discover(BANKS_DIR)
    latest = latest_banks(found)
    out = []
    for name, path in found.items():
        if not all and name not in latest:
            continue
        b = load_bank(path, name=name)
        h = hidden_ids(name, b.ids())
        out.append({"name": name, "version": b.version, "model": b.model, "format": b.fmt, "layer": P.layer_of(name),
                    "questions": [q for q in b.ids() if q not in h], "hidden": len(h), "sha256": b.sha256, "problems": check_bank(b),
                    "supersedes": latest.get(name, []), "superseded": name not in latest})
    return out


@app.post("/judge", dependencies=[Depends(require_key)])
def judge(req: JudgeRequest):
    decision = _policy([s.subject_type for s in req.subjects], req.project, req.category, req.published)
    bank = get_bank(req.bank)
    if not decision.published and P.layer_of(bank.name) == "project" and not decision.project_layer:
        raise HTTPException(403, f"policy: 项目 {decision.project} 的未发布稿不能跑项目层题库 {bank.name}（没进 project_layer_cleared，docs/00 #7）")
    _validate_subjects(bank, req.subjects)
    if req.write and not req.with_evidence:
        raise HTTPException(422, "write=true 时 with_evidence 必须为 true：答「是」没有证据的行按 TV 契约是无效行（evidence_not_found）")
    if req.write:
        _write_config_or_503()
    client = _client()
    outs = _parallel(lambda s: _judge_one(client, bank, s, req.with_evidence), req.subjects)
    results, rows, errors = [], [], 0
    for r in outs:
        if isinstance(r, dict):
            results.append(r); errors += 1
            continue
        results.append(result_to_dict(r))
        rows.extend(ledger_rows(r, bank, run_tag=req.run_tag, extractor=req.extractor))
    if errors == len(outs):
        raise HTTPException(502, results[0]["error"])
    written, write_error = _write_or_report(rows) if req.write else (None, None)
    return {"bank": bank.name, "bank_version": bank.version, "model": bank.model, "results": results,
            "rows": len(rows), "errors": errors,
            # 写失败时无论 return_rows 都把行回去: 调用方要靠它补写 (B-06)
            "ledger_rows": rows if (req.return_rows or write_error) else None, "written": written,
            "write_error": write_error, "policy": decision.as_dict()}


# ── /judge_draft ─────────────────────────────────────────────────────────

class DraftRequest(BaseModel):
    title: str = ""
    body: str
    subject_id: str = "draft"
    subject_type: str = "aw_version"
    project: Optional[str] = None           # 未发布稿必填（数据出境，docs/00 #7）
    category: Optional[str] = None
    banks: list[str] = Field(default_factory=lambda: list(DEFAULT_DRAFT_BANKS))
    brief: Optional[dict] = None
    project_bank: Optional[dict] = None
    project_bank_name: str = "project"
    hard_rules: Optional[dict] = None       # {"bank:qid": 期望答案}
    target: Optional[dict] = None
    validated: Optional[list] = None
    judge_paras: str = "on_fail"
    run_tag: str = "primary"
    write: bool = False
    return_rows: bool = True


@app.post("/judge_draft")
def judge_draft(req: DraftRequest, role: str = Depends(require_any_key)):
    # 写手 key（审计 A-09，codex review on #7）：不能写账本，也拿不到账本行（行里有暗题；view / plan 已抹）。先于一切校验，不花一次 Jev。
    if role == "writer" and req.write:
        raise HTTPException(403, "写手 key 不能 write=true：账本只由服务端 / 写作台写（JUDGE_API_KEY）")
    return_rows = req.return_rows and role != "writer"
    if req.judge_paras not in ("always", "on_fail", "never"):
        raise HTTPException(422, "judge_paras 只能是 always / on_fail / never")
    if not req.subject_id.strip():
        raise HTTPException(422, "subject_id 不能为空")
    if req.write and req.subject_id.strip() == "draft":
        raise HTTPException(422, "write=true 时 subject_id 必须是这篇稿子自己的 id（写作台传 versions.id）：账本主键含 subject_id，都叫 draft 会互相覆盖")
    try:
        ds = setup_draft(get_bank, req.banks, subject_type=req.subject_type, project_code=req.project, category=req.category,
                         brief=req.brief, project_bank=req.project_bank, project_bank_name=req.project_bank_name,
                         hard_rules=req.hard_rules, hidden_for=all_hidden)
    except P.PolicyBlocked as exc:
        raise HTTPException(403, str(exc))
    except (P.PolicyInputError, DraftSetupError) as exc:
        raise HTTPException(422, str(exc))
    if req.write:
        _write_config_or_503()
    client = _client()
    try:
        hidden = all_hidden(ds.loaded)
        dj = _judge_draft(client, {"title": req.title, "body": req.body}, fq=ds.fq, platform=ds.platform, project=ds.project,
                          human=ds.human, judge_paras=req.judge_paras, hard_rules=ds.hard, subject_id=req.subject_id,
                          subject_type=req.subject_type, hidden=hidden, record_hidden=req.write)
    except JevError as exc:
        raise HTTPException(502, f"Jev 调用失败：{exc}")
    recorded: list = []
    plan = repair_plan(dj, ds.loaded, validated=set(req.validated or []), target=req.target, hidden=hidden, recorded=recorded)
    rows = []
    for bname, r in dj.results.items():
        rows.extend(ledger_rows(r, ds.loaded[bname], run_tag=req.run_tag))
    for bname, r in dj.para_results:                  # 段级（含暗题）：subject_id = <稿 id>:p<N>
        rows.extend(ledger_rows(r, ds.loaded[bname], run_tag=req.run_tag))
    written, write_error = _write_or_report(rows) if req.write else (None, None)
    view = redact(dj, hidden)
    shown = [r for r in rows if r["question_id"] not in hidden]    # 暗题的行进账本，但不回给调用方 (写失败也不回: 暗题不出境)
    return {"subject_id": req.subject_id, **view, "plan": plan, "recorded": recorded,
            "calls": dj.calls, "usage": dj.usage, "banks": {n: {"version": b.version, "sha256": b.sha256} for n, b in ds.loaded.items()},
            "ignored_banks": ds.ignored, "hard_rules": {(f"{b}:hidden" if q in hidden else f"{b}:{q}"): ("hidden" if q in hidden else w) for (b, q), w in ds.hard.items()},
            "policy": ds.decision.as_dict(),
            "rows": len(rows), "ledger_rows": shown if return_rows else None, "written": written,
            "write_error": write_error}


# Candidate comments are read-only and always pass the unpublished-content policy.
from .comment_api import attach as _attach_comments

_attach_comments(app, get_bank=get_bank, get_client=_client, policy=_policy,
                 auth=require_any_key, parallel=_parallel)


def _repo_qids() -> set:
    """本服务所有题库（banks/ 与 banks/vendor/）已有的题号：/compile_rules 编出的题号不许撞上任何一个（critic 9）——
    profile 按题号合并，撞车会把两层的答案混在一起；/judge_draft 的 project_from_request 也会 422。"""
    out: set = set()
    for name in discover(BANKS_DIR):
        try:
            out.update(get_bank(name).ids())
        except HTTPException:
            continue
    return out


# Free-text desk rules → post-draft checks (admin key only; rule text is project-layer content).
from .rules_api import attach as _attach_rules

_attach_rules(app, auth=require_key, policy=_policy, taken_qids=_repo_qids)
