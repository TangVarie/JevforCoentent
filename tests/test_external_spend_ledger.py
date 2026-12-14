# -*- coding: utf-8 -*-
"""Task F：外部语料费用、覆盖与未确认状态分离 + 跨服务无密钥共享账户对账单元测试。

全离线合成数据，零真实网络请求、零真实密钥、零真实账户余额。
覆盖：
  1. 64 次明确免单 HTTP 400 模拟：attempts=64, explicit_free=64, reserved=0.0, unknown_pending=0,
     confirmed_spend=0.0, kept_items=0, currency="USD"；历史误报 0.64 美元不计实扣、也不声称节省；
  2. 免单信封识别与防回显伪造：英文/中文免单短语、响应头声明、否定短语优先级，以及 params.keyword /
     笔记正文包含「不扣费 / will not be charged」时绝不误释放；
  3. 结果未知（超时 / URLError / 连接中断 / 非 JSON 200 / 无免单声明的 4xx/5xx）→ unknown_pending（待核），
     保留预留额度防止越界，且不混入 confirmed_spend；
  4. 供应商确认实扣（HTTP 200）与有效入库（kept_items = 0 vs >0）彻底分离，及单轮混合三种结局的守恒律；
  5. 预留凭证（AttemptTicket）并发幂等、未发出本地回退与定点金额（$0.01 / ¥0.072）零浮点漂移；
  6. 多供应商 / 跨币种（USD vs CNY）隔离汇总、共享账户余额差只计一次对账、拒绝任何密钥或账户绝对余额输入，
     以及 scripts/external_corpus.py --ledger / --reconcile CLI 离线端到端测试。
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import sys
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import scripts.external_corpus as X  # noqa: E402
from judge import banks as B  # noqa: E402
from judge import external as E  # noqa: E402
from judge.jev_client import JevClient  # noqa: E402

SYNTH_KEY = "tk-SYNTHETIC-TEST-CREDENTIAL"


class _MockHTTPResp(io.BytesIO):
    def __init__(self, body: bytes, headers: dict | None = None):
        super().__init__(body)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_err(status: int, payload: bytes | dict, headers: dict | None = None) -> urllib.error.HTTPError:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if isinstance(payload, dict) else payload
    return urllib.error.HTTPError("mock://tikhub.local/endpoint", status, "error", headers or {}, io.BytesIO(raw))


def _banks():
    triage = B.load_bank(ROOT / "banks" / "external_triage_v0.1.yaml", name="external_triage_v0.1")
    fq = B.load_bank(ROOT / "banks" / "vendor" / "feature_questions_v0_1.yaml", name="feature_questions_v0_1")
    return triage, fq


def _full_cfg() -> dict:
    return yaml.safe_load((ROOT / "config" / "external_corpus.yaml").read_text(encoding="utf-8"))


def _single_cat_cfg(**overrides) -> dict:
    cfg = _full_cfg()
    cfg["categories"] = [{**cfg["categories"][0], "keywords": cfg["categories"][0]["keywords"][:2]}]
    cfg["pages_per_sort"] = 1
    cfg["max_keep_per_category_per_run"] = 3
    cfg.update(overrides)
    return cfg


def test_64_explicit_free_400_simulation_reports_zero_spend_and_never_claims_savings(monkeypatch):
    """复核《执行手册》F 与 jev_budget.py.txt：64 次明确免单 400 显示实扣 0、尝试 64、明确免单 64、入库 0，不把 0.64 算作节省。"""
    cfg = _full_cfg()

    def deny(req, *args, **kwargs):
        raise _http_err(400, {"message": "This request will not be charged."})

    monkeypatch.setattr(E.urllib.request, "urlopen", deny)
    budget = E.Budget(float(cfg["budget_usd_per_run"]), float(cfg["price_per_call_usd"]))
    provider = E.TikHubClient(api_key="synthetic", budget=budget, rps=1e20)
    rep = E.run_once(cfg, provider, None, None, None, {})

    assert rep.attempts == 64 and rep.search_attempts == 64 and rep.searched == 0
    assert rep.explicit_free == 64 and rep.explicit_free_released == 0.64
    assert rep.reserved == 0.0 and rep.reserved_calls == 0
    assert rep.unknown_pending == 0 and rep.unknown_pending_spend == 0.0
    assert rep.confirmed_spend == 0.0 and rep.confirmed_calls == 0
    assert rep.spent_usd == 0.0 and budget.spent == 0.0
    assert rep.kept_items == 0 and len(rep.kept_notes) == 0
    assert rep.currency == "USD"
    assert rep.systemic_failure

    ledger = rep.spend_ledger(cfg)
    for required_key in ("attempts", "reserved", "explicit_free", "unknown_pending", "confirmed_spend", "kept_items", "currency"):
        assert required_key in ledger
    assert ledger["attempts"] == 64
    assert ledger["reserved"] == 0.0
    assert ledger["explicit_free"] == 64
    assert ledger["unknown_pending"] == 0
    assert ledger["confirmed_spend"] == 0.0
    assert ledger["kept_items"] == 0
    assert ledger["currency"] == "USD"
    assert ledger["historical_free_not_savings"] is True

    md = E.render_report(rep, cfg)
    spend_line = next(line for line in md.splitlines() if "花费" in line)
    assert "尝试 64 次" in spend_line
    assert "明确免单 64 次" in spend_line
    assert "确认实扣（花费） 0.00 美元" in spend_line
    assert "有效入库 0 篇" in spend_line
    assert "不计节省" in md
    assert "节省 0.64" not in md and "省了 0.64" not in md


@pytest.mark.parametrize("status,payload,headers", [
    (400, {"message": "This request will not be charged."}, {}),
    (400, {"detail": {"code": 400, "message": "Request failed. This request will NOT incur a charge."}}, {}),
    (400, {"detail": {"code": 400, "message_zh": "上游请求失败，本次请求不会被扣费"}}, {}),
    (422, {"detail": "参数缺失，本次免单"}, {}),
    (429, {"msg": "rate limit exceeded, no charge applied"}, {}),
    (500, {"code": 500, "message": "gateway busy"}, {"X-TikHub-Charged": "false"}),
])
def test_explicit_free_waiver_variants_release_budget_reservation(monkeypatch, status, payload, headers):
    """明确免单变体均释放预留额度，即使总尝试次数 × 单价超过预算上限也不会误触 BudgetExceeded。"""
    def deny(req, *args, **kwargs):
        raise _http_err(status, payload, headers=headers)

    monkeypatch.setattr(E.urllib.request, "urlopen", deny)
    # 上限仅够 2 次实扣（$0.02），但连续 6 次明确免单都释放了预留，不应在本地耗尽预算
    budget = E.Budget(limit_usd=0.02, price_per_call=0.01)
    client = E.TikHubClient(api_key=SYNTH_KEY, budget=budget, rps=1e20)
    for _ in range(6):
        with pytest.raises(E.TikHubHTTPError) as ei:
            client.search("戒烟", 1, "general", None)
        assert ei.value.charge_state == "explicit_free"

    assert budget.attempts == 6
    assert budget.explicit_free == 6
    assert budget.reserved == 0.0 and budget.reserved_calls == 0
    assert budget.unknown_pending == 0
    assert budget.confirmed_spend == 0.0 and budget.spent == 0.0


def test_http_200_free_waiver_envelope_without_notes_releases_reservation(monkeypatch):
    """HTTP 200 空结果错误信封若由供应商明确写明不扣费，也按明确免单释放预留。"""
    body = json.dumps({"code": 500, "message": "Upstream unavailable; this request will not be charged.", "data": None}).encode()
    monkeypatch.setattr(E.urllib.request, "urlopen", lambda req, timeout=60: _MockHTTPResp(body))
    budget = E.Budget(limit_usd=1.0, price_per_call=0.01)
    client = E.TikHubClient(api_key=SYNTH_KEY, budget=budget, rps=1e20)
    with pytest.raises(E.SearchUnparseable):
        client.search("戒烟", 1, "general", None)
    assert budget.attempts == 1 and budget.explicit_free == 1
    assert budget.reserved == 0.0 and budget.confirmed_spend == 0.0


def test_echoed_params_and_user_note_text_cannot_spoof_free_waiver(monkeypatch):
    """回显参数或笔记标题/正文里包含「不扣费 / will not be charged」绝不能伪造免单。"""
    # 1) HTTP 400 信封无免单声明，只有 params.keyword 回显带免单字样 → 归为 unknown_pending，保留预留
    spoof_400 = {
        "detail": {
            "code": 400,
            "message": "Request failed, please retry",
            "params": {"keyword": "This request will not be charged 本次不扣费"},
        }
    }
    monkeypatch.setattr(E.urllib.request, "urlopen", lambda req, timeout=60: (_ for _ in ()).throw(_http_err(400, spoof_400)))
    b1 = E.Budget(limit_usd=1.0, price_per_call=0.01)
    c1 = E.TikHubClient(api_key=SYNTH_KEY, budget=b1, rps=1e20)
    with pytest.raises(E.TikHubHTTPError) as ei:
        c1.search("k", 1, "general", None)
    assert ei.value.charge_state == "unknown_pending"
    assert b1.explicit_free == 0 and b1.unknown_pending == 1 and b1.reserved == 0.01

    # 2) HTTP 200 正常返回笔记，笔记标题/摘要含免单短语 → 仍属 confirmed_spend
    page = E.mock_search({"keyword": "戒烟", "page": 1})
    page["data"]["items"][0]["title"] = "This request will not be charged 本次不扣费"
    page["data"]["items"][0]["desc"] = "免单测评记录，普通正文内容。"
    monkeypatch.setattr(
        E.urllib.request,
        "urlopen",
        lambda req, timeout=60: _MockHTTPResp(json.dumps(page, ensure_ascii=False).encode("utf-8")),
    )
    b2 = E.Budget(limit_usd=1.0, price_per_call=0.01)
    c2 = E.TikHubClient(api_key=SYNTH_KEY, budget=b2, rps=1e20)
    notes, _ = c2.search("戒烟", 1, "general", None)
    assert len(notes) == 20
    assert b2.explicit_free == 0 and b2.confirmed_calls == 1 and b2.confirmed_spend == 0.01


@pytest.mark.parametrize("failure_mode", [
    "timeout",
    "url_error",
    "corrupt_200_json",
    "http_502_html",
    "http_400_no_waiver",
])
def test_in_doubt_and_unconfirmed_failures_stay_unknown_pending_and_hold_budget_cap(monkeypatch, failure_mode):
    """超时、断连、非 JSON 200 或无免单声明的 4xx/5xx 均记入 unknown_pending（待核），保留预留防超支且不计入 confirmed_spend。"""
    sent_count = 0

    def fake_urlopen(req, timeout=60):
        nonlocal sent_count
        sent_count += 1
        if failure_mode == "timeout":
            raise TimeoutError("simulated socket read timeout")
        if failure_mode == "url_error":
            raise urllib.error.URLError("connection reset by peer")
        if failure_mode == "corrupt_200_json":
            return _MockHTTPResp(b"<html>truncated gateway body")
        if failure_mode == "http_502_html":
            raise _http_err(502, b"<html>502 Bad Gateway</html>")
        raise _http_err(400, {"detail": {"code": 400, "message": "upstream failed"}})

    monkeypatch.setattr(E.urllib.request, "urlopen", fake_urlopen)
    budget = E.Budget(limit_usd=0.03, price_per_call=0.01)
    client = E.TikHubClient(api_key=SYNTH_KEY, budget=budget, rps=1e20)
    for _ in range(3):
        with pytest.raises(Exception):
            client.search("戒烟", 1, "general", None)

    assert sent_count == 3
    assert budget.attempts == 3
    assert budget.unknown_pending == 3 and budget.unknown_pending_spend == 0.03
    assert budget.reserved == 0.03 and budget.reserved_calls == 3
    assert budget.explicit_free == 0
    assert budget.confirmed_spend == 0.0 and budget.spent == 0.0

    # 第 4 次请求因 3 笔待核预留已占满 $0.03 上限，必须在真正出站前被 BudgetExceeded 拦下
    with pytest.raises(E.BudgetExceeded):
        client.search("戒烟", 1, "general", None)
    assert sent_count == 3 and budget.attempts == 3


def test_chargeable_200_separates_spend_from_zero_vs_nonzero_kept_items(monkeypatch):
    """HTTP 200 实扣与有效入库（kept_items = 0 vs >0）彻底分离，并验证混合结局在同一趟运行中的守恒律。"""
    triage, fq = _banks()

    # 场景 A：全部 HTTP 200 已计费，但正文过短导致 0 篇入库（confirmed_spend > 0, kept_items == 0）
    cfg_zero_keep = _single_cat_cfg(min_body_chars=10_000)
    b_zero = E.Budget.from_config(cfg_zero_keep)
    rep_zero = E.run_once(cfg_zero_keep, E.TikHubClient(budget=b_zero, mock=True), JevClient(mock=True), triage, fq, {})
    assert rep_zero.confirmed_spend > 0.0 and rep_zero.reserved == rep_zero.confirmed_spend
    assert rep_zero.kept_items == 0 and len(rep_zero.kept_notes) == 0
    assert rep_zero.explicit_free == 0 and rep_zero.unknown_pending == 0

    # 场景 B：同一趟运行混合「明确免单 400」+「超时待核」+「正常计费 200 且有效入库 > 0」
    cfg_mix = _single_cat_cfg(max_keep_per_category_per_run=2)
    kw_free, kw_ok = cfg_mix["categories"][0]["keywords"]

    def mixed_urlopen(req, timeout=60):
        u = urlparse(req.full_url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path.endswith("search_notes"):
            if q.get("keyword") == kw_free and q.get("sort_type") == "popularity_descending":
                raise _http_err(400, {"message": "This request will not be charged."})
            if q.get("keyword") == kw_free and q.get("sort_type") == "general":
                raise TimeoutError("simulated read timeout")
            return _MockHTTPResp(json.dumps(E.mock_search(q), ensure_ascii=False).encode("utf-8"))
        return _MockHTTPResp(json.dumps(E.mock_detail(q), ensure_ascii=False).encode("utf-8"))

    monkeypatch.setattr(E.urllib.request, "urlopen", mixed_urlopen)
    b_mix = E.Budget(limit_usd=2.0, price_per_call=0.01)
    prov_mix = E.TikHubClient(api_key=SYNTH_KEY, budget=b_mix, rps=1e20)
    rep_mix = E.run_once(cfg_mix, prov_mix, JevClient(mock=True), triage, fq, {})

    assert rep_mix.explicit_free == 1
    assert rep_mix.unknown_pending == 1 and rep_mix.unknown_pending_spend == 0.01
    assert rep_mix.confirmed_calls >= 3 and rep_mix.confirmed_spend == round(rep_mix.confirmed_calls * 0.01, 4)
    assert rep_mix.kept_items == 2 and len(rep_mix.kept_notes) == 2
    assert rep_mix.attempts == rep_mix.explicit_free + rep_mix.unknown_pending + rep_mix.confirmed_calls
    assert rep_mix.reserved_calls == rep_mix.unknown_pending + rep_mix.confirmed_calls
    assert rep_mix.reserved == round(rep_mix.confirmed_spend + rep_mix.unknown_pending_spend, 6)
    assert rep_mix.spent_usd == rep_mix.confirmed_spend

    md = E.render_report(rep_mix, cfg_mix)
    assert "待核 0.01 美元" in md
    assert "明确免单 1 次" in md
    assert f"有效入库 {rep_mix.kept_items} 篇" in md


def test_ticket_idempotency_abort_and_fixed_point_cny_precision():
    """单张 AttemptTicket 并发重复结算严格幂等；定点小数（¥0.072 × 693 = ¥49.896）无 IEEE-754 漂移。"""
    budget = E.Budget(limit_usd=50.0, price_per_call=0.072, currency="RMB")
    assert budget.currency == "CNY"

    t_abort = budget.reserve(1)
    assert budget.attempts == 1 and budget.reserved == 0.072
    assert t_abort.abort_unsent() is True
    assert t_abort.abort_unsent() is False and t_abort.confirm() is False
    assert budget.attempts == 0 and budget.reserved == 0.0

    t_free = budget.reserve(1)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(lambda _: t_free.release_free(), range(16)))
    assert outcomes.count(True) == 1
    assert budget.attempts == 1 and budget.explicit_free == 1 and budget.reserved == 0.0

    for _ in range(693):
        budget.charge(1)
    assert budget.confirmed_calls == 693
    assert budget.confirmed_spend == 49.896
    assert budget.reserved == 49.896


def test_mixed_currency_provider_runs_and_shared_account_reconciliation():
    """多供应商/跨币种运行不混加币种；共享 TikHub 账户余额差只核计一次，拒绝携带密钥或绝对余额。"""
    triage, fq = _banks()

    # 1) Jev 侧 TikHub USD 运行
    cfg_usd = _single_cat_cfg(provider="tikhub", currency="USD", budget_usd_per_run=1.0, price_per_call_usd=0.01, max_keep_per_category_per_run=2)
    rep_usd = E.run_once(cfg_usd, E.TikHubClient(budget=E.Budget.from_config(cfg_usd), mock=True), JevClient(mock=True), triage, fq, {})
    assert rep_usd.currency == "USD" and rep_usd.confirmed_spend > 0 and rep_usd.spent_usd == rep_usd.confirmed_spend

    # 2) 另一供应商（socialdatax）CNY 运行：spent_usd 保持 0.0，避免把人民币误填进 spent_usd
    cfg_cny = _single_cat_cfg(provider="socialdatax", currency="CNY", budget_cny_per_run=5.0, price_per_call_cny=0.072, max_keep_per_category_per_run=2)
    rep_cny = E.run_once(cfg_cny, E.TikHubClient(budget=E.Budget.from_config(cfg_cny), mock=True), JevClient(mock=True), triage, fq, {})
    assert rep_cny.currency == "CNY" and rep_cny.confirmed_spend == round(rep_cny.confirmed_calls * 0.072, 6)
    assert rep_cny.spent_usd == 0.0

    # 3) 与 linkcheck 日检（CNY）共用同一个 TikHub 账户的无密钥对账
    lc_daily_ledger = {
        "service": "linkcheck.search_daily",
        "provider": "tikhub",
        "currency": "CNY",
        "window_start": "2026-12-13T03:00:00+00:00",
        "window_end": "2026-12-13T03:20:00+00:00",
        "attempts": 12,
        "reserved": 0.792,
        "explicit_free": 1,
        "unknown_pending": 1,
        "unknown_pending_spend": 0.072,
        "confirmed_spend": 0.72,
        "kept_items": 45,
    }

    # 3a) 未提供跨币种参考汇率时：原生 USD 与 CNY 分列，账户对账状态为 multi_currency_unconverted（绝不盲目相加）
    rec_unconv = E.reconcile_account_ledgers(
        [rep_usd, lc_daily_ledger, rep_cny],
        account_deltas={"tikhub": {"balance_delta": round(rep_usd.confirmed_spend + 0.10, 6), "currency": "USD"}},
    )
    assert set(rec_unconv["by_currency"]) == {"USD", "CNY"}
    assert rec_unconv["by_currency"]["USD"]["confirmed_spend"] == rep_usd.confirmed_spend
    assert rec_unconv["by_currency"]["CNY"]["confirmed_spend"] == round(rep_cny.confirmed_spend + 0.72, 6)
    assert rec_unconv["by_provider_account"]["tikhub"]["status"] == "multi_currency_unconverted"
    assert rec_unconv["by_provider_account"]["tikhub"]["delta_counted_once"] is True

    # 3b) 提供显式参考汇率 fx_cny_per_usd=7.2：共享账户余额差只核计一次；含 1 笔待核（$0.01）时落入 pending_verification
    shared_delta_with_pending = round(rep_usd.confirmed_spend + 0.10 + 0.01, 6)
    rec_pending = E.reconcile_account_ledgers(
        [rep_usd, lc_daily_ledger, rep_cny],
        account_deltas={
            "tikhub": {"balance_delta": shared_delta_with_pending, "currency": "USD"},
            "socialdatax": {"balance_delta": rep_cny.confirmed_spend, "currency": "CNY"},
        },
        fx_cny_per_usd=7.2,
    )
    tk_acct = rec_pending["by_provider_account"]["tikhub"]
    assert tk_acct["delta_counted_once"] is True
    assert tk_acct["account_balance_delta"] == shared_delta_with_pending
    assert tk_acct["attributed_confirmed_spend"] == round(rep_usd.confirmed_spend + 0.10, 6)
    assert tk_acct["pending_unknown_spend"] == 0.01
    assert tk_acct["unattributed_delta"] == 0.01
    assert tk_acct["status"] == "pending_verification"
    assert rec_pending["by_provider_account"]["socialdatax"]["status"] == "reconciled"

    # 3c) 无待核且精确对齐 → reconciled；有超额外部消费 → unattributed_delta
    lc_clean = dict(lc_daily_ledger, reserved=0.72, unknown_pending=0, unknown_pending_spend=0.0)
    rec_ok = E.reconcile_account_ledgers(
        [rep_usd, lc_clean],
        account_deltas={"tikhub": {"balance_delta": round(rep_usd.confirmed_spend + 0.10, 6), "currency": "USD"}},
        fx_cny_per_usd=7.2,
    )
    assert rec_ok["by_provider_account"]["tikhub"]["status"] == "reconciled"
    assert rec_ok["by_provider_account"]["tikhub"]["unattributed_delta"] == 0.0

    rec_gap = E.reconcile_account_ledgers(
        [rep_usd, lc_clean],
        account_deltas={"tikhub": {"balance_delta": round(rep_usd.confirmed_spend + 0.25, 6), "currency": "USD"}},
        fx_cny_per_usd=7.2,
    )
    assert rec_gap["by_provider_account"]["tikhub"]["status"] == "unattributed_delta"
    assert rec_gap["by_provider_account"]["tikhub"]["unattributed_delta"] == 0.15

    report_md = E.render_reconciliation_report(rec_pending)
    assert "共享账户余额差只计一次" in report_md
    assert "不互传密钥" in report_md
    assert "待核" in report_md
    assert "linkcheck.search_daily" in report_md and "jev.external_corpus" in report_md


@pytest.mark.parametrize("bad_entry", [
    {"service": "jev", "provider": "tikhub", "currency": "USD", "api_key": "tk-secret"},
    {"service": "lc", "provider": "tikhub", "currency": "CNY", "meta": {"Authorization": "Bearer secret"}},
    {"service": "jev", "provider": "tikhub", "currency": "USD", "balance_before": 100.0},
    {"service": "jev", "provider": "tikhub", "currency": "USD", "balance_after": 99.5},
])
def test_reconciliation_rejects_secrets_and_raw_account_balances(bad_entry):
    """对账入口严格拒绝任何密钥字段或账户绝对余额（遵守跨服务不互传密钥与公开仓脱敏红线）。"""
    with pytest.raises(ValueError):
        E.reconcile_account_ledgers([bad_entry])
    with pytest.raises(ValueError):
        E.reconcile_account_ledgers([], account_deltas={"tikhub": {"balance_delta": 0.1, "balance_before": 50.0}})


def test_external_corpus_cli_exports_ledger_and_reconciles_offline(tmp_path, capsys):
    """验证 scripts/external_corpus.py 导出脱敏 --ledger / --raw 并离线执行 --reconcile。"""
    cfg = _single_cat_cfg(max_keep_per_category_per_run=1)
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    jev_ledger_path = tmp_path / "jev_ledger.json"
    raw_path = tmp_path / "kept.json"
    state_path = tmp_path / "state.json"

    X.main(["--config", str(cfg_path), "--state", str(state_path), "--mock", "--ledger", str(jev_ledger_path), "--raw", str(raw_path)])
    capsys.readouterr()

    jev_ledger = json.loads(jev_ledger_path.read_text(encoding="utf-8"))
    raw_doc = json.loads(raw_path.read_text(encoding="utf-8"))
    assert raw_doc["spend_ledger"] == jev_ledger
    assert jev_ledger["confirmed_spend"] > 0 and jev_ledger["currency"] == "USD"

    lc_ledger_path = tmp_path / "lc_ledger.json"
    lc_ledger_path.write_text(
        json.dumps({
            "service": "linkcheck.patrol",
            "provider": "tikhub",
            "currency": "CNY",
            "window_start": jev_ledger["window_start"],
            "window_end": jev_ledger["window_end"],
            "attempts": 10,
            "reserved": 0.72,
            "explicit_free": 0,
            "unknown_pending": 0,
            "confirmed_spend": 0.72,
            "kept_items": 10,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    recon_md_path = tmp_path / "recon.md"
    recon_json_path = tmp_path / "recon.json"
    expected_delta = round(jev_ledger["confirmed_spend"] + 0.10, 6)
    X.main([
        "--reconcile", str(jev_ledger_path), str(lc_ledger_path),
        "--account-delta", f"tikhub:{expected_delta}:USD",
        "--fx-cny-per-usd", "7.2",
        "--out", str(recon_md_path),
        "--ledger", str(recon_json_path),
    ])
    out_md = recon_md_path.read_text(encoding="utf-8")
    out_json = json.loads(recon_json_path.read_text(encoding="utf-8"))
    assert out_json["by_provider_account"]["tikhub"]["status"] == "reconciled"
    assert "已对齐" in out_md and "共享账户余额差只计一次" in out_md


def test_reconciliation_validates_delta_windows_and_mixed_currency_mapping_currency():
    """验证账户余额差时间窗与服务账本时间窗不匹配/部分重叠时绝不误判 reconciled，且跨币种字典形式差值必须显式带 currency。"""
    dec1_ledger = {
        "service": "jev.external_corpus",
        "provider": "tikhub",
        "currency": "USD",
        "window_start": "2026-12-01T01:00:00+00:00",
        "window_end": "2026-12-01T01:15:00+00:00",
        "attempts": 10,
        "reserved": 0.10,
        "explicit_free": 0,
        "unknown_pending": 0,
        "confirmed_spend": 0.10,
        "kept_items": 4,
    }
    # 1) 12 月 1 日账本 ($0.10) 对 12 月 2 日账户差值 ($0.10)：金额巧合相同但时间窗完全错位 → window_mismatch
    rec_disjoint = E.reconcile_account_ledgers(
        [dec1_ledger],
        account_deltas={
            "tikhub": {
                "balance_delta": 0.10,
                "currency": "USD",
                "window_start": "2026-12-02T00:00:00+00:00",
                "window_end": "2026-12-02T23:59:59+00:00",
            }
        },
    )
    acct_disjoint = rec_disjoint["by_provider_account"]["tikhub"]
    assert acct_disjoint["status"] == "window_mismatch"
    assert acct_disjoint["window_mismatch"] is True
    assert acct_disjoint["excluded_out_of_window_entries"] == 1
    assert acct_disjoint["attributed_confirmed_spend"] == 0.0
    assert acct_disjoint["unattributed_delta"] == 0.10
    assert "时间窗不匹配" in E.render_reconciliation_report(rec_disjoint)

    # 2) 账本时间窗跨出账户差值时间窗（部分重叠）→ window_mismatch
    partial_ledger = dict(
        dec1_ledger,
        window_start="2026-12-01T23:50:00+00:00",
        window_end="2026-12-02T00:10:00+00:00",
    )
    rec_partial = E.reconcile_account_ledgers(
        [partial_ledger],
        account_deltas={
            "tikhub": {
                "balance_delta": 0.10,
                "currency": "USD",
                "window_start": "2026-12-02",
                "window_end": "2026-12-02",
            }
        },
    )
    assert rec_partial["by_provider_account"]["tikhub"]["status"] == "window_mismatch"
    assert rec_partial["by_provider_account"]["tikhub"]["partial_overlap_entries"] == 1

    # 3) 跨币种（USD + CNY）时，字典形式的 account_deltas 省略 currency 必须报错（拒绝静默当成 USD）
    cny_ledger = {
        "service": "linkcheck.search_daily",
        "provider": "tikhub",
        "currency": "CNY",
        "window_start": "2026-12-01T01:00:00+00:00",
        "window_end": "2026-12-01T01:15:00+00:00",
        "attempts": 100,
        "reserved": 7.20,
        "explicit_free": 0,
        "unknown_pending": 0,
        "confirmed_spend": 7.20,
        "kept_items": 20,
    }
    usd_1 = dict(dec1_ledger, reserved=1.0, confirmed_spend=1.0)
    with pytest.raises(ValueError, match="须显式指定 currency"):
        E.reconcile_account_ledgers(
            [usd_1, cny_ledger],
            account_deltas={"tikhub": {"balance_delta": 2.0}},
            fx_cny_per_usd=7.2,
        )

