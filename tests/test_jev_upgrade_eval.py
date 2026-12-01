"""Jev 换版本复核：只用合成用例，不联网，不碰真实评论原文。"""
import json

import pytest

from scripts import evaluate_comment_gate as G
from scripts import evaluate_comment_reference as E
from scripts import evaluate_jev_upgrade as U

FIX = json.loads((E.ROOT / "fixtures/comment_candidate4_spec.json").read_text(encoding="utf-8"))
TARGET = "jev-1.14.0"


def rows():
    return [{k: n[k] for k in G.SAMPLE_KEYS} for n in FIX["notes"]]


def texts():
    return [r["comment_text"] for r in rows()]


class Client:
    """按用例的期望答案作答；override 按评论原文改某几题；model = 返回里写的「谁答的」。"""
    mock = False

    def __init__(self, override=None, model=TARGET):
        self.labels = {r["comment_text"]: FIX["expected_labels"][i] for i, r in enumerate(rows())}
        self.override, self.model = override or {}, model
        self.calls, self.requested = 0, []

    def call(self, body):
        self.calls += 1
        self.requested.append(body["model"])
        exp = dict(self.labels[body["state"]["评论原文"]])
        exp.update(self.override.get(body["state"]["评论原文"], {}))
        return {"model": self.model, "answers": {
            qid: {"noul": .99 if exp[qid] == "是" else .01} if q["type"] == "noul" else
            {"choice": exp[qid], "probabilities": {lab: .99 if lab == exp[qid] else .001 for lab in q["criteria"]}}
            for qid, q in body["questions"].items()}}


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def contract_path(tmp_path):
    """D-112 形状的合同（换成合成样本）+ 用 D-112 评测器本身跑出来的 1.13 存档 + 已登记的升级合同。"""
    import hashlib
    rs = rows()
    base = json.loads(G.CONTRACT.read_text(encoding="utf-8"))
    base["sample"].update(ids=[r["comment_id"] for r in rs], count=len(rs),
                          sha256=hashlib.sha256(G.canonical_sample_bytes(rs)).hexdigest(),
                          md5={r["comment_id"]: [hashlib.md5(r["comment_text"].encode()).hexdigest(),
                                                 hashlib.md5(r["raw_content"].encode()).hexdigest()] for r in rs})
    ref = write(tmp_path / "reference.json", {
        "decision": "D-112", "source_kind": "single_human_reviewer", "ai_suggestions_shown": False,
        "cases": [{"id": r["comment_id"], "expect": FIX["expected_labels"][i]} for i, r in enumerate(rs)]})
    base["reference"].update(path=str(ref), sha256=E.sha(ref), frozen=True)
    base_path = write(tmp_path / "base.json", base)
    doc = G.load_reference(ref, base, rs, G.C.candidate())
    assert G.run(base, rs, doc, tmp_path / "d112", client=Client(model="jev-1.13.0"), claim=lambda: None) == 0
    c = json.loads(U.CONTRACT.read_text(encoding="utf-8"))
    c["base_contract"] = {"path": str(base_path), "sha256": E.sha(base_path)}
    answers, summary = tmp_path / "d112/answers.json", tmp_path / "d112/summary.json"
    c["baseline"].update(answers_path=str(answers), answers_sha256=E.sha(answers),
                         summary_path=str(summary), summary_sha256=E.sha(summary))
    c.update(decision="TEST-1", registered_utc="2026-12-01T00:00:00Z")
    c["authorization"].update(owner_instruction="合成测试", given_utc="2026-12-01")
    return write(tmp_path / "contract.json", c)


def prepared(contract_path):
    c, base = U.load_contract(contract_path, for_run=True)
    doc = G.load_reference(G.Path(base["reference"]["path"]), base, rows(), G.C.candidate())
    return c, base, doc, U.load_baseline(c, base, doc)


def go(contract_path, out, client, claim=lambda: None):
    c, base, doc, baseline = prepared(contract_path)
    code = U.run(c, base, rows(), doc, baseline, out, client=client, claim=claim)
    summary = json.loads((out / "summary.json").read_text()) if (out / "summary.json").exists() else None
    return code, summary


def flip_names_brand(n):
    """把前 n 条的 names_brand（门槛题）翻成错的。"""
    return {t: {"names_brand": "否" if FIX["expected_labels"][i]["names_brand"] == "是" else "是"}
            for i, t in enumerate(texts()[:n])}


def test_production_contract_binds_d112_and_is_registered_as_d192():
    c, base = U.load_contract(for_run=True)
    assert base["decision"] == "D-112" and c["baseline"]["model"] == base["model"] == "jev-1.13.0"
    assert c["decision"] == "D-192" and U.registration_problems(c) == []
    assert c["target_model"] == TARGET and c["switch_accepted"] is False
    assert c["claim_tag"] != G.CLAIM_TAG and c["authorization"]["max_live_runs"] == 1
    assert c["non_inferiority"]["gating_agreement_net_loss_max"] == 3


def test_an_unregistered_contract_refuses_a_live_run(contract_path):
    c = json.loads(contract_path.read_text())
    c["decision"], c["authorization"]["given_utc"] = None, ""
    path = write(contract_path, c)
    assert set(U.registration_problems(c)) == {"decision", "authorization.given_utc"}
    U.load_contract(path)   # validate 模式照样能读
    with pytest.raises(ValueError, match="not registered"):
        U.load_contract(path, for_run=True)


def test_real_archived_baseline_rescores_to_the_d112_summary():
    c, base = U.load_contract()
    doc = G.load_reference(E.ROOT / base["reference"]["path"], base, [{"comment_id": i} for i in base["sample"]["ids"]],
                           G.C.candidate())
    old = U.load_baseline(c, base, doc)
    cmp = U.compare(U.target_bank(c), base, doc, old, old, 3)
    assert cmp["gating"]["baseline_agreement"] == 150 and cmp["gating"]["resolved"] == 160
    assert cmp["gating"]["baseline_ambiguous"] == 20


def test_target_bank_is_c4_unchanged_with_only_the_model_swapped():
    c, base = U.load_contract()
    b = U.target_bank(c)
    assert b.model == TARGET and b.sha256 == base["bank_sha256"] and b.ids() == G.C.candidate().ids()
    assert G.C.candidate().model == "jev-1.13.0"   # 换的是内存里的副本，题库文件不动


@pytest.mark.parametrize("target", ["jev-latest", "jev-preview", "jev-1.13.0", "1.14.0", None])
def test_target_must_be_a_new_pinned_version(contract_path, target):
    c = json.loads(contract_path.read_text())
    c["target_model"] = target
    with pytest.raises(ValueError):
        U.load_contract(write(contract_path, c))


def test_tampered_baseline_is_refused_before_any_call(contract_path):
    c = json.loads(contract_path.read_text())
    answers = G.Path(c["baseline"]["answers_path"])
    doc = json.loads(answers.read_text())
    first = next(iter(doc["results"]))
    it = doc["results"][first]["items"]["names_brand"]
    it["answer"] = "否" if it["answer"] == "是" else "是"
    write(answers, doc)
    c["baseline"]["answers_sha256"] = E.sha(answers)   # sha 也跟着改了，重算仍然对不上存档的 summary
    with pytest.raises(ValueError, match="re-scoring"):
        prepared(write(contract_path, c))


def test_same_answers_pass_but_never_accept_the_switch(contract_path, tmp_path):
    client = Client()
    code, s = go(contract_path, tmp_path / "out", client)
    assert code == 0 and s["upgrade"] == {"passed": True, "reasons": []} and s["switch_accepted"] is False
    assert s["model"] == TARGET and s["baseline_model"] == "jev-1.13.0" and s["answered_models"] == [TARGET]
    assert set(client.requested) == {TARGET} and s["model_calls"] == len(rows())
    assert s["comparison"]["gating"]["net"] == 0 and s["comparison"]["non_inferiority"]["passed"]
    raw = (tmp_path / "out/answers.json").read_text() + (tmp_path / "out/summary.json").read_text()
    assert all(t not in raw for t in texts())   # 输出里没有原文


def test_net_loss_within_margin_passes_and_beyond_it_fails(contract_path, tmp_path):
    code, s = go(contract_path, tmp_path / "three", Client(flip_names_brand(3)))
    assert code == 0 and s["comparison"]["gating"]["lost"] == 3 and s["gate"]["passed"]
    code, s = go(contract_path, tmp_path / "four", Client(flip_names_brand(4)))
    assert code == 3 and s["gate"]["passed"]   # D-112 原门槛还过，但比 1.13 净少 4 格
    assert s["upgrade"]["reasons"] == ["non_inferiority"]
    assert len(s["comparison"]["gating_lost_cells"]) == 4
    assert {x["question"] for x in s["comparison"]["gating_lost_cells"]} == {"names_brand"}


def test_answers_from_another_version_fail_but_keep_the_data(contract_path, tmp_path):
    code, s = go(contract_path, tmp_path / "out", Client(model="jev-1.13.0"))
    assert code == 3 and s["upgrade"]["reasons"] == ["answered_by_other_model"]
    assert s["answered_models"] == ["jev-1.13.0"] and (tmp_path / "out/answers.json").exists()


def test_the_single_run_is_claimed_before_the_first_call(contract_path, tmp_path):
    order = []

    class Watching(Client):
        def call(self, body):
            order.append("call")
            return super().call(body)
    code, _ = go(contract_path, tmp_path / "out", Watching(), claim=lambda: order.append("claim"))
    assert code == 0 and order[0] == "claim" and order.count("claim") == 1


def test_an_already_claimed_run_sends_nothing(contract_path, tmp_path):
    client = Client()

    def taken():
        raise G.RunAlreadyClaimed("tag exists")
    code, s = go(contract_path, tmp_path / "out", client, claim=taken)
    assert code == 2 and client.calls == 0 and s is None
    assert not (tmp_path / "out" / G.STARTED_MARKER).exists()


def test_missing_credentials_do_not_use_up_the_run(contract_path, tmp_path, monkeypatch):
    def refuse():
        raise U.JevError("no key")
    monkeypatch.setattr(U, "JevClient", refuse)
    claimed = []
    c, base, doc, baseline = prepared(contract_path)
    assert U.run(c, base, rows(), doc, baseline, tmp_path / "out", claim=lambda: claimed.append(1)) == 4
    assert claimed == []


def test_claim_uses_the_contracts_own_tag():
    seen = []
    G.github_claim(repo="o/r", token="t", sha="s", tag="jev-upgrade-1.14-run-claimed",
                   post=lambda url, payload: (seen.append(payload), 201)[1])
    assert seen == [{"ref": "refs/tags/jev-upgrade-1.14-run-claimed", "sha": "s"}]


def test_workflow_gives_key_and_token_to_run_mode_only_and_reads_confirm_from_env():
    wf = (E.ROOT / ".github/workflows/jev-upgrade-eval.yml").read_text(encoding="utf-8")
    assert "TYPESAFE_API_KEY: ${{ inputs.mode == 'run' && secrets.TYPESAFE_API_KEY || '' }}" in wf
    assert "GITHUB_TOKEN: ${{ inputs.mode == 'run' && github.token || '' }}" in wf
    assert "contents: write" in wf and "CONFIRM: ${{ inputs.confirm }}" in wf
    assert wf.count("${{ inputs.confirm }}") == 1   # 只经 env 进 shell，不直接拼进脚本
    assert "scripts/evaluate_jev_upgrade.py" in wf
