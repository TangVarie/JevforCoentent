#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 truth-vault 的一个提交整份重新 vendor（G-24 / S-20 ⑥）。

钉住的三份文件（清单在 tests/test_tv_vendor_alignment.py 的 PINS，那一块由本脚本改写）：
  banks/vendor/feature_questions_v0_1.yaml   ← TV prompts/feature_questions_v0_1.yaml
  banks/vendor/tv_feature_bank.py            ← TV scripts/feature_bank.py
  migrations/notes_v1_18_external_notes.sql  ← TV schemas/notes_v1_18_external_notes.sql
三份都逐字节取自 TV 的同一个提交（TV_COMMIT），本仓不手改。CI 从 TV 公开仓取这个提交和 TV main 的提交历史，
先核 TV_COMMIT 在 TV main 上（GitHub 按 sha 也给没合进 main 的分支、PR 里的提交，fork 的也可能给，光取得到不算数），再逐字节比。

用法（在本仓根目录跑；<TV> 是本机一份 truth-vault 克隆，先 git -C <TV> fetch origin）：
  python scripts/revendor_tv.py --tv-root <TV>                  # 取 TV origin/main
  python scripts/revendor_tv.py --tv-root <TV> --commit <sha>   # 取指定提交（要在 TV origin/main 上，CI 也核这一点）
  python scripts/revendor_tv.py --print-commit                  # 打印当前 TV_COMMIT（CI 用）
它做四件事：三份文件照 TV 那个提交的字节写进来；重写 banks/vendor/SHA256SUMS；改写 TV_COMMIT 和 PINS；打印哪份变了。
三份先全读出来再写：有一份在那个提交里取不到，就一份都不写、什么都不改。
写完跑 python -m pytest -q，再跑 TV_ROOT=<TV> python -m pytest -q tests/test_tv_vendor_alignment.py（本地版的出处核对）。
红了按报错看是 TV 改了 Jev 依赖的东西（改 Jev 的代码或测试里钉的值），不是改 vendor 进来的文件。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALIGN_TEST = Path("tests") / "test_tv_vendor_alignment.py"
SUMS = Path("banks") / "vendor" / "SHA256SUMS"
VENDOR_DIR = "banks/vendor/"
BEGIN = "# ── PINS 开始：scripts/revendor_tv.py 改写这一块，不要手改 ──"
END = "# ── PINS 结束 ──"


def _block_bounds(text: str) -> tuple[int, int]:
    i = text.index(BEGIN)
    j = text.index(END, i) + len(END)
    return i, j


def read_pins(jev_root: Path = ROOT) -> tuple[str, dict]:
    """(TV_COMMIT, PINS)；PINS = {本仓路径: (TV 路径, sha256)}，顺序即 SHA256SUMS 的顺序。"""
    text = (jev_root / ALIGN_TEST).read_text(encoding="utf-8")
    i, j = _block_bounds(text)
    vals = {}
    for node in ast.parse(text[i:j]).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            vals[node.targets[0].id] = ast.literal_eval(node.value)
    return vals["TV_COMMIT"], vals["PINS"]


def render_block(commit: str, pins: dict) -> str:
    lines = [BEGIN, f'TV_COMMIT = "{commit}"', "PINS = {"]
    lines += [f'    "{jev}": ("{tv}", "{sha}"),' for jev, (tv, sha) in pins.items()]
    lines += ["}", END]
    return "\n".join(lines)


def render_sums(pins: dict) -> str:
    return "".join(f"{sha}  {jev}\n" for jev, (_tv, sha) in pins.items() if jev.startswith(VENDOR_DIR))


def _git(tv_root: Path, *args: str) -> bytes:
    r = subprocess.run(["git", "-C", str(tv_root), *args], capture_output=True)
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} 失败：{r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


def revendor(tv_root: Path, rev: str = "origin/main", jev_root: Path = ROOT, allow_non_main: bool = False) -> dict:
    """照 TV 的 rev 重新 vendor。回 {"commit", "changed": [本仓路径…]}。"""
    commit = _git(tv_root, "rev-parse", "--verify", f"{rev}^{{commit}}").decode().strip()
    if not allow_non_main:
        on_main = subprocess.run(["git", "-C", str(tv_root), "merge-base", "--is-ancestor", commit, "origin/main"],
                                 capture_output=True).returncode == 0
        if not on_main:
            raise SystemExit(f"{commit[:12]} 不在 TV origin/main 上：vendor 进来的要是 TV 合进 main 的那份字节"
                             "（分支上的提交合并时可能被改、被 squash 成别的提交），CI 的出处核对也会红。"
                             "先等 TV 合进 main、git -C <TV> fetch origin 再来")
    old_commit, pins = read_pins(jev_root)
    blobs = {jev: _git(tv_root, "show", f"{commit}:{tv}") for jev, (tv, _old_sha) in pins.items()}   # 先全读，取不到就退出、什么都没写
    new_pins, changed = {}, []
    for jev, (tv, _old_sha) in pins.items():
        data = blobs[jev]
        dest = jev_root / jev
        if not dest.exists() or dest.read_bytes() != data:
            dest.write_bytes(data)
            changed.append(jev)
        new_pins[jev] = (tv, hashlib.sha256(data).hexdigest())
    (jev_root / SUMS).write_text(render_sums(new_pins), encoding="utf-8")
    path = jev_root / ALIGN_TEST
    text = path.read_text(encoding="utf-8")
    i, j = _block_bounds(text)
    path.write_text(text[:i] + render_block(commit, new_pins) + text[j:], encoding="utf-8")
    print(f"TV_COMMIT {old_commit[:12]} → {commit[:12]}")
    for jev, (tv, sha) in new_pins.items():
        mark = "变了" if jev in changed else "没变"
        print(f"  {jev} ← TV {tv}  {pins[jev][1][:12]} → {sha[:12]}  {mark}")
    if "migrations/notes_v1_18_external_notes.sql" in changed:
        print("  notes_v1_18 变了：tests/test_tv_vendor_alignment.py 里等它的 xfail 会转 XPASS 变红，按那条的说明删掉 xfail 标记")
    print("下一步：python -m pytest -q；TV_ROOT=<TV> python -m pytest -q tests/test_tv_vendor_alignment.py")
    return {"commit": commit, "changed": changed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--tv-root", type=Path, help="本机 truth-vault 克隆")
    ap.add_argument("--commit", default="origin/main", help="TV 的提交（默认 origin/main）")
    ap.add_argument("--print-commit", action="store_true", help="只打印当前 TV_COMMIT")
    ap.add_argument("--jev-root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    ap.add_argument("--allow-non-main", action="store_true", help=argparse.SUPPRESS)   # 测试用的临时仓没有 origin/main
    a = ap.parse_args(argv)
    if a.print_commit:
        print(read_pins(a.jev_root)[0])
        return 0
    if not a.tv_root:
        ap.error("要给 --tv-root（或 --print-commit）")
    revendor(a.tv_root, a.commit, a.jev_root, a.allow_non_main)
    return 0


if __name__ == "__main__":
    sys.exit(main())
