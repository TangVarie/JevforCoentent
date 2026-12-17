#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""外部语料 · 定时限额抓取（供应商 TikHub）。量级、频率、预算全在 config/external_corpus.yaml 里。

  python3 scripts/external_corpus.py --dry-run                     # 只算要花多少钱、搜多少页，不联网
  python3 scripts/external_corpus.py --probe --keyword 戒烟          # 花 1 次请求看原始返回，钉字段
  python3 scripts/external_corpus.py --out out/report.md --summary out/summary.md --diag out/diag.json --sql out/answers.sql --notes-sql out/external_notes.sql --rows out/rows.json
  python3 scripts/external_corpus.py --mock ...                    # 假供应商 + 假 Jev，跑通流程；state 默认落到临时目录，不碰仓里的

产物：运行报告（md；--summary 另出不列笔记 id 的公开版）、公开诊断（--diag，只有结构和计数）、账本 SQL（note_feature_answers，subject_type = external_note，run_tag = external）、
外部笔记表 SQL（truth_vault.external_notes，migrations/notes_v1_18）、rows.json（两张表的行，给 scripts/apply_rows.py 经 PostgREST 写库）、
state/external_corpus_state.json（去重、月度计数、取不到正文的趟数 detail_fail）。
定时：.github/workflows/external-corpus.yml 每周一、周四各跑一次；改频率改 cron，改量级改 config。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from judge.banks import load_bank  # noqa: E402
from judge.core import rows_to_sql  # noqa: E402
from judge.external import (  # noqa: E402
    Budget,
    SearchUnparseable,
    TikHubClient,
    TikHubHTTPError,
    external_note_rows,
    load_state,
    normalize_currency,
    public_diagnostics,
    reconcile_account_ledgers,
    render_reconciliation_report,
    render_report,
    rows_to_sql_external,
    run_once,
    save_state,
)
from judge.jev_client import JevClient, JevError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "config" / "external_corpus.yaml"
STATE = ROOT / "state" / "external_corpus_state.json"
# 自己的截止时间（分钟，从脚本开跑算）：workflow 的 job 是 timeout-minutes: 60，被它掐断时产物和 state 全丢、钱照花。
# 同一个 job 里，开跑前 pip、known ids（约 36 秒）已用掉几分钟，跑完还要上传产物、写库（约 25 秒）：45 分钟给两头都留出余量。到点走预算用完那条收尾路径。
DEADLINE_MIN = 45.0

def mock_state_path() -> Path:
    """--mock 每次一个新的临时 state 文件：假供应商的 note_id 是确定性的，复用同一份 state 第二次跑就全是重复、零产物。"""
    fd, name = tempfile.mkstemp(prefix="judge_external_corpus_mock_", suffix=".json"); os.close(fd)
    return Path(name)


def plan(cfg: dict) -> dict:
    cats = cfg.get("categories") or []
    searches = sum(len(c.get("keywords") or []) for c in cats) * len(cfg.get("sorts") or [1]) * int(cfg.get("pages_per_sort", 1))
    fetch_cap = len(cats) * int(cfg.get("max_keep_per_category_per_run", 40))
    cur = normalize_currency(cfg.get("currency"))
    b = Budget.from_config(cfg)
    worst = round((searches + fetch_cap) * b.price_per_call, 2)
    out = {
        "categories": len(cats),
        "search_calls": searches,
        "fetch_cap": fetch_cap,
        "currency": cur,
        "worst_case_usd": worst if cur == "USD" else None,
        "budget_usd": cfg.get("budget_usd_per_run") if cur == "USD" else None,
        "worst_case": worst,
        "budget": b.limit,
        "monthly_notes_cap": len(cats) * int(cfg.get("max_keep_per_category_per_month", 160)),
    }
    return out


def _probe_spend_line(budget: Budget) -> str:
    cur = budget.currency
    return (
        f"币种 {cur} · 尝试 {budget.attempts} 次 · 预留 {budget.reserved:.2f} {cur}"
        f" · 明确免单 {budget.explicit_free} 次 · 结果未知（待核） {budget.unknown_pending} 次"
        f" · 确认实扣（花费） {budget.confirmed_spend:.2f} {cur}"
    )


def _parse_account_deltas(specs: list[str]) -> dict:
    """解析命令行 --account-delta PROVIDER:DELTA[:CURRENCY]（仅允许差值，禁止绝对余额或密钥）。"""
    out = {}
    for spec in specs or []:
        parts = [p.strip() for p in str(spec).split(":")]
        if len(parts) not in (2, 3) or not parts[0]:
            raise ValueError(f"非法的 --account-delta 格式：{spec!r}（应为 provider:delta[:currency]）")
        prov = parts[0].lower()
        delta = float(parts[1])
        entry: dict = {"balance_delta": delta}
        if len(parts) == 3 and parts[2]:
            entry["currency"] = normalize_currency(parts[2])
        out[prov] = entry
    return out


def main(argv: list[str] | None = None):
    started = time.monotonic()
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(CFG))
    ap.add_argument("--state", help=f"去重状态文件；默认 {STATE}，--mock 时默认每次新建一个临时文件（不污染真实 state）")
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--probe", action="store_true"); ap.add_argument("--keyword", default="戒烟")
    ap.add_argument("--mock", action="store_true"); ap.add_argument("--out"); ap.add_argument("--sql"); ap.add_argument("--notes-sql"); ap.add_argument("--raw")
    ap.add_argument("--ledger", help="导出本次运行的脱敏分项费用账本 JSON（供与 linkcheck 按账户核对，不含任何密钥或绝对余额）")
    ap.add_argument("--reconcile", nargs="+", help="离线按账户核对多份脱敏分项账本 JSON（不联网、不读密钥）")
    ap.add_argument("--account-delta", action="append", default=[], help="共享供应商账户余额差：provider:delta[:currency]（只计一次）")
    ap.add_argument("--fx-cny-per-usd", type=float, default=None, help="跨币种对账时的显式参考汇率（如 7.2），未提供时分币种独立列示")
    ap.add_argument("--rows", help="两张表的行写成 JSON（{run_id, external_notes, answers}），给 scripts/apply_rows.py 经 PostgREST 写库")
    ap.add_argument("--summary", help="公开版运行报告（计数和出错原因，不列笔记 id，本来就不带作者、user_id、正文）：workflow 把它当公开产物上传")
    ap.add_argument("--diag", help="公开诊断 JSON（session_stats / session_probes / 去掉 note_id 的 detail_samples / 只剩结构的 search_samples）："
                                   "workflow 随 --summary 一起上传；kept.json 不上传")
    ap.add_argument("--known-ids", help="已在账本里的 external note_id 列表文件（一行一个），用于去重")
    ap.add_argument("--deadline-min", type=float, default=DEADLINE_MIN,
                    help=f"这次运行自己的截止时间（分钟，从开跑算，默认 {DEADLINE_MIN:g}；≤0 不设）：到点整次停，产物和 state 照常写出")
    args = ap.parse_args(argv)
    if args.reconcile:
        entries = []
        for path_str in args.reconcile:
            loaded = json.loads(Path(path_str).read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("spend_ledger"), dict):
                loaded = loaded["spend_ledger"]
            if isinstance(loaded, list):
                entries.extend(loaded)
            else:
                entries.append(loaded)
        deltas = _parse_account_deltas(args.account_delta)
        reconciled = reconcile_account_ledgers(entries, account_deltas=deltas, fx_cny_per_usd=args.fx_cny_per_usd)
        md = render_reconciliation_report(reconciled)
        if args.out:
            Path(args.out).write_text(md, encoding="utf-8")
        if args.ledger:
            Path(args.ledger).write_text(json.dumps(reconciled, ensure_ascii=False, indent=1), encoding="utf-8")
        print(md)
        return
    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    # 目前只实现了 tikhub（2026-12-17，ROC1.0 审查）：下面不管 provider 写什么都构造 TikHubClient、用 TIKHUB_API_KEY，
    # provider 只进报告标签和对账口径（tikhub 默认按和 linkcheck 共用账户、余额差只计一次）。写成别家照样花 TikHub 的钱，
    # 报告和对账却标成另一家，所以直接拒跑；要换供应商先在这里接上那一家的客户端。
    provider_name = str((cfg or {}).get("provider") or "tikhub").strip().lower() or "tikhub"
    if provider_name != "tikhub":
        sys.exit(f"config 的 provider={provider_name!r}：目前只实现 tikhub（抓取永远走 TikHubClient），不跑")
    p = plan(cfg)
    cur_unit = "美元" if p["currency"] == "USD" else ("元" if p["currency"] == "CNY" else p["currency"])
    print(f"计划：{p['categories']} 个品类，搜索 {p['search_calls']} 页，最多取全文 {p['fetch_cap']} 篇，最坏花费 {p['worst_case']} {cur_unit}（上限 {p['budget']} {cur_unit}），本月最多留 {p['monthly_notes_cap']} 篇")
    if args.dry_run and not args.mock:
        return
    state_path = Path(args.state) if args.state else (mock_state_path() if args.mock else STATE)
    if args.mock and not args.state:
        print(f"mock：state 落到 {state_path}（每次新建）")
    budget = Budget.from_config(cfg)
    try:
        provider = TikHubClient(budget=budget, mock=args.mock)
    except RuntimeError as exc:
        sys.exit(str(exc))
    if args.probe:
        try:
            notes, raw = provider.search(args.keyword, 1, "general", cfg.get("note_type"))
        except (SearchUnparseable, TikHubHTTPError) as exc:
            sys.exit(f"{exc}\n{_probe_spend_line(budget)}")
        print(json.dumps(raw, ensure_ascii=False)[:3000]); print(f"\n识别出 {len(notes)} 条笔记；{_probe_spend_line(budget)}"); return
    try:
        jev = JevClient(mock=args.mock)
    except JevError as exc:
        sys.exit(str(exc))
    triage = load_bank(ROOT / "banks" / "external_triage_v0.1.yaml", name="external_triage_v0.1")
    fq = load_bank(ROOT / "banks" / "vendor" / "feature_questions_v0_1.yaml", name="feature_questions_v0_1")
    state = load_state(state_path)
    known = set(Path(args.known_ids).read_text(encoding="utf-8").split()) if args.known_ids else set()
    deadline = started + args.deadline_min * 60 if args.deadline_min > 0 else None
    rep = run_once(cfg, provider, jev, triage, fq, state, known_ids=known, dry_run=args.dry_run, deadline=deadline)
    if not args.dry_run:
        save_state(state_path, state)
    run_id = "ext-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    report = render_report(rep, cfg)
    public_report = render_report(rep, cfg, public=True)
    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
    if args.summary:
        Path(args.summary).write_text(public_report, encoding="utf-8")
    # 公开仓的 Actions 日志不列第三方笔记 id（D-234，同 known_external_ids / TV check_public_log 口径）：打公开版；
    # 完整版只写 --out（本机排查用）。本机照旧打完整版。
    print(public_report if os.environ.get("GITHUB_ACTIONS") == "true" else report)
    spend_ledger = rep.spend_ledger(cfg)
    if args.ledger:
        Path(args.ledger).write_text(json.dumps(spend_ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    note_rows = external_note_rows(rep.kept_notes, run_id)
    if args.sql:
        Path(args.sql).write_text(rows_to_sql(rep.rows), encoding="utf-8")
    if args.notes_sql:
        Path(args.notes_sql).write_text(rows_to_sql_external(note_rows), encoding="utf-8")
    if args.rows:
        Path(args.rows).write_text(json.dumps({"run_id": run_id, "external_notes": note_rows, "answers": rep.rows}, ensure_ascii=False), encoding="utf-8")
    if args.raw:
        Path(args.raw).write_text(json.dumps({"run_id": run_id, "kept": rep.kept_notes, "detail_samples": rep.detail_samples,
                                              "search_samples": rep.search_samples, "session_probes": rep.session_probes,
                                              "session_stats": rep.session_stats, "spend_ledger": spend_ledger}, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.diag:
        # 报告和告警里「见公开诊断 diag.json」指的就是这份；只有结构和计数，不带笔记 id、作者、正文（D-234）
        Path(args.diag).write_text(json.dumps({"run_id": run_id, **public_diagnostics(rep)}, ensure_ascii=False, indent=1), encoding="utf-8")
    for w in rep.warnings:
        print(f"::warning::{w}", file=sys.stderr)
    if rep.stopped_reason:
        # 只告警不改退出码：job 一红，actions/cache 就不保存 state、写库步也被跳过，这周花钱看过的下周会重看。
        print(f"::warning::运行提前停止：{rep.stopped_reason}（产物与 state 已写出）", file=sys.stderr)
    if rep.systemic_failure:
        # 全部失败时 state 本来就没变化、也没有东西可写库，让 job 红是唯一能被人看见的信号
        print(f"::error::{rep.systemic_failure}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
