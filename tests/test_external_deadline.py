# -*- coding: utf-8 -*-
"""外部语料：脚本自己的截止时间（D-234，ROC1.0 审查）。

以前 run_once 的循环完全不看墙钟，state 和产物都在它返回之后才写；被 job 的 timeout-minutes 掐断时，
已经付费拿到的全文和判定一条都进不了库，seen state 也没存，下一趟全部重付。
现在：每页搜索前、每条笔记前各查一次截止时间，到点抛 DeadlineReached（BudgetExceeded 的子类），走预算用完那条收尾路径：
stopped_reason 写明、已判完的照常入账本、state 照常保存、预算账本口径不变。全合成，不联网、不花钱。"""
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
import scripts.external_corpus as X  # noqa: E402


def _banks():
    return (B.load_bank(ROOT / "banks" / "external_triage_v0.1.yaml", name="external_triage_v0.1"),
            B.load_bank(ROOT / "banks" / "vendor" / "feature_questions_v0_1.yaml", name="feature_questions_v0_1"))


def _cfg() -> dict:
    return yaml.safe_load((ROOT / "config" / "external_corpus.yaml").read_text(encoding="utf-8"))


class Ticks:
    """注入的时钟：每读一次加 1（run_once 每页搜索前、每条笔记前各读一次）。"""

    def __init__(self):
        self.n = 0

    def __call__(self) -> float:
        self.n += 1
        return float(self.n)


def test_deadline_is_a_budget_stop():
    assert issubclass(E.DeadlineReached, E.BudgetExceeded), "要走现有「预算到了就停」那条收尾路径"


def test_deadline_stops_the_run_and_keeps_what_was_paid_for():
    triage, fq = _banks()
    cfg = _cfg()
    prov = E.TikHubClient(budget=E.Budget(limit_usd=float(cfg["budget_usd_per_run"])), mock=True)
    state = {"seen": {}, "monthly": {}}
    clock = Ticks()
    # 每页搜索前、每条笔记前各读一次：前 30 次都没到点（30 = 发出去的搜索页数 + 看了的笔记数），第 31 次到点
    rep = E.run_once(cfg, prov, JevClient(mock=True), triage, fq, state, deadline=31.0, clock=clock)
    assert "截止时间" in rep.stopped_reason and clock.n == 31
    assert rep.systemic_failure == "", "已经判完的照常入库：到点停只告警，不红"
    assert rep.search_attempts >= 1 and rep.search_attempts + rep.processed == 30
    assert len(state["seen"]) == rep.processed - rep.note_errors, "看完了的照常进 seen；到点那条没看、不进 seen"
    assert rep.judged >= 1 and rep.rows and len(rep.kept_notes) == rep.judged
    assert {r["subject_id"] for r in rep.rows} == {n["note_id"] for n in rep.kept_notes}
    # 预算账本照旧：只有真发出去的搜索和取全文计费，到点之后一次都不再发
    detail_calls = sum(s["detail_calls"] for s in rep.per_category.values())
    assert rep.attempts == rep.search_attempts + detail_calls == prov.budget.attempts
    assert "提前停止" in E.render_report(rep, cfg)


def test_no_deadline_means_unchanged_behaviour():
    triage, fq = _banks()
    cfg = _cfg()
    cfg["categories"] = cfg["categories"][:1]
    cfg["max_keep_per_category_per_run"] = 3

    def run(**kw):
        prov = E.TikHubClient(budget=E.Budget(limit_usd=float(cfg["budget_usd_per_run"])), mock=True)
        return E.run_once(cfg, prov, JevClient(mock=True), triage, fq, {"seen": {}, "monthly": {}}, **kw)

    a, b = run(), run(deadline=float("inf"))
    assert a.stopped_reason == b.stopped_reason == "" and a.processed == b.processed and a.rows == b.rows


def test_cli_writes_products_and_state_when_the_deadline_hits(tmp_path, monkeypatch):
    """脚本层：默认带 45 分钟截止时间；到点照常写出报告、rows.json、kept.json 和 state（以前这些都在 run_once 返回之后才写，被掐断就全丢）。"""
    seen_deadlines = []
    real = X.run_once
    calls = {"n": 0}

    def fast_clock() -> float:                          # 第一页搜索、前 5 条笔记照常，之后到点
        calls["n"] += 1
        return 0.0 if calls["n"] <= 6 else float("inf")

    def spy(*a, **kw):
        seen_deadlines.append(kw.get("deadline"))
        return real(*a, **dict(kw, clock=fast_clock if kw.get("deadline") is not None else kw.get("clock", E.time.monotonic)))

    monkeypatch.setattr(X, "run_once", spy)
    state = tmp_path / "state.json"
    out = {k: tmp_path / f"{k}.out" for k in ("report", "rows", "raw")}
    X.main(["--mock", "--state", str(state), "--out", str(out["report"]), "--rows", str(out["rows"]), "--raw", str(out["raw"])])
    assert seen_deadlines and seen_deadlines[0] is not None
    assert state.exists() and json.loads(state.read_text(encoding="utf-8"))["seen"], "state 照常保存"
    assert "截止时间" in out["report"].read_text(encoding="utf-8")
    rows = json.loads(out["rows"].read_text(encoding="utf-8"))
    kept = json.loads(out["raw"].read_text(encoding="utf-8"))["kept"]
    assert {r["note_id"] for r in rows["external_notes"]} == {n["note_id"] for n in kept}
    # --deadline-min 0：不设截止时间
    seen_deadlines.clear()
    X.main(["--mock", "--dry-run", "--state", str(tmp_path / "s2.json"), "--deadline-min", "0"])
    assert seen_deadlines == [None]
