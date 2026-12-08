#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jev 换版本复核：D-112 冻结的那 40 条评论、同一份人工参考、同一套门槛，只把模型换成目标版本，再和 jev-1.13.0 的存档逐格比。

题库（comment_reader_v0.6 = C4 原样）一个字不改：模型版本只在内存里换，bank 的 sha256 不变，summary 里单独记 model。
评论 / 帖子原文同 D-112：按 comment_id 从生产重读，必须逐字节复现冻结样本；输出只有 id、闭集答案和概率。
调模型之前先用同一个打分函数把 1.13 的存档重算一遍，必须和 docs/comment-gate-d112/summary.json 一致，比的才是同一把尺子。
通过 = D-112 原门槛全过 + 门槛题一致格数比 1.13 净少不超过合同里的上限 + 每次返回都写明是目标版本答的。
通过也不等于切换：切换另开 PR，owner 验收（合同里 switch_accepted 永远是 false）。
合同里有 sample_amendment 时（D-192 补记：生产里已删掉的样本行），只比剩下的行：样本、人工参考、1.13 存档都收窄到同一批 id，
每行仍须对上冻结时的 md5；整批 40 行的 sha256 复现不了，summary 里记剩下这批的 sha256。

  python3 scripts/evaluate_jev_upgrade.py validate --output out   # 只重读样本、核对参考和 1.13 存档，不调模型
  python3 scripts/evaluate_jev_upgrade.py run --output out        # 唯一一次真实评测；合同没登记（决策号 / 授权）就拒绝
退出码：0 通过；3 跑完未通过；1 没跑完；2 拒绝（合同 / 样本 / 存档 / 没登记 / 单次授权已用）；4 没密钥。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import copy
import dataclasses
import hashlib
import json
import os
import re
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from judge.comments import fill_for  # noqa: E402
from judge.core import judge_state  # noqa: E402
from judge.jev_client import JevClient, JevError  # noqa: E402
from scripts import evaluate_comment_candidate as C  # noqa: E402
from scripts import evaluate_comment_gate as G  # noqa: E402
from scripts import evaluate_comment_reference as E  # noqa: E402
from scripts.backfill_comments import post_for, state_reader  # noqa: E402

CONTRACT = E.ROOT / "config/jev_upgrade_1_14_contract.json"
VERSION = "jev-upgrade-eval-v1"
PINNED = re.compile(r"^jev-\d+\.\d+\.\d+$")   # 只认钉死的版本号；jev-latest / jev-preview 这种别名会漂
# 进模型、但冻结 md5 没覆盖的字段（state_reader 用标题和角色，post_for 用品类定口径）；收窄样本时逐行钉住
PINNED_FIELDS = ("title_md5", "comment_role", "category")


def pinned_fields(row: dict) -> dict:
    return {"title_md5": hashlib.md5((row.get("title") or "").encode("utf-8")).hexdigest(),
            "comment_role": row.get("comment_role"), "category": row.get("category")}


def registration_problems(c: dict) -> list:
    """owner 登记之前空着的字段；有一个空着就不许调模型。"""
    auth = c.get("authorization") or {}
    missing = [k for k in ("decision", "registered_utc") if not str(c.get(k) or "").strip()]
    missing += [f"authorization.{k}" for k in ("owner_instruction", "given_utc") if not str(auth.get(k) or "").strip()]
    return missing


def load_contract(path: Path = None, *, for_run: bool = False) -> tuple:
    """返回 (本合同, D-112 合同)。D-112 合同必须和登记时逐字节相同，并且仍然绑定原样的 C4 和 1.13。"""
    c = json.loads((path or CONTRACT).read_text(encoding="utf-8"))
    base_path = E.ROOT / c["base_contract"]["path"]
    if E.sha(base_path) != c["base_contract"]["sha256"]:
        raise ValueError("the D-112 contract changed since this contract was written")
    base = G.load_contract(base_path)
    target = c["target_model"]
    if c["baseline"]["model"] != base["model"]:
        raise ValueError("baseline model differs from the model D-112 ran against")
    if not isinstance(target, str) or not PINNED.match(target) or target == base["model"]:
        raise ValueError("target_model must be a pinned jev-X.Y.Z different from the baseline")
    if c["authorization"].get("max_live_runs") != 1 or c.get("switch_accepted") is not False:
        raise ValueError("contract must allow exactly one live run and never accept the switch by itself")
    if int(c["non_inferiority"]["gating_agreement_net_loss_max"]) < 0:
        raise ValueError("non_inferiority margin must be >= 0")
    amendment = c.get("sample_amendment")
    if amendment is not None:
        drop = amendment.get("dropped_ids") or []
        ids = base["sample"]["ids"]
        if (not drop or len(set(drop)) != len(drop) or not set(drop) <= set(ids)
                or amendment.get("kept_count") != len(ids) - len(drop) or not str(amendment.get("reason") or "").strip()):
            raise ValueError("sample_amendment must name existing sample ids, the kept count and a reason")
        pinned = amendment.get("kept_rows") or {}
        if (list(pinned) != [i for i in ids if i not in set(drop)]
                or any(set(v) != set(PINNED_FIELDS) for v in pinned.values())):
            raise ValueError("sample_amendment.kept_rows must pin title_md5 / comment_role / category for every kept row, in sample order")
    if for_run and registration_problems(c):
        raise ValueError("not registered yet, no model call: " + ", ".join(registration_problems(c)))
    return c, base


def target_bank(c: dict):
    """C4 原样，只换 model。sha256 是题库文件的，不随这里的 model 变。"""
    return dataclasses.replace(C.candidate(), model=c["target_model"])


def load_baseline(c: dict, base: dict, doc: dict) -> dict:
    """1.13 的 40 条存档答案。重算一遍必须和存档的 summary 一致，否则拒绝（打分代码变了，比较就不公平）。"""
    b = c["baseline"]
    answers_path, summary_path = E.ROOT / b["answers_path"], E.ROOT / b["summary_path"]
    if E.sha(answers_path) != b["answers_sha256"] or E.sha(summary_path) != b["summary_sha256"]:
        raise ValueError("archived baseline files differ from the sha256 in the contract")
    answers = json.loads(answers_path.read_text(encoding="utf-8"))
    archived = json.loads(summary_path.read_text(encoding="utf-8"))
    if (answers.get("decision") != base["decision"] or archived.get("model") != b["model"]
            or archived.get("sample_sha256") != base["sample"]["sha256"]
            or archived.get("reference_sha256") != base["reference"]["sha256"] or archived.get("live") is not True):
        raise ValueError("archived baseline is not the live D-112 run on this sample and reference")
    results = answers["results"]
    if sorted(results) != sorted(base["sample"]["ids"]) or any(r.get("status") != "ok" for r in results.values()):
        raise ValueError("archived baseline does not cover the 40 sample ids with valid answers")
    again = G.score(C.candidate(), base, doc, results)
    for key in ("per_question", "gating", "unambiguous_endorsement_false_negatives", "gate"):
        if again[key] != archived[key]:
            raise ValueError(f"re-scoring the archived baseline does not reproduce its summary ({key})")
    return results


def amend(c: dict, base: dict, doc: dict, baseline: dict) -> tuple:
    """按 sample_amendment 去掉已经不在生产里的行：样本 id / md5、人工参考、1.13 存档收窄到同一批。
    sha256 置空，由 fetch_kept 对重读出来的剩余行算出来记下（每行仍逐条对 md5）。没有 amendment 原样返回。"""
    amendment = c.get("sample_amendment")
    if not amendment:
        return base, doc, baseline
    drop = set(amendment["dropped_ids"])
    keep = [i for i in base["sample"]["ids"] if i not in drop]
    base2 = copy.deepcopy(base)
    base2["sample"].update(ids=keep, count=len(keep), sha256=None, md5={i: base["sample"]["md5"][i] for i in keep})
    doc2 = {**doc, "cases": [case for case in doc["cases"] if case["id"] not in drop]}
    return base2, doc2, {i: baseline[i] for i in keep}


def fetch_kept(base: dict, *, url: str, key: str, get=None, pinned: dict = None) -> list:
    """从生产重读样本。收窄过的样本没有冻结 sha256：先按重读出来的行算一个填进去，id / 顺序 / 行形状 / 每行 md5 照常逐条核；
    pinned（sample_amendment.kept_rows）给了的话，标题 md5、评论角色、品类也逐行核，对不上就拒。"""
    def verify(rows, contract):
        if pinned is not None:
            for r in rows:
                if pinned_fields(r) != pinned.get(r["comment_id"]):
                    raise ValueError(f"prompt fields drifted since they were pinned for {r['comment_id']}")
        if contract["sample"]["sha256"] is None:
            contract["sample"]["sha256"] = hashlib.sha256(G.canonical_sample_bytes(rows)).hexdigest()
        return G.verify_sample(rows, contract)
    return G.fetch_sample(base, url=url, key=key, get=get, verify=verify)


def compare(bank, base: dict, doc: dict, old: dict, new: dict, margin: int) -> dict:
    """逐格比：只数人工参考有答案的格（同 G.score 的分母）。gained = 1.13 错、新版对；lost 反过来。"""
    gating = set(base["gating_questions"])
    per_q, gained_cells, lost_cells = {}, [], []
    for q in bank.questions:
        m = dict(role="gating" if q.id in gating else "advisory", resolved=0, baseline_agreement=0, target_agreement=0,
                 gained=0, lost=0, baseline_ambiguous=0, target_ambiguous=0, answer_changed=0)
        for case in doc["cases"]:
            expected = case["expect"][q.id]
            if expected is None:
                continue
            want = E.normalize_answer(expected, q)
            o = E.safe_item((old.get(case["id"]) or {}).get("items", {}).get(q.id), q)
            n = E.safe_item((new.get(case["id"]) or {}).get("items", {}).get(q.id), q)
            o_hit = (not o["invalid"]) and o["answer"] == want
            n_hit = (not n["invalid"]) and n["answer"] == want
            m["resolved"] += 1
            m["baseline_agreement"] += o_hit
            m["target_agreement"] += n_hit
            m["baseline_ambiguous"] += o["ambiguous"]
            m["target_ambiguous"] += n["ambiguous"]
            m["answer_changed"] += (not o["invalid"]) and (not n["invalid"]) and o["answer"] != n["answer"]
            if n_hit and not o_hit:
                m["gained"] += 1
                if q.id in gating:
                    gained_cells.append({"id": case["id"], "question": q.id})
            if o_hit and not n_hit:
                m["lost"] += 1
                if q.id in gating:
                    lost_cells.append({"id": case["id"], "question": q.id})
        per_q[q.id] = m
    g = [per_q[q] for q in base["gating_questions"]]
    total = {k: sum(x[k] for x in g) for k in ("resolved", "baseline_agreement", "target_agreement", "gained", "lost",
                                                 "baseline_ambiguous", "target_ambiguous", "answer_changed")}
    net = total["target_agreement"] - total["baseline_agreement"]
    return {"per_question": per_q, "gating": {**total, "net": net},
            "gating_gained_cells": gained_cells, "gating_lost_cells": lost_cells,
            "non_inferiority": {"gating_agreement_net_loss_max": margin, "net": net, "passed": net >= -margin}}


class ModelRecordingClient:
    """记下每次返回里写的「是哪个版本答的」（Jev 每个响应都带 model）。不拦单次调用，跑完再看：
    只要有一次不是目标版本（或没写），升级判定就不过——数据照样留着，不会因为字段格式把唯一一次授权白白耗掉。"""

    def __init__(self, client, model: str):
        self.client, self.model = client, model
        self.mock = bool(getattr(client, "mock", False))
        self._seen, self._lock = [], threading.Lock()

    def call(self, body):
        if body.get("model") != self.model:
            raise ValueError("request is not pinned to the target model")
        response = self.client.call(body)
        with self._lock:
            self._seen.append(response.get("model") if isinstance(response, dict) else None)
        return response

    def answered_models(self) -> list:
        return sorted({m if isinstance(m, str) and m else "<missing>" for m in self._seen})


def run(c: dict, base: dict, rows: list, doc: dict, baseline: dict, output: Path, *,
        client=None, workers: int = 4, claim=None) -> int:
    bank = target_bank(c)
    if bank.model != c["target_model"] or bank.sha256 != base["bank_sha256"]:
        raise ValueError("bank is not C4 unchanged with the target model")
    output.mkdir(parents=True, exist_ok=True)
    if client is None:
        try:
            client = E.ProbabilityCheckedClient(JevClient(), require_all_choice_labels=True)
        except JevError:
            E.save_json(output / "status.json", {"status": "blocked_missing_credentials", "model_calls": 0})
            return 4
    client = ModelRecordingClient(client, c["target_model"])
    # 发第一个请求之前把这唯一一次授权用掉（打 git tag，已存在就拒）；缺密钥的情况上面已经返回，不占用这一次
    try:
        (claim or (lambda: G.github_claim(tag=c["claim_tag"])))()
    except G.RunAlreadyClaimed as exc:
        E.save_json(output / "status.json", {"status": "refused_single_run_used", "detail": str(exc), "model_calls": 0})
        print(f"Jev upgrade evaluation refused: {exc}", file=sys.stderr)
        return 2
    E.save_json(output / G.STARTED_MARKER, {"decision": c["decision"], "status": "model_calls_started",
                                            "target_model": c["target_model"], "sample_sha256": base["sample"]["sha256"],
                                            "reference_sha256": base["reference"]["sha256"]})
    source = {r["comment_id"]: r for r in rows}

    def one(cid):
        row = source[cid]
        try:
            judged = judge_state(client, bank, cid, state_reader(row), fill=fill_for(post_for(row)))
            items = {q.id: E.safe_item(judged.items.get(q.id), q) for q in bank.questions}
            return {"status": "invalid" if any(i["invalid"] for i in items.values()) else "ok", "items": items}
        except Exception as exc:  # 不回显原文或密钥
            return {"status": "error", "error_kind": "jev_call_failed" if isinstance(exc, JevError) else "invalid_response", "items": {}}

    results, calls = {}, 0
    for _ in range(2):  # 第二轮只重问失败的；有效答案不重问
        pending = [cid for cid in base["sample"]["ids"] if results.get(cid, {}).get("status") != "ok"]
        if not pending:
            break
        calls += len(pending)
        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            for cid, res in zip(pending, pool.map(one, pending)):
                results[cid] = res
    complete = all(results.get(cid, {}).get("status") == "ok" for cid in base["sample"]["ids"])
    summary = G.score(bank, base, doc, results)
    comparison = compare(bank, base, doc, baseline, results, int(c["non_inferiority"]["gating_agreement_net_loss_max"]))
    answered = client.answered_models()
    reasons = list(summary["gate"]["reasons"])
    if not comparison["non_inferiority"]["passed"]:
        reasons.append("non_inferiority")
    if not client.mock and answered != [c["target_model"]]:
        reasons.append("answered_by_other_model")
    if not complete:
        reasons.append("incomplete")
    summary.update(decision=c["decision"], evaluator_version=VERSION, contract_version=c["contract_version"],
                   baseline_model=c["baseline"]["model"], model=bank.model, answered_models=answered,
                   bank_sha256=bank.sha256, sample_sha256=base["sample"]["sha256"],
                   reference_sha256=base["reference"]["sha256"], live=not client.mock, model_calls=calls,
                   sample_count=len(base["sample"]["ids"]), sample_amendment=c.get("sample_amendment"),
                   status="evaluation_complete" if complete else "evaluation_incomplete",
                   comparison=comparison, upgrade={"passed": not reasons, "reasons": reasons}, switch_accepted=False)
    E.save_json(output / "answers.json", {"decision": c["decision"], "model": bank.model, "results": results})
    E.save_json(output / "summary.json", summary)
    return 1 if not complete else 0 if not reasons else 3


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("mode", choices=["validate", "run"])
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args(argv)
    try:
        c, base = load_contract(for_run=a.mode == "run")
        if (E.ROOT / c["result_path"]).exists():
            raise ValueError("this upgrade already has a committed result; max_live_runs=1")
        url, key = os.environ.get("SUPABASE_URL", ""), os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
        if not url or not key:
            raise ValueError("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY needed to re-read the frozen sample")
        # 参考和 1.13 存档先按完整 40 条核（与生产无关），再按 amendment 收窄，最后才从生产重读剩下的行
        full_doc = G.load_reference(E.ROOT / base["reference"]["path"], base,
                                    [{"comment_id": i} for i in base["sample"]["ids"]], C.candidate())
        baseline = load_baseline(c, base, full_doc)
        base, doc, baseline = amend(c, base, full_doc, baseline)
        rows = fetch_kept(base, url=url, key=key, pinned=(c.get("sample_amendment") or {}).get("kept_rows"))
        a.output.mkdir(parents=True, exist_ok=True)
        if a.mode == "validate":
            missing = registration_problems(c)
            old = G.score(C.candidate(), base, doc, baseline)
            E.save_json(a.output / "status.json", {"status": "sample_and_baseline_verified", "sample_sha256": base["sample"]["sha256"],
                        "sample_count": len(rows), "baseline_model": c["baseline"]["model"], "target_model": c["target_model"],
                        "baseline_gating_on_this_sample": old["gating"], "registered": not missing,
                        "missing_registration_fields": missing, "model_calls": 0})
            print(f"sample verified ({len(rows)} rows, sha256 {base['sample']['sha256'][:12]}); baseline {c['baseline']['model']} "
                  f"re-scores to its archived summary and gets {old['gating']['agreement']}/{old['gating']['resolved_cells']} "
                  f"on this sample; registered: {not missing}" + (f" (missing: {', '.join(missing)})" if missing else ""))
            return 0
        return run(c, base, rows, doc, baseline, a.output, workers=a.workers)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"Jev upgrade evaluation refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
