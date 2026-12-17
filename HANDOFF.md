# JevforCoentent（Jev）交接（2026-12-09 起，12-15 收口更新）

> **先读 TV 的 [docs/roc-1.0-release.md](https://github.com/TangVarie/truth-vault/blob/main/docs/roc-1.0-release.md)（扶摇ROC 1.0 版本说明，2026-12-17）**：五个仓各管什么、1.0 审查结论与修复、已知限制、等 owner 拍板的都在那份里；12-09 那份四库交接留作历史。待办只有一份，在 TV 的 `OPEN-ITEMS.md`；决定在 TV 的 `DECISIONS.md`。这一页只写 Jev 自己的。
> 以前的交接（10 月到 12-07 换 jev-1.14.0）原样挪到了 [docs/history/HANDOFF-jev-2026-10-to-12-07.md](docs/history/HANDOFF-jev-2026-10-to-12-07.md)。

## 线上跑着什么

- **Railway 判定服务**：`/compile_rules`（把项目规则编成题和代码检查，写作台的规定页和 `check_rules` 都用它的编译结果）、`/judge_draft`、评论题（`/judge_thread`、`/comment_repair_plan_for`）。`/health` 要用带 `-601c` 的那个地址（不带的是另一个服务）；12-08 起 `/health` 按角色计请求数。
- **12-08 起跑 jev-1.14.0**（#52，D-192 §5）：`comment_reader_v0.7`、题库和代码默认值跟着换（W-62 对照期至 2027-02-08，期间不换判定版本与题库口径）。
- **GitHub Actions**：外部语料（TikHub 搜索 → 打标，`external-corpus.yml`）。TikHub 账户和 linkcheck 共用；钥匙在 Actions secret，TV 里没有。cover pilot（I-35）已按 TV D-224 冻结，代码、测试和 workflow 已删（D-234，见 git 历史；认领 tag 保留），结果记录在 `docs/cover-pilot-2026-11-18.md`。
- **Railway 设置只在服务设置里**（2026-12-10，S-27，#57）：根目录 `railway.json` 已删，Railway 2027-01-01 起也不读它。抄本 `docs/railway-service-settings.json`（改它不部署）；改设置先在 Railway 改，再改抄本，读回核对。`tests/test_railway_watch_patterns.py` 读抄本、钉住仓里不再出现 Railway 配置文件。
- 题库 `banks/vendor/` 是 TV 题库的原样副本，`SHA256SUMS` 钉住，12-08 重新 vendor 时加了来源核对（#47）；只能从 TV 整份重新 vendor。

## 12-14～12-15 收口更新（D-221 / D-223）

- **费用覆盖台账整合 + 单条评论判定同鉴权短期复用**（TangVarie/JevforCoentent#60，`99340a2`）：整合请求级费用覆盖统计（区分明确计费、明确免单与待核未确认），避免把对账结果混当单次请求证据；同鉴权身份下短时间内完全相同的单条评论成功答复直接复用，减少写手端重复点查的模型开销，跨鉴权不共享。
- **TikHub 搜索驼峰会话字段兼容与首页旧令牌清理**（main 上的 `5c98276`，对应 S-18）：兼容搜索信封里的驼峰 `searchId` / `sessionId` 会话字段；请求第 1 页时主动清掉残留的上次会话游标防止串页报错；结构骨架记录同步遮罩新增会话键名（与 `linkcheck#185` 口径对齐）。不补跑付费任务，等下一次 `external-corpus.yml` 自然调度跑过之后做 0 元只读核验（看第 2 页翻页恢复情况与各费用分桶计数）：日志和产物 `summary.md` 里看「翻页会话（S-18）」那行和出错列表；首页还有没拿到会话的，下载同一份产物里的公开诊断 `diag.json` 看 `session_probes` 键名骨架和 `session_stats`（2026-12-17 D-234 起 Actions 不再上传 `kept.json`，产物只留 3 天，跑完 3 天内下载；日志按仓库设置留得更久，但只有计数没有骨架）。

## 团队须知与维护边界

- 写手与运营不直接接触本仓或判定服务后台；写作台与评论工具遇到判定超时不会拦存稿交付，若持续报判定不可用，统一「截图发 owner」。
- 处方药项目 `LKN` / `LKN_phase1` 已于 12-08 由 owner 按 TV D-155 放行（D-202 第 3 条，#54）：两个代号都在 `config/data_policy.yaml` 的 `rx_projects` 和 `rx_cleared` 里，未发布稿和别的项目一样判定，不要从 `rx_cleared` 里拿掉。新来的处方药项目要等 owner 答复合同允许（同 D-155）才能加进 `rx_cleared`，没进的未发布稿照旧 403。不要恢复已关闭的 `#34` 分支（含已否决的 `hard_ambiguous`）。
- 任何模型切换、付费任务手动重跑或题库重同步均属花钱 / 改口径动作，动手前须 owner 点头（TV D-119）。

## 怎么测、怎么合

- `pip install -r requirements.txt pytest && sha256sum -c banks/vendor/SHA256SUMS && python -m pytest -q && python -m py_compile scripts/*.py judge/*.py`。
- 本地起服务：`JUDGE_MOCK=1 JUDGE_ALLOW_ANONYMOUS=1 uvicorn judge.api:app --port 8080`（mock 下写库请求一律拒）。
- 不花钱的演练：`python3 scripts/external_corpus.py --dry-run`。
- 合并流程见四库交接 §4。只动 `docs/`、`tests/`、`.github/`、`scripts/`、`fixtures/`、`migrations/` 和根目录 `README.md`、`HANDOFF.md` 的合并不部署、不重启服务，随时可合（Railway 服务设置的 watchPatterns，见 README「部署」）；动到 `judge/`、`banks/`、`config/`、`requirements.txt`、`Procfile`、`.env.example` 或没排除的新路径的会部署、重启判定服务，避开 00 / 08 / 16 UTC 整点前后。

## 先读什么

1. `README.md`：环境变量、数据出境和暗题、`/compile_rules` 契约、备用中转站、外部语料怎么控量。
2. `docs/00-decisions.md`；`docs/01-how-jev-is-used.md`；`fixtures/README.md`。
3. `.github/workflows/external-corpus.yml` 里的中文注释就是操作说明。
