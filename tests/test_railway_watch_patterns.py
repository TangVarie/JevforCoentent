# -*- coding: utf-8 -*-
"""judge 服务的路径过滤（build.watchPatterns）守卫。

2026-12-10 起（S-27）设置只在 Railway 服务设置里，根目录 railway.json 已删；这里读抄本 docs/railway-service-settings.json
（改设置先在 Railway 改，再改抄本，用 get-service-config 读回核对）。抄本对不上线上，这些检查就只是在查抄本——所以抄本要跟着改。

写手存稿时等判定服务最多 8 秒（docs/00 #4），白天的重启会打到写手；只动文档、测试、Actions、脚本的合并不该重启它。
写法是先全部包含（第一条 **，不带开头斜杠：不处理开头斜杠的比对方式下 /** 一个文件都匹配不上）、后面只排除：Railway 的否定模式要前面的规则先把文件包含进来才起作用；这样排除项写错或漏写，
最坏也只是和以前一样每次合并都部署，不会出现「改了服务代码却没部署」。
能排除的只有服务运行和构建都不读的路径：服务从 uvicorn judge.api:app 起，读 judge/、banks/（含 vendor 进来的切片器）、config/；
构建读 requirements.txt、Procfile。
每个目录写两条（!/目录/ 和 !/目录/**）：按 git 自己的 gitignore 规则，父目录还被 ** 命中时，里面的文件反选不回来，
只写 !/目录/** 就排除不掉（2026-12-02 用 git check-ignore 和 node 的 ignore 库离线对过）；逐文件比对的实现两种写法结果一样。"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INCLUDE_ALL = "**"
PROTECTED = ("judge", "banks", "config", "requirements", "Procfile")
RECORD = ROOT / "docs" / "railway-service-settings.json"
_DIR = re.compile(r"!/(?!\.{1,2}/)([A-Za-z0-9._-]+)/(\*\*)?")   # 根目录下的一个目录（不认 . 和 ..）：!/目录/ 是目录自己，!/目录/** 是里面的全部
_ROOT_MD = re.compile(r"!/([A-Za-z0-9._-]+\.md)")       # 根目录的一个 .md，逐个写文件名，不用通配


def _cfg() -> dict:
    return json.loads(RECORD.read_text(encoding="utf-8"))["judge"]


def _patterns() -> list:
    return _cfg()["build"]["watchPatterns"]


def _excluded_dirs() -> set:
    return {m.group(1) for m in map(_DIR.fullmatch, _patterns()) if m}


def _matched(node: str, is_dir: bool) -> bool:
    """一个路径（文件或目录）自己被不被命中：从上往下，后面对上的规则压过前面的。模式只有四种形状（下面的测试钉住）。"""
    hit = False
    for p in _patterns():
        body = p.lstrip("!")
        if body == INCLUDE_ALL:
            m = True
        elif body.endswith("/**"):
            m = node.startswith(body[1:-2])               # "/docs/**"：docs/ 里面的，不含 docs 自己
        elif body.endswith("/"):
            m = is_dir and node == body[1:-1]             # "/docs/"：docs 这个目录自己
        else:
            m = not is_dir and node == body[1:]           # "/README.md"：根目录那一个文件
        if m:
            hit = not p.startswith("!")
    return hit


def _deploys(path: str) -> bool:
    """按 git 的口径算（比逐文件比对严）：哪一级父目录还被命中，里面的文件就算命中，反选不回来。"""
    parts = path.split("/")
    return any(_matched("/".join(parts[:i]), True) for i in range(1, len(parts))) or _matched(path, False)


def test_first_pattern_includes_everything_and_the_rest_only_exclude():
    pats = _patterns()
    assert isinstance(pats, list) and all(isinstance(p, str) for p in pats)
    assert pats[0] == INCLUDE_ALL
    assert len(pats) > 1 and all(p.startswith("!") for p in pats[1:]), "第一条之后只能是排除项：再加包含规则会让前面的排除失效或漏掉文件"
    assert len(set(pats)) == len(pats)


def test_exclusions_never_touch_what_the_service_or_the_build_reads():
    whole, inside = set(), set()
    for p in _patterns()[1:]:
        for word in PROTECTED:
            assert word.lower() not in p.lower(), f"{p}：{word} 是服务运行或构建要读的，不能排除"
        d, md = _DIR.fullmatch(p), _ROOT_MD.fullmatch(p)
        assert d or md, f"{p}：排除项只能是根目录下的一个目录（!/目录/ 加 !/目录/**）或根目录的一个 .md（!/文件名.md）"
        assert (ROOT / d.group(1)).is_dir() if d else (ROOT / md.group(1)).is_file(), f"{p}：仓库里没有这个路径（写错了就等于没排除）"
        if d:
            (inside if d.group(2) else whole).add(d.group(1))
    assert whole == inside, f"目录要成对写（!/目录/ 和 !/目录/**），缺一条的：{sorted(whole ^ inside)}"


def test_which_merges_still_deploy():
    for path in ("judge/api.py", "judge/NOTES.md", "banks/comment_reader_v0.6.yaml", "banks/vendor/tv_feature_bank.py",
                 "config/data_policy.yaml", "config/hidden_rotation.yaml", "requirements.txt", "Procfile", "anything.json",
                 ".env.example", "runtime.txt", "newdir/anything.py"):
        assert _deploys(path), f"{path} 变了必须部署"
    for path in ("README.md", "HANDOFF.md", "docs/00-decisions.md", "docs/handoff/2026-10-15/README.md", "tests/test_judge.py",
                 ".github/workflows/ci.yml", "scripts/external_corpus.py", "scripts/sql/anything.sql",
                 "docs/railway-service-settings.json"):
        assert not _deploys(path), f"只动 {path} 不该重启线上服务"


def test_service_code_imports_nothing_from_an_excluded_directory():
    """排除了 scripts/ 这类目录，前提是服务不 import 它：judge/ 或 vendor 的切片器哪天 import 了，就把那两条排除项从 Railway 服务设置（和抄本）里拿掉。"""
    excluded = _excluded_dirs()
    assert {"docs", "tests", ".github"} <= excluded
    for src in sorted((ROOT / "judge").rglob("*.py")) + [ROOT / "banks" / "vendor" / "tv_feature_bank.py"]:
        for node in ast.walk(ast.parse(src.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] not in excluded, f"{src.name}:{node.lineno} import 了 {name}，路径过滤不能再排除这个目录"


def test_recorded_settings_match_what_was_read_back():
    """抄本里 judge 的设置 = 2026-12-10 从 Railway 读回的（删 railway.json 之前逐项核过）。"""
    rec = json.loads(RECORD.read_text(encoding="utf-8"))
    assert set(rec) == {"_note", "judge"}
    d = rec["judge"]
    assert d["build"]["builder"] == "NIXPACKS" and "buildCommand" not in d["build"]
    assert d["deploy"]["startCommand"] == "uvicorn judge.api:app --host 0.0.0.0 --port ${PORT:-8080}"
    assert (d["deploy"]["healthcheckPath"], d["deploy"]["restartPolicyType"]) == ("/health", "ON_FAILURE")


def test_no_config_as_code_file_comes_back():
    """Railway 2027-01-01 起不读 railway.json / railway.toml（S-27）。再放一份回来，读的人会以为改它能改线上。"""
    found = sorted(str(f.relative_to(ROOT)) for d in (ROOT, ROOT / "judge")
                   for pat in ("railway*.json", "railway*.toml") for f in d.glob(pat))
    assert found == [], f"仓里又有 Railway 配置文件：{found}；设置只在 Railway 里改，抄本是 {RECORD.relative_to(ROOT)}"
