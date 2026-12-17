# -*- coding: utf-8 -*-
"""所有 workflow 的令牌权限和密钥挂载位置（2026-12-17，ROC1.0 审查）。

钉的是两种被禁止的形态：
  · 顶层不写 permissions —— GITHUB_TOKEN 按仓库默认权限给，可能是可写的；
  · 密钥 / 令牌挂在 job 级 env —— pip install 那步也看得到。依赖只写了下限，被劫持的传递依赖在安装阶段就能把
    写库的 service role 和付费密钥读走。密钥只挂在真正要用的那一步。
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
SENSITIVE = ("secrets.", "github.token")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_there_are_workflows_to_check():
    assert len(WORKFLOWS) >= 5                        # cover-pilot.yml 按 D-224 冻结后已删（D-235）


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_top_level_permissions_declared(path):
    perms = _load(path).get("permissions")
    assert isinstance(perms, dict) and perms, f"{path.name}：顶层要写 permissions，只给要用的权限"
    assert perms.get("contents") in ("read", "write")


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_secrets_at_workflow_or_job_level_and_none_on_pip(path):
    doc = _load(path)
    assert not any(k in str(doc.get("env") or {}) for k in SENSITIVE), f"{path.name}：顶层 env 不能放密钥 / 令牌"
    for name, job in doc["jobs"].items():
        assert not any(k in str(job.get("env") or {}) for k in SENSITIVE), (
            f"{path.name} / {name}：job 级 env 不能放密钥 / 令牌，挂到要用的那一步")
        for step in job.get("steps", []):
            if "pip install" in str(step.get("run", "")):
                assert not any(k in str(step.get("env") or {}) for k in SENSITIVE), (
                    f"{path.name} / {name}：pip install 那步不能带密钥 / 令牌")
