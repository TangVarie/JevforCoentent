# -*- coding: utf-8 -*-
"""vendor 进来的 TV 文件和 TV 对齐（G-24 / S-20 ⑥ / D-179 代价与后续；J-17 遗留的 notes_v1_18）。

三份文件逐字节取自 TV 的同一个提交 TV_COMMIT（TV 公开仓 main 上的提交）：
  · banks/vendor/feature_questions_v0_1.yaml、banks/vendor/tv_feature_bank.py：TV 的 fq 题库和切片器 / 摘要算法；
  · migrations/notes_v1_18_external_notes.sql：外部笔记表，两仓各一份，必须一字不差。
重新 vendor 只用 scripts/revendor_tv.py（拷文件、重写 SHA256SUMS、改下面 PINS 那一块），不在本仓手改这三份。
出处是真核对过的：CI 有一步按 TV_COMMIT 从 TV 公开仓取那次提交，设 TV_ROOT 跑本文件；本地设 TV_ROOT=<truth-vault 克隆> 也能跑。

Jev 只用 TV 模块的切片（build_spans / visible_len）、bank_digest、闭集 / 证据判定（closed_set / evidence_required /
llm_questions / load_bank）和几个常量。TV 的 code:v1 / code:v2 代码特征是 TV 的事，Jev 不算；Jev 的切片一直是 v1。
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from judge import banks as B  # noqa: E402
from judge import spans as S  # noqa: E402

FQ = ROOT / "banks" / "vendor" / "feature_questions_v0_1.yaml"
V1_18 = ROOT / "migrations" / "notes_v1_18_external_notes.sql"

# ── PINS 开始：scripts/revendor_tv.py 改写这一块，不要手改 ──
TV_COMMIT = "2ba9c5bd5cd20a4ef8e5979d0b74c13f94044b53"
PINS = {
    "banks/vendor/feature_questions_v0_1.yaml": ("prompts/feature_questions_v0_1.yaml", "66f777da50d58a77a4892158e6b43e50f7892481daf7e56a48c92c17f64ed4a8"),
    "banks/vendor/tv_feature_bank.py": ("scripts/feature_bank.py", "8eec8f77b90bd21c78393f08f7d52e0b4ce9fe46af36e90dc6ee15471abd1e70"),
    "migrations/notes_v1_18_external_notes.sql": ("schemas/notes_v1_18_external_notes.sql", "caed45df553a9b762bb7b04e6a67a4ece5bb4535b3cdaa32b06bc6e437ccdb6e"),
}
# ── PINS 结束 ──


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ── 出处：PINS / SHA256SUMS / TV 原文件 ──

def test_vendor_pins_match_sha256sums():
    """每份钉住的文件 = PINS 里的 sha256；SHA256SUMS（ci.yml 的 sha256sum -c 读它）正好是 PINS 里 vendor 那两份，同序。
    只更新了 .py 和 SHA256SUMS、YAML 还是旧的 → 红。"""
    assert re.fullmatch(r"[0-9a-f]{40}", TV_COMMIT), "TV_COMMIT 要写完整的 40 位提交号（CI 按它从 GitHub 取）"
    for jev, (_tv, sha) in PINS.items():
        assert _sha(ROOT / jev) == sha, f"{jev} 和 PINS 不一致：只能用 scripts/revendor_tv.py 整份重新 vendor"
    sums = (ROOT / "banks" / "vendor" / "SHA256SUMS").read_text(encoding="utf-8")
    want = "".join(f"{sha}  {jev}\n" for jev, (_tv, sha) in PINS.items() if jev.startswith("banks/vendor/"))
    assert sums == want
    assert len(want.splitlines()) == 2


def test_pins_block_round_trips_through_revendor_script():
    """scripts/revendor_tv.py 读写的就是上面这一块：读出来再写回去一字不差（脚本改写时不会动到这一块以外）。"""
    import scripts.revendor_tv as R
    commit, pins = R.read_pins(ROOT)
    assert (commit, pins) == (TV_COMMIT, PINS)
    text = Path(__file__).read_text(encoding="utf-8")
    assert R.render_block(commit, pins) in text
    assert R.render_sums(pins) == (ROOT / "banks" / "vendor" / "SHA256SUMS").read_text(encoding="utf-8")


def test_vendored_files_match_tv_at_tv_commit():
    """真出处核对：三份文件 == TV 在 TV_COMMIT 那次提交里的原文件，逐字节。
    TV_ROOT 指向一份含 TV_COMMIT 的 truth-vault 仓（CI 那一步按 sha 浅取；本地用自己的克隆，先 fetch）。没设就跳过。"""
    tv_root = os.environ.get("TV_ROOT")
    if not tv_root:
        pytest.skip("没设 TV_ROOT：本地不核对出处（CI 那一步会设）")
    for jev, (tv, _h) in PINS.items():
        r = subprocess.run(["git", "-C", tv_root, "show", f"{TV_COMMIT}:{tv}"], capture_output=True)
        assert r.returncode == 0, f"TV_ROOT 里取不到 {TV_COMMIT[:12]}:{tv}（先 git -C $TV_ROOT fetch origin）：{r.stderr[-300:]!r}"
        assert r.stdout == (ROOT / jev).read_bytes(), f"{jev} 和 TV {TV_COMMIT[:12]}:{tv} 不是同一份字节"


def test_ci_checks_tv_provenance():
    """CI 那一步还在：按 TV_COMMIT 从 TV 公开仓浅取，再设 TV_ROOT 跑本文件（不然上面那条永远跳过）。"""
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/revendor_tv.py --print-commit" in ci
    assert "fetch -q --depth=1 https://github.com/TangVarie/truth-vault.git" in ci
    assert 'TV_ROOT="$RUNNER_TEMP/tv" python -m pytest -q tests/test_tv_vendor_alignment.py' in ci


def test_revendor_script_end_to_end(tmp_path):
    """脚本在一个临时 TV 仓上跑一遍：拷字节、改 SHA256SUMS、改 TV_COMMIT 和 PINS；再改 TV 一份文件跑第二遍，只有那份变。"""
    import scripts.revendor_tv as R
    tv, jev = tmp_path / "tv", tmp_path / "jev"
    for t_path in (p[0] for p in PINS.values()):
        (tv / t_path).parent.mkdir(parents=True, exist_ok=True)
    for j_path, (t_path, _h) in PINS.items():
        (tv / t_path).write_bytes((ROOT / j_path).read_bytes())
        (jev / j_path).parent.mkdir(parents=True, exist_ok=True)
        (jev / j_path).write_bytes((ROOT / j_path).read_bytes())
    (jev / "tests").mkdir()
    (jev / "tests" / "test_tv_vendor_alignment.py").write_bytes(Path(__file__).read_bytes())
    (jev / "banks" / "vendor" / "SHA256SUMS").write_bytes((ROOT / "banks" / "vendor" / "SHA256SUMS").read_bytes())

    def git(*a):
        cfg = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", "-C", str(tv), *cfg, *a], capture_output=True, check=True, text=True).stdout.strip()
    git("init", "-q"); git("add", "-A"); git("commit", "-qm", "a")
    c1 = git("rev-parse", "HEAD")
    out = R.revendor(tv, "HEAD", jev, allow_non_main=True)
    assert out == {"commit": c1, "changed": []}
    assert R.read_pins(jev) == (c1, PINS)
    yaml_tv = next(t for j, (t, _s) in PINS.items() if j.endswith(".yaml"))
    (tv / yaml_tv).write_bytes((tv / yaml_tv).read_bytes() + b"# x\n")
    git("commit", "-qam", "b")
    c2 = git("rev-parse", "HEAD")
    out = R.revendor(tv, "HEAD", jev, allow_non_main=True)
    j_yaml = "banks/vendor/feature_questions_v0_1.yaml"
    assert out == {"commit": c2, "changed": [j_yaml]}
    commit, pins = R.read_pins(jev)
    assert commit == c2 and pins[j_yaml][1] == _sha(tv / yaml_tv) and (jev / j_yaml).read_bytes() == (tv / yaml_tv).read_bytes()
    assert {k: v for k, v in pins.items() if k != j_yaml} == {k: v for k, v in PINS.items() if k != j_yaml}
    assert (jev / "banks" / "vendor" / "SHA256SUMS").read_text(encoding="utf-8") == R.render_sums(pins)
    with pytest.raises(SystemExit):                       # 不在 origin/main 上的提交默认不收
        R.revendor(tv, "HEAD", jev)


# ── vendor 进来的模块：Jev 依赖的东西没变 ──

def test_vendored_bank_validates_under_vendored_module():
    """题库和模块是同一次 vendor：TV 自己的结构校验在本仓也过（新 YAML 配旧 .py → 「frozen_sha256 不符」→ 红）。"""
    tv = S._tv
    assert tv.validate_bank(tv.load_bank(FQ)) == []


def test_code_v2_present_but_jev_spans_stay_v1():
    """TV 的模块带 code:v2（G-24），但 Jev 的切片还是 v1：连写标签「#A#B#C」在 v1 里留下中间那个词，
    last_para 照 v1 的样子。v2 只给 TV 的代码特征用；Jev 的 build_spans 换成 v2 剥标签，或 TV 改了 build_spans → 红。"""
    tv = S._tv
    assert "code:v2" in tv.CODE_EXTRACTORS and tv.CODE_EXTRACTOR == "code:v1"
    assert tv.extract_hashtags_v2("#爬山#周末#徒步") == (["爬山", "周末", "徒步"], " ")
    assert tv.extract_hashtags("#爬山#周末#徒步") == (["爬山", "徒步"], " 周末 ")
    raw = "标题：周末去爬山\n正文：早上六点出发，走了四个小时才到山顶。\n下山的时候腿一直在抖，回家睡了一整天。\n#爬山#周末#徒步"
    body = "早上六点出发，走了四个小时才到山顶。\n下山的时候腿一直在抖，回家睡了一整天。\n#爬山#周末#徒步"
    assert S.build_spans(raw, mode="markers") == {
        "title": "周末去爬山",
        "first_sentence": "早上六点出发，走了四个小时才到山顶",
        "last_para": "下山的时候腿一直在抖，回家睡了一整天。\n周末",
        "body": body,
        "full": "周末去爬山\n" + body,
        "_body_untruncated": body,
        "_truncated": False,
        "_title_how": "colon",
    }


_OLD_META = re.compile(rb"(?m)^(?:frozen_sha256|status):.*(?:\r?\n|$)")


def test_jev_bank_digests_unchanged_by_vendor():
    """本仓自己的题库：TV 新的 bank_digest（多剔缩进的 gate1_status 行）和老算法（只剔顶格 status / frozen_sha256）一样。
    不一样 = 本仓账本的 bank_sha256 会在 vendor 那天劈成两批。TV 以后多剔别的、或本仓题库里出现缩进的 gate1_status → 红。"""
    paths = sorted(p for p in (ROOT / "banks").rglob("*.yaml") if "vendor" not in p.parts)
    assert len(paths) >= 19
    for p in paths:
        raw = p.read_bytes()
        assert S._tv.bank_digest(raw) == hashlib.sha256(_OLD_META.sub(b"", raw)).hexdigest(), p.name


def test_tv_constants_jev_depends_on():
    """本仓 askable / 证据 / invalid_reason 直接用的 TV 常量。TV 改了哪个，下次 vendor 时这里先红，不让 askable() 悄悄漂。"""
    tv = S._tv
    assert (tv.MIN_BODY_CHARS, tv.EVIDENCE_MAX_CHARS) == (20, 30)
    assert (tv.INVALID_NO_TITLE, tv.INVALID_TEXT_TOO_SHORT, tv.INVALID_MISSING, tv.INVALID_OUT_OF_VOCAB,
            tv.INVALID_EVIDENCE_NOT_FOUND, tv.INVALID_SPAN_TRUNCATED) == (
        "no_title", "text_too_short", "missing", "out_of_vocab", "evidence_not_found", "span_truncated")
    assert tv.TITLE_EXTRACTION_MODES == ("column", "markers", "none")
    assert (B.INVALID_MISSING, B.INVALID_OUT_OF_VOCAB) == ("missing", "out_of_vocab")


# ── notes_v1_18：两仓一字不差 ──

def test_v1_18_matches_tv():
    """migrations/notes_v1_18 和 TV schemas/notes_v1_18 是同一份字节（PINS 里的 sha = TV 那份；CI 按 TV_COMMIT 核对）。只改一边 → 红。"""
    jev, (tv_path, sha) = next((j, v) for j, v in PINS.items() if j.startswith("migrations/"))
    assert (ROOT / jev) == V1_18 and tv_path == "schemas/notes_v1_18_external_notes.sql"
    assert _sha(V1_18) == sha
    assert sum(1 for l in V1_18.read_text(encoding="utf-8").splitlines() if l.lstrip().startswith("publish_time")) == 1


@pytest.mark.xfail(strict=True, reason="TV 那边 notes_v1_18 的 publish_time 注释（J-17 遗留）还没合进 TV main。"
                                       "合了之后用 scripts/revendor_tv.py 重新 vendor，这条会 XPASS（strict → 红）：那时删掉这个 xfail 标记")
def test_v1_18_publish_time_comment_names_note_id():
    """publish_time 那一行的注释说清从 note_id 解（J-17、D-138），不再是光秃秃的「不推算」。"""
    line = next(l for l in V1_18.read_text(encoding="utf-8").splitlines() if l.lstrip().startswith("publish_time"))
    assert "note_id" in line and "不推算" not in line
