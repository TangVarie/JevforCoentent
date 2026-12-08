# -*- coding: utf-8 -*-
"""Jev 1.13 → 1.14 切换（D-192 第 5 条；owner 12-07 同意，truth-vault DECISIONS D-199 第 2 条）。零付费调用。

钉住三件事：
  · 写手评论工具和评论回填用的 comment_reader_v0.7 和 D-112 验收的 v0.6 只差模型一行（另两行是剔出 digest 的元数据）；
  · 在用的题库（每个家族的最新版）和代码默认都是 jev-1.14.0；切换时已被取代的老版本和已有的候选（按名字列）照旧是 1.13.0，gold 不写模型；
  · D-112 / D-192 的合同和评测产物一个字节都没动（评测器靠它们核对 1.13 存档）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BANKS = ROOT / "banks"
OLD, NEW = "jev-1.13.0", "jev-1.14.0"
V6_SHA = "a0c04acf37cb05005ed2f3c01ae3b0410221a392da39b665b25879a678cd534d"
V7_SHA = "297646dbc8faf33495c6804d1fb41348f5ec349d40ec1b3497fcba9325d8f8f0"
META = ("status:", "frozen_sha256:")   # 顶格这两行不进 digest（TV 的规范化算法）


def _model_line(path: Path):
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.startswith("model:")]
    return lines[0].split(":", 1)[1].strip() if lines else None


def test_v07_is_v06_with_only_the_model_changed():
    v6 = (BANKS / "comment_reader_v0.6.yaml").read_text(encoding="utf-8").splitlines()
    v7 = (BANKS / "comment_reader_v0.7.yaml").read_text(encoding="utf-8").splitlines()
    assert len(v6) == len(v7)
    differing = [(a, b) for a, b in zip(v6, v7) if a != b]
    assert [b for _, b in differing if not b.startswith(META)] == [f"model: {NEW}"]
    assert [a for a, _ in differing if not a.startswith(META)] == [f"model: {OLD}"]
    # 结尾换行也一样（digest 对字节算）
    assert (BANKS / "comment_reader_v0.6.yaml").read_bytes().endswith(b"\n") == (BANKS / "comment_reader_v0.7.yaml").read_bytes().endswith(b"\n")


def test_v07_digest_and_model_are_pinned_and_v06_is_untouched():
    from judge.banks import load_bank
    from judge.spans import bank_digest

    v7, v6 = load_bank(BANKS / "comment_reader_v0.7.yaml"), load_bank(BANKS / "comment_reader_v0.6.yaml")
    assert (v7.model, v7.sha256, v7.version) == (NEW, V7_SHA, "cb-v0.6-candidate4")
    assert (v6.model, v6.sha256, v6.version) == (OLD, V6_SHA, "cb-v0.6-candidate4")
    assert [q.id for q in v7.questions] == [q.id for q in v6.questions]
    # frozen_sha256 行写的就是规范化 digest
    for path, sha in ((BANKS / "comment_reader_v0.7.yaml", V7_SHA), (BANKS / "comment_reader_v0.6.yaml", V6_SHA)):
        assert bank_digest(path.read_bytes()) == sha
        assert f"frozen_sha256: {sha}" in path.read_text(encoding="utf-8").splitlines()


def test_writer_comment_tool_and_backfill_use_v07():
    import importlib.util

    from judge.comment_api import READER_BANK

    spec = importlib.util.spec_from_file_location("backfill_comments_switch", ROOT / "scripts" / "backfill_comments.py")
    B = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(B)
    assert READER_BANK == B.READER_NAME == "comment_reader_v0.7"
    assert B.READER == BANKS / "comment_reader_v0.7.yaml"


# 切换那一刻已经被取代 / 已有的候选：按名字钉在 1.13.0。以后再升版本、再写 1.14 的候选，不受这条约束。
FROZEN_ON_113 = ("comment_ops_v0.1", "comment_reader_v0.3", "comment_reader_v0.4", "comment_reader_v0.6",
                 "comment_thread_v0.2", "comment_thread_v0.3", "human_feel_para_v0.1")
CANDIDATES_ON_113 = ("comment_reader_v0.5_candidate.yaml", "comment_reader_v0.5_candidate1.yaml",
                     "comment_reader_v0.5_candidate2.yaml", "comment_reader_v0.6_candidate4.yaml")


def test_live_banks_are_on_114_and_old_candidate_gold_banks_stay_on_113():
    from judge.api import latest_banks
    from judge.banks import discover

    found = discover(BANKS)
    latest = latest_banks(found)
    for name in FROZEN_ON_113:
        assert _model_line(found[name]) == OLD, name
    for name, path in found.items():
        model = _model_line(path)
        if path.parent.name == "vendor":
            assert model is None, name          # TV 的 fq 题库不写模型，用代码默认（见下一条）
        elif name in latest:
            assert model == NEW, name           # 每个家族的最新版都在 1.14 上
    for fname in CANDIDATES_ON_113:
        assert _model_line(BANKS / "candidates" / fname) == OLD, fname
    for path in sorted((BANKS / "gold").glob("*.yaml")):
        assert _model_line(path) is None, path.name     # gold 不写模型（不送 Jev 判），别给它加


def test_code_defaults_are_114():
    from judge.banks import discover, load_bank, load_bank_data
    from judge.loop import compile_project_bank

    assert load_bank(discover(BANKS)["feature_questions_v0_1"]).model == NEW     # fq：aw_version primary、外部语料、fq_shadow
    assert load_bank_data({"questions": []}, "rules-inline").model == NEW          # 写作台 rulecompile 的内联题库（shadow-rules）
    assert compile_project_bank({}).model == NEW


def test_d112_and_d192_contracts_and_results_are_byte_identical():
    """切换不改评测：这些文件改了，1.13 存档的重算和 D-192 的结论就对不上了。"""
    pinned = {
        "config/jev_upgrade_1_14_contract.json": "8438dff11b6524551189a17ca363db73ac681010566243534c9ec15efbed2f80",
        "docs/jev-upgrade-1.14/answers.json": "502c190e5b8d7b1f1ac42872cfec7472dc62bf165a7fa718dc5b65fd5c864af5",
        "docs/jev-upgrade-1.14/summary.json": "aef98151d71e30570e066da2184515d2e20e174fec439d5bcc75b43bffdbc8da",
        "config/comment_gate_d112_contract.json": "c0628c61a102366eb6107e41a61cf7c24d96961e4053395472ca53dac1fb6367",
        "config/comment_gate_d112_reference.json": "01023661ff5c3b74f7cee66f59c20bf02903204746c6d8470a4606ee5980c98a",
        "config/comment_candidate4_diagnostic_contract.json": "d348f4605fe50c79492eaedc2efc2e00450e68579b4644a2b9d8247ea4bdb998",
    }
    for rel, sha in pinned.items():
        assert hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() == sha, rel
    contract = json.loads((ROOT / "config/jev_upgrade_1_14_contract.json").read_text(encoding="utf-8"))
    assert contract["switch_accepted"] is False     # 评测器只在 false 时跑；切换的验收记在 TV 的 D-192 / D-199，不回写合同
