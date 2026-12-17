# -*- coding: utf-8 -*-
"""外部语料：Jev 持续失败时的熔断（JEV_PROBE）。

以前：只有取全文连续失败（DETAIL_PROBE）会整次停；Jev 密钥失效 / 限流 / 模型改名时每条候选都 JevError、记错继续，
取全文上限按 detail_calls 算、一直是 0，于是每个品类的 4 词 × 2 排序 × 2 页都搜完（默认配置 128 页全额付费），最后才按「全部失败」变红。
现在：连续 JEV_PROBE 篇 Jev 失败或没判成就整次停；一篇都没入账本照旧红，已经判完的照常入库。全合成，不联网、不花钱。"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from judge import banks as B  # noqa: E402
from judge import external as E  # noqa: E402
from judge.jev_client import JevClient, JevError  # noqa: E402

FQ = ROOT / "banks" / "vendor" / "feature_questions_v0_1.yaml"


def _banks():
    return (B.load_bank(ROOT / "banks" / "external_triage_v0.1.yaml", name="external_triage_v0.1"),
            B.load_bank(FQ, name="feature_questions_v0_1"))


def _cfg() -> dict:
    return yaml.safe_load((ROOT / "config" / "external_corpus.yaml").read_text(encoding="utf-8"))


def _full_search_pages(cfg: dict) -> int:
    return sum(len(c["keywords"]) for c in cfg["categories"]) * len(cfg["sorts"]) * int(cfg["pages_per_sort"])


def _kind(body: dict) -> str:
    return "triage" if "on_topic" in body["questions"] else "other"


class ScriptedJev:
    """mock Jev；fail(kind, n) 为真的那次调用抛 JevError（kind = triage / other，n = 这一类的第几次，从 1 数）。"""
    mock = True

    def __init__(self, fail):
        self.inner, self.fail, self.n = JevClient(mock=True), fail, Counter()

    def call(self, body):
        k = _kind(body)
        self.n[k] += 1
        if self.fail(k, self.n[k]):
            raise JevError("鉴权失败（HTTP 401）：检查 TYPESAFE_API_KEY。")
        return self.inner.call(body)


def test_dead_jev_key_stops_after_jev_probe_notes_instead_of_paying_every_search_page():
    triage, fq = _banks()
    cfg = _cfg()
    full = _full_search_pages(cfg)
    assert full > 10, "默认配置一趟要搜很多页：熔断要在第一页就停"
    prov = E.TikHubClient(budget=E.Budget(limit_usd=float(cfg["budget_usd_per_run"])), mock=True)
    state = {"seen": {}, "monthly": {}}
    rep = E.run_once(cfg, prov, ScriptedJev(lambda k, n: True), triage, fq, state)
    assert rep.processed == E.JEV_PROBE and rep.note_errors == E.JEV_PROBE
    assert rep.search_attempts == 1 and rep.search_attempts < full, "第一页 20 条里连着 JEV_PROBE 条 Jev 失败就停，不再翻后面的页"
    assert rep.fetched == 0 and rep.judged == 0 and rep.rows == [] and state["seen"] == {}
    assert "连续" in rep.stopped_reason and "Jev" in rep.stopped_reason
    assert rep.systemic_failure, "一篇都没入账本：照旧红"
    # 预算账本照旧：只有发出去的那 1 次搜索计费，不多不少
    assert rep.attempts == rep.search_attempts == rep.reserved_calls == 1
    assert "提前停止" in E.render_report(rep, cfg) and "系统性故障" in E.render_report(rep, cfg)


def test_jev_dying_mid_run_keeps_judged_notes_and_only_warns():
    triage, fq = _banks()
    cfg = _cfg()
    cfg["max_keep_per_category_per_run"] = 3
    # 先正常判一阵（第一个品类判满 3 篇），之后分诊一律失败
    state = {"seen": {}, "monthly": {}}
    prov = E.TikHubClient(budget=E.Budget(limit_usd=float(cfg["budget_usd_per_run"])), mock=True)
    rep = E.run_once(cfg, prov, ScriptedJev(lambda k, n: k == "triage" and n > 40), triage, fq, state)
    assert rep.judged >= 1 and rep.rows, "Jev 挂之前判完的照常入账本"
    assert "连续" in rep.stopped_reason and "Jev" in rep.stopped_reason
    assert rep.systemic_failure == "", "已经有入账本的：中途断掉只告警，不红"
    assert rep.search_attempts < _full_search_pages(cfg)
    tail = [e for _, e in rep.errors][-E.JEV_PROBE:]
    assert len(tail) == E.JEV_PROBE and all(e.startswith("JevError") for e in tail)


def test_intermittent_jev_failures_below_the_probe_do_not_stop_the_run():
    triage, fq = _banks()
    cfg = _cfg()
    cfg["categories"] = cfg["categories"][:1]
    cfg["max_keep_per_category_per_run"] = 3
    state = {"seen": {}, "monthly": {}}
    # 每 JEV_PROBE 次分诊只成一次：连续失败最多 JEV_PROBE - 1 篇，判成一篇就清零
    rep = E.run_once(cfg, E.TikHubClient(budget=E.Budget(limit_usd=6.0), mock=True),
                     ScriptedJev(lambda k, n: k == "triage" and n % E.JEV_PROBE != 0), triage, fq, state)
    assert rep.processed > E.JEV_PROBE and rep.note_errors >= E.JEV_PROBE
    assert "Jev" not in rep.stopped_reason
