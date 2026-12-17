# -*- coding: utf-8 -*-
"""external-corpus.yml 的形态守卫（2026-10-08，TV 审计 A-08 / 运维 9；2026-11-04 加写库密钥前置检查，审计 11-02 F16）。

钉的是【被禁止的形态】：
  · 缺写库密钥时先花钱 —— 以前照样抓取、判定，写库那步退 0、job 绿、cache 存下 seen state，下周这批被跳过；
  · 写库步带 continue-on-error —— run 步在写库前已 save_state，写库失败而 job 绿 = actions/cache 把 seen-but-unwritten
    的 state 存下来，账本没这批、known_ids 也没有，下周按 seen 跳过：那一周静默丢；
  · 定时跑在整点 —— GitHub 整点队列漂得最厉害；
  · 没有 concurrency 组 —— 手动触发撞上定时跑，两个 run 各恢复同一份 state、各花一遍钱、后存的 cache 盖掉先存的；
  · 密钥挂在 job 级（pip install 那步也看得到）、dry_run / fresh_state 是自由文本（填 yes / 是 就真跑付费抓取）—— 2026-12-17 ROC1.0 审查；
  · 把 out/ 整个当产物上传 —— 公开仓的产物任何登录用户都能下载，rows.json / kept.json / 两份 SQL 带第三方作者昵称、user_id、
    正文和笔记 id（D-234 ROC1.0 审查）。只许传公开版报告 out/summary.md 和公开诊断 out/diag.json，短期保存。
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows" / "external-corpus.yml"


def _doc() -> dict:
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


def _write_step() -> dict:
    steps = _doc()["jobs"]["crawl"]["steps"]
    hits = [s for s in steps if "apply_rows.py" in str(s.get("run", "")) and "--check-env" not in str(s.get("run", ""))]
    assert len(hits) == 1, "写库步（apply_rows.py rows.json）应该恰有一个"
    return hits[0]


def test_db_secrets_checked_before_any_paid_call():
    """缺 SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY 时在 known_ids、抓取（TikHub + Jev）之前就红（AU-F16）。"""
    steps = _doc()["jobs"]["crawl"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    check = [i for i, r in enumerate(runs) if "apply_rows.py --check-env" in r]
    assert len(check) == 1, "要有一步 apply_rows.py --check-env"
    first_paid = min(i for i, r in enumerate(runs) if "external_corpus.py" in r and "--dry-run" not in r)
    known = next(i for i, r in enumerate(runs) if "known_external_ids.py" in r)
    assert check[0] < known < first_paid, "密钥检查要排在 known_ids 和抓取之前"
    step = steps[check[0]]
    assert not step.get("continue-on-error"), "密钥检查不能 continue-on-error：缺密钥就该红"
    cond = str(step.get("if", ""))
    assert "always()" not in cond and "dry_run" in cond, "只在 dry_run 时跳过（dry_run 不联网、不写库）"
    env = step.get("env") or {}
    assert {"SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"} <= set(env), "写库密钥要挂在检查那一步的 env 上，它才看得到"


def test_db_write_failure_must_make_the_job_red():
    step = _write_step()
    assert not step.get("continue-on-error"), (
        "写库步不能 continue-on-error：job 绿 + cache 存下 seen state + 账本没这批 = 那一周静默丢（A-08）")
    assert "always()" in str(step.get("if", "")), "run 步 systemic 红时也要尝试写已有的行"


def test_schedule_is_off_the_hour_and_twice_weekly():
    d = _doc()
    crons = [x["cron"] for x in d[True]["schedule"]] if True in d else [x["cron"] for x in d["on"]["schedule"]]
    assert len(crons) == 1
    minute, hour, dom, mon, dow = crons[0].split()
    assert minute != "0", "定时跑别放整点（GitHub 整点队列漂得最厉害）"
    assert dow == "1,4" and dom == "*" and mon == "*", "每周一、周四各一次（2026-11-03 起；改了要同步 config 的每月上限和每月最坏花费）"
    assert hour == "3", "小时不动：docs/29 登记的是 03:07 UTC，改了要同步登记册"


def test_known_ids_step_uses_the_ledger_aware_script():
    """known_ids 那一步必须跑 known_external_ids.py (它只收账本写齐的); 换成直接读 external_notes 就会把
    "external_notes 写成、账本写炸"的那批永久跳过 (codex review on #6, P1)。"""
    steps = _doc()["jobs"]["crawl"]["steps"]
    hits = [s for s in steps if "known_external_ids.py" in str(s.get("run", ""))]
    assert len(hits) == 1 and "state/known_ids.txt" in hits[0]["run"]
    src = (ROOT / "scripts" / "known_external_ids.py").read_text(encoding="utf-8")
    assert "note_feature_answers" in src and "complete_ids" in src, "known_ids 的判据必须看账本, 不能只看 external_notes"


def test_single_flight_concurrency_group():
    d = _doc()
    conc = d.get("concurrency")
    assert isinstance(conc, dict) and conc.get("group") == "external-corpus", "要有 concurrency 组：手动触发撞上定时跑不能并行"
    assert conc.get("cancel-in-progress") is False, "排队等，不打断在飞的那次（它已经花了钱）"


def _step_by_run(fragment: str) -> dict:
    hits = [s for s in _doc()["jobs"]["crawl"]["steps"] if fragment in str(s.get("run", ""))]
    assert len(hits) == 1, f"应该恰有一步的 run 含 {fragment!r}"
    return hits[0]


def test_secrets_only_on_the_steps_that_use_them():
    """密钥不挂 job 级：pip install 那步一把都看不到（依赖只写了下限，被劫持的传递依赖在安装阶段就能读 env）。"""
    job = _doc()["jobs"]["crawl"]
    assert "secrets." not in str(job.get("env") or {}), "job 级 env 不能放密钥"
    pip = _step_by_run("pip install")
    assert "secrets." not in str(pip.get("env") or {})
    db = {"SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"}
    paid = {"TIKHUB_API_KEY", "TYPESAFE_API_KEY"}
    assert set(_step_by_run("known_external_ids.py").get("env") or {}) == db
    assert set(_step_by_run("--known-ids state/known_ids.txt").get("env") or {}) == paid, "抓取 + 判定只要 TikHub 和 Jev 两把，不要写库密钥"
    assert set(_write_step().get("env") or {}) == db
    assert not _step_by_run("external_corpus.py --dry-run").get("env"), "dry run 不联网，一把密钥都不给"


def test_manual_switches_are_booleans_and_token_is_read_only():
    d = _doc()
    on = d[True] if True in d else d["on"]
    inputs = on["workflow_dispatch"]["inputs"]
    for name in ("dry_run", "fresh_state"):
        assert inputs[name].get("type") == "boolean" and inputs[name].get("default") is False, (
            f"{name} 要是布尔输入：自由文本填 yes / 是 都不等于 true，会真跑付费抓取")
    assert d.get("permissions") == {"contents": "read"}, "GITHUB_TOKEN 只给读权限"


def test_only_the_public_summary_and_diag_are_uploaded():
    """公开产物只有 summary.md（计数和出错原因，不列笔记 id）和 diag.json（S-18 键名骨架等只有结构的诊断，报告和告警里指的就是它）：
    rows.json / kept.json / 两份 SQL / 带 id 的 report.md 都不上传（D-234）。写库失败照旧 job 红、cache 不存、下一趟重抓，不靠产物补写。"""
    steps = _doc()["jobs"]["crawl"]["steps"]
    uploads = [s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(uploads) == 1, "只该有一步上传产物"
    up = uploads[0]["with"]
    assert str(up["path"]).split() == ["out/summary.md", "out/diag.json"], "只传公开版报告和公开诊断，别的产物带第三方作者、正文和笔记 id"
    assert 1 <= int(up["retention-days"]) <= 3, "公开版报告也只短期保存"
    assert "always()" in str(uploads[0].get("if", "")) and "out/summary.md" in str(uploads[0].get("if", ""))
    run = _step_by_run("--known-ids state/known_ids.txt")["run"]
    assert "--summary out/summary.md" in run and "--diag out/diag.json" in run, "抓取那步要写出公开版报告和公开诊断，上传的就是它们"
    assert steps.index(uploads[0]) > steps.index(_write_step()), "上传排在写库之后：不再是补写用的恢复产物"
