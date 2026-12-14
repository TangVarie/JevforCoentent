# JevforCoentent（Jev）交接（2026-12-09 起）

> **先读 TV 的 [docs/handoff-2026-12-09-four-repos.md](https://github.com/TangVarie/truth-vault/blob/main/docs/handoff-2026-12-09-four-repos.md)**：四个库、两个会话的分工、等 owner 的、排了日子的都在那份里。待办只有一份，在 TV 的 `OPEN-ITEMS.md`；决定在 TV 的 `DECISIONS.md`。这一页只写 Jev 自己的。
> 以前的交接（10 月到 12-07 换 jev-1.14.0）原样挪到了 [docs/history/HANDOFF-jev-2026-10-to-12-07.md](docs/history/HANDOFF-jev-2026-10-to-12-07.md)。

## 线上跑着什么

- **Railway 判定服务**：`/compile_rules`（把项目规则编成题和代码检查，写作台的规定页和 `check_rules` 都用它的编译结果）、`/judge_draft`、评论题。`/health` 要用带 `-601c` 的那个地址（不带的是另一个服务）；12-08 起 `/health` 按角色计请求数。
- **12-08 起跑 jev-1.14.0**（#52，D-192 §5）：comment_reader_v0.7、题库和代码默认值跟着换。
- **GitHub Actions**：外部语料（TikHub 搜索 → 打标，`external-corpus.yml`）、cover pilot。TikHub 账户和 linkcheck 共用；钥匙在 Actions secret，TV 里没有。
- **Railway 设置只在服务设置里**（2026-12-10，S-27）：根目录 `railway.json` 已删，Railway 2027-01-01 起本来也不读它。抄本 `docs/railway-service-settings.json`（改它不部署）；改设置先在 Railway 改，再改抄本，读回核对。`tests/test_railway_watch_patterns.py` 读抄本、钉住仓里不再出现 Railway 配置文件。
- 题库 `banks/vendor/` 是 TV 题库的原样副本，`SHA256SUMS` 钉住，12-08 重新 vendor 时加了来源核对（#47）；只能从 TV 整份重新 vendor。

## 手上的事（2026-12-14）

- **S-18 搜索探针**（#53 已合）：TikHub 搜索第一页有帖子、却没有翻页用的 session 时，记一份只有键名的结构骨架。外部语料那一趟跑过之后读，看 session 到底放在回包的哪里；linkcheck 的试跑修复也会记同样的骨架，两边对得上就能让翻页回来。
- #58 仍为草稿，本地整合验证通过。12-10 定时抓取的 64 次搜索均失败。等下一次自然调度后，分别核对搜索响应、明确免单、费用未确认、有效入库和重复记录。对账结果不能替代各次请求的费用证据。未补跑付费任务。

## 怎么测、怎么合

- `pip install -r requirements.txt pytest && sha256sum -c banks/vendor/SHA256SUMS && python -m pytest -q && python -m py_compile scripts/*.py judge/*.py`。
- 本地起服务：`JUDGE_MOCK=1 JUDGE_ALLOW_ANONYMOUS=1 uvicorn judge.api:app --port 8080`（mock 下写库请求一律拒）。
- 不花钱的演练：`python3 scripts/external_corpus.py --dry-run`；cover pilot 的 `rehearse` 模式。
- 合并流程见四库交接 §4；避开 00 / 08 / 16 UTC 整点前后。合进 `main` 会重启 Railway 服务：纯文档改动攒到下一次有代码的 PR。
- 不要复活 `codex/audit-fixes-20261114`（#34，已关）：它会把 owner 否决过的 hard_ambiguous 加回来。

## 先读什么

1. `README.md`：环境变量、数据出境和暗题、`/compile_rules` 契约、备用中转站、外部语料怎么控量。
2. `docs/00-decisions.md`；`docs/01-how-jev-is-used.md`；`fixtures/README.md`。
3. `.github/workflows/external-corpus.yml`、`cover-pilot.yml` 里的中文注释就是操作说明。
