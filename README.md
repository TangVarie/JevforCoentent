# judge —— BYWOOD 内容生产的共用判定服务（Jev）

> **评论线云端交接**：[完整中文交接和180条对照](docs/handoff/2026-10-15/README.md)，可直接在GitHub阅读；完整Excel和交接包已于2026-12-08删除，对照页里的品牌、人名等换成了项目代号和泛称，见该页说明。

> **接手当前进度（2026-10-15）先读 [HANDOFF.md](HANDOFF.md)**：本轮检查、已合并改动、生产验证、未完成事项和下一步执行顺序。

评论线本轮工程与固定验证已收尾，C4新40与AI参考225/280未达预注册标准，生产评论继续关闭；见[收尾报告与接手边界](docs/comment-line-closeout-2026-10-15.md)。（这是 10-15 的状态，已被取代：10-16 按 truth-vault D-112 的门槛轮通过并上线 `comment_reader_v0.6`，11-03 D-145 调整了通过口径；收尾报告开头有同一条说明。）人员返回及C3历史结果见[原返回说明](docs/comment-holdout-return-2026-10-15.md)。

一句话：同一个模型（Jev）、同一套题库纪律、同一张账本（`truth_vault.note_feature_answers`），在内容生产的写前、写中、写后
和数据飞轮的特征层、评论层、外部语料上做同一件事——把文字变成带概率、带证据句的闭集事实。它不写字，不解释理由，不判「会不会爆」。
逻辑与拍板见 docs/00-decisions.md 和本仓的 docs/31（它不在 truth-vault 里；它引用的 docs/30 是一份没有入库的草稿）；**Jev 具体怎么介入、评论怎么写，看 docs/01-how-jev-is-used.md（一页）**。

## 仓库里有什么

| 目录 | 内容 |
|---|---|
| `judge/` | `jev_client`（调用、重试、mock）· `banks`（两种题库格式 → 一种内部表示；歧义判定）· `spans`（TV 同款切片、切句）· `core`（判一篇 / 判一个 state、证据选句、账本行、SQL / PostgREST 写入）· `loop`（稿子的生产回路：brief 编译成项目题库、best-of-k、判 → 修改单 → 修补）· `comments`（评论的生产回路：评论位、best-of-k、修改单、评论区成组判、换位）· `external`（外部语料：TikHub 抓取、预算、去重、分诊、打标）· `draft`（一篇稿子判哪几层、哪些硬约束：`/judge_draft` 用，MCP 经 HTTP 间接用）· `policy`（数据出境：处方药未发布稿不出境；项目层看 `project_layer_cleared`，10-20 起 `"*"` 全部放行）· `rules`（`/compile_rules`：写作台的自由文本规则编成写后检查）· `hidden`（暗题：人感题库每季度 1/3 不进任何给写手看的输出）· `api`（HTTP `/judge` · `/judge_draft` · `/compile_rules`）· `mcp_server`（内部 / 运维机器用的 stdio MCP：HTTP 服务的薄客户端，不持 Jev 密钥、不读题库；写手的判稿入口在写作台 deskcore，见 docs/31 §5.4） |
| `banks/` | `vendor/feature_questions_v0_1.yaml` TV 的 fq 题库原样 vendor（TV 冻结后的那份，带每题的闸一裁决 `gate1_status`；SHA256SUMS 记校验和，测试钉住）· `vendor/tv_feature_bank.py` TV 的 `scripts/feature_bank.py` 原样 vendor（里面也有 TV 的 code:v2 代码特征，本仓只用切片和摘要，切片还是 v1）。两份都取自 TV 的同一个提交，提交号和 PINS 在 `tests/test_tv_vendor_alignment.py`（CI 按它从 TV 公开仓取原文件逐字节比，并核这个提交在 TV main 上）；重新 vendor 只用 `scripts/revendor_tv.py`· `comment_reader_v0.7` 读者侧评论 7 题（v0.6 原题、同一个 `bank_version`，只把模型换成 `jev-1.14.0`；D-192 切换，owner 12-07 同意；写手评论工具和评论回填默认用它）· `comment_reader_v0.6` C4 原样（D-112 owner 10-16 验收：四道门槛题 + 三道参考题；模型 `jev-1.13.0`，D-112 / D-192 的合同和评测仍绑它）· `comment_reader_v0.4` 上一版读者侧 7 题（v0.3 + 按篇 / 按项目的占位符，用例文件的 fill 填回去逐字等同 v0.3）· `comment_thread_v0.4` 评论区 4 题（v0.3 + praise_share 的出口「评论太少」；v0.3 留给金标准）· `comment_ops_v0.2` 运营侧 comment_intent（草案；蓝词植入改成只看文字能判的定义，state 不带蓝词清单）· `platform_health_v0.1` 大健康平台层（草案）· `human_feel_para_v0.2` 人感段级（草案；para_function 加出口「说不清」）· `external_triage_v0.1` 外部语料分诊 4 题（草案）· `gold/` 金标准 |
| `scripts/` | `run_gold.py` 金标准评测 · `evaluate_jev_upgrade.py` Jev 换版本复核（D-112 的 40 条和同一份人工参考，只换模型，和 1.13 存档逐格比；见 docs/jev-upgrade-1.14.md）· `fq_shadow.py` 特征层影子跑（与现行抽取器 / D-081 表比对，出 SQL）· `backfill_comments.py` 评论回填（运营写的评论和链接巡查抄回来的读者评论分开算：读者评论只跑读者侧题库；巡查来的行里命中预埋关键词的（TV 写 `is_scripted = true`）和贴主自己的回复（`comment_role = 贴主`）不算读者评论、不跑题、单独报数；TV `notes_v1_27` 的 `source` 列还没有时同以前）· `external_corpus.py` 外部语料定时抓取（`--dry-run` 算钱、`--probe` 钉字段、`--rows` 出两张表的行）· `apply_rows.py` 把 rows.json 经 PostgREST 写进 TV（TV 没有、也不该有执行任意 SQL 的 RPC）· `known_external_ids.py` 从 TV 拉已入库的外部笔记 id 做第二道去重 · `backfill_external_publish_time.py` 一次性回填旧外部笔记的 `publish_time`（默认只看不写） |
| `config/` | `external_corpus.yaml`：品类、关键词、排序、页数、每次 / 每月上限、预算——量级和频率都在这里改 · `data_policy.yaml`：处方药项目、合同已清出境的项目、放行项目层的项目 · `hidden_rotation.yaml`：暗题的比例与手工指定 |
| `migrations/` | `notes_v1_17_judge_subjects.sql`（账本加 comment / ssll_sample / external_note，prob 口径统一）· `notes_v1_18_external_notes.sql`（外部笔记表 + 参考分布视图 `v_external_reference`） |
| `fixtures/` | 50 篇合成笔记、6 篇合成评论关联帖和 33 条合成评论，保留输入结构供离线演示；不是人工金标准。真实样本及关联答案 TSV 已从当前树移除，见 `fixtures/README.md`；`comment_cases.json`、`thread_cases.json` 两个评论用例 2026-11-15 起也是合成的 |
| `docs/` | 历史实跑报告与拍板记录；2026-10-15 的真实交接 case 阅读页和完整 Excel/ZIP 已于 2026-12-08 删除（owner 同意清理旧内容），只留统计；历史提交里还有，不能宣称全仓历史已无真实素材 |
| `tests/` | 合成工程测试（本轮功能基线200项），全 mock（评论回路用按关键词给答案的假 Jev；MCP 薄客户端的 urllib 打到进程内 TestClient），不联网 |

## 跑起来

```bash
pip install -r requirements.txt
export TYPESAFE_API_KEY=...                     # Jev 密钥，只在服务端
python3 -m pytest -q                            # 全 mock
python3 scripts/run_gold.py banks/comment_reader_v0.4.yaml fixtures/comment_cases.json --gold banks/gold/comment_reader_gold_v0.2_proposed.yaml   # 占位符从用例文件的 fill 填
python3 scripts/fq_shadow.py --notes fixtures/fq_notes_gate1_50.json --mock --out /tmp/fq-synthetic.md   # 仅验证程序路径，无准确率结论
uvicorn judge.api:app --port 8080              # HTTP：POST /judge（一个题库、一批 subject，并行）· POST /judge_draft（一篇稿、多层题库、带修改单）· POST /compile_rules（规则编成写后检查）· GET /banks · GET /health（不鉴权；回显 `policy_sha256`，两份配置坏了回 503；`auth_requests` = 本进程按 key 角色数的请求数，重新部署清零，S-21 ②）
JUDGE_URL=https://… JUDGE_API_KEY=… python3 -m judge.mcp_server   # 内部 / 运维机器的 MCP 工具（上面那个 HTTP 服务的薄客户端）：judge_draft · repair_plan_for · list_banks。写手不用它：这三个工具 2026-10-09 起由写作台 deskcore 转发（写手只配 deskcore 那一个 MCP）；
                                                #   旧 stdio MCP 的 judge_comments · comment_repair_plan_for · judge_thread 仍为显式本机路径；写手通过 deskcore 转发已实现的评论HTTP（默认关闭），见 HANDOFF
python3 scripts/external_corpus.py --dry-run   # 外部语料：先看这次要花多少钱；--probe 花一次请求钉字段；正式跑由 .github/workflows/external-corpus.yml 每周一、周四触发
```

金标准报告头会写明对的是哪一版金标准；`cg-v0.2-proposed` 是提议版、未经勘误，命中率不等于对勘误版的命中率。评论用例文件 2026-11-15 起是合成的，两份金标准的期望答案按结构沿用、没有用真实 Jev 重跑过，只用来验证脚本路径。历史 50 篇/33 评论的实跑数字属于当时的真实材料，不能用现有合成样本复现或更新。需比较真实结果时，从获授权的私有文件传入 `--notes /私有路径/notes.json --opus /私有路径/opus.tsv --gate1 /私有路径/jev.tsv`；不要提交或上传原文及证据。影子跑从库里取用 `--from-db --mappings ../truth-vault/mappings`，切标题按每个项目的 mapping 走。

环境变量（服务端）：`TYPESAFE_API_KEY`（必需，**只放在服务端**，写手机器不配；也可用 `TYPESAFE_KEY_FILE` 指向密钥文件，`TYPESAFE_BASE_URL` 换端点）· `JUDGE_API_KEY`（管理 key，必需；不配则服务拒绝所有请求，本地开发显式设 `JUDGE_ALLOW_ANONYMOUS=1`）· `JUDGE_WRITER_API_KEYS`（发给写手机器的 key，逗号分隔可多把；只够 `GET /banks` 和 `POST /judge_draft`，后者 write 一律 403、不回账本行；`/judge` 只认管理 key。有没有人在用：看 `/health` 的 `auth_requests.writer` / `writer_denied`，读法见 HANDOFF 最上面一节）· `JUDGE_WORKERS`（一批 subject 并行几路，默认 4）·
`SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY`（与 truth-vault 同名；直接写账本，没有就只出 SQL / rows.json）· `JUDGE_MOCK=1`（不联网的假 Jev；它判的行 extractor 是 `mock:<模型>`，任何写库请求一律拒绝）· `TIKHUB_API_KEY`（外部语料，每次请求 0.01 美元；`TIKHUB_BASE_URL` 换端点）·
`JUDGE_BANKS_DIR` / `JUDGE_POLICY_CONFIG` / `JUDGE_HIDDEN_CONFIG`（换题库目录与两份配置的位置）·
`ANTHROPIC_BASE_URL` + `ANTHROPIC_API_KEY`（或 `MOONSHOT_API_KEY`）（`loop.AnthropicCompatGenerator` 的生成端；末尾带不带 `/v1` 都行；`/compile_rules` 用它，没配则 503）·
`JUDGE_COMPILE_MODEL`（`/compile_rules` 的模型，默认 `claude-sonnet-5-5`）· `JUDGE_COMPILE_EFFORT`（默认 `low`；中转站不认 `output_config` 时设空串）·
`JUDGE_COMPILE_BATCH`（每次调用编几条，默认 10）· `JUDGE_COMPILE_WORKERS`（并行几路，默认 6）· `JUDGE_COMPILE_TIMEOUT_SEC` / `JUDGE_COMPILE_RETRIES`（单次调用超时与 429/5xx 重试，默认 90 秒 / 1 次）·
`ANTHROPIC_BASE_URL_BACKUP` + `ANTHROPIC_API_KEY_BACKUP`（可选的备用中转站，两个都配才启用；`RELAY_FORCE` 手动切换；`RELAY_PRIMARY_TIMEOUT_S` / `RELAY_SLOW_S` / `RELAY_BREAKER_FAILS` / `RELAY_BREAKER_COOLDOWN_S` 一般不用动；见下面「备用中转站（D-148，可选）」）。
环境变量（`judge.mcp_server` 所在机器的 `.mcp.json` env；2026-10-09 审计 A-09。写手机器**不再**起它——写手通过 deskcore 的 `judge_draft` / `repair_plan_for` / `list_banks` 判稿，deskcore 用服务端的管理 key 转发）：`JUDGE_URL`（判定服务地址）+ `JUDGE_API_KEY`（填服务端 `JUDGE_WRITER_API_KEYS` 里的一把写手 key，**不是**服务端的管理 key；鉴权头 `X-Judge-Key`）两个必需，没配则启动记一条警告、工具返回 `{"error": …}` ·
`JUDGE_PROJECT` / `JUDGE_CATEGORY`（默认项目代号与品类；`project` 两处都没有在本地就拒绝，其余数据出境规则由服务端执行并回显在 `policy`）· `JUDGE_HTTP_TIMEOUT_SEC`（默认 180；429 / 5xx 退避重试最多 2 次）·
`JUDGE_ALLOW_LOCAL_JEV=1`（旧stdio MCP三个评论工具的本机路径默认拒绝；内部机器需合法持有vendor密钥及本地banks。写手使用deskcore转发的HTTP接口，服务开关仍关闭，见HANDOFF）。写手机器上**没有** `TYPESAFE_API_KEY`，MCP 不读 `banks/`、不 import `judge.hidden`。
账本里的 `bank_sha256` 用 TV 同款规范化摘要（剔掉顶格的 `status:` / `frozen_sha256:` 两行和缩进的 `gate1_status:` 行再算），与 TV 自己写的行同口径，冻结题库、改闸一裁决都不会把行劈成两批；`banks/vendor/SHA256SUMS` 钉的是整文件。

## 部署：哪些合并会重启线上服务（2026-12-02）

Railway 从 main 部署 `judge` 服务，每次部署都会重启它；写作台存稿时等这个服务最多 8 秒（docs/00 #4），白天重启会打到写手。
**2026-12-10 起（S-27）**：Railway 2027-01-01 起不读仓里的 `railway.json`，根目录那份已删，设置只在 Railway 的 `judge` 服务设置里；抄本是 `docs/railway-service-settings.json`（改它不部署）。改设置先在 Railway 改，再改抄本，读回核对。下面说的 `railway.json` 都按「服务设置 + 抄本」读。
服务设置里的 `build.watchPatterns` 先全部包含（第一条 `**`；不写成 `/**`，因为不处理开头斜杠的比对方式下 `/**` 一个文件都匹配不上，那就成了改了代码不部署），再排除服务运行和构建都不读的路径：`docs/`、`tests/`、`.github/`、`scripts/`、`fixtures/`、`migrations/`，以及根目录的 `README.md`、`HANDOFF.md`。
只动这些路径的合并不再部署、不再重启，所以线上那条部署对应的提交可以落后于 main 的最新提交；动到别的任何文件（`judge/`、`banks/`、`config/`、`requirements.txt`、`Procfile`，以及这里没列的新路径）照旧部署。空提交也不再触发部署，要原样再部署一次就在 Railway 控制台手动点。

- **改排除项之前**：只能排除服务不读的路径。服务从 `uvicorn judge.api:app` 起，读的是 `judge/`、`banks/`（含 `banks/vendor/tv_feature_bank.py`）和 `config/`；`judge/` 哪天 import 了 `scripts/` 下的模块，就把 `scripts/` 那两条拿掉。每个目录写两条（`!/docs/` 和 `!/docs/**`）：按 git 自己的 gitignore 规则，父目录还被 `**` 命中时里面的文件反选不回来，只写 `!/docs/**` 排除不掉；逐文件比对的实现两种写法结果一样，所以两条都写。`tests/test_railway_watch_patterns.py` 钉住：第一条是全包含、后面只有排除项、目录成对、排除项碰不到上面这几样。排除项写错或漏写，最坏是和以前一样每次合并都部署。
- **上线后怎么验证**（三步都看到才算这份配置生效；前两步也可能是 Railway 判这次合并时还在用旧设置，证明不了全包含那条真的起作用）：
  1. 加上这份配置的那次合并改了 `railway.json`，Railway 上应当有一条新部署。
  2. 之后第一次只改文档的合并，Railway 上应当没有新的构建，线上生效的还是上一条部署。
  3. 之后第一次动到 `judge/`、`banks/`、`config/` 或其他没排除的路径的合并，Railway 上必须有一条新部署。没有就是全包含那条没起作用：在控制台手动部署一次，再把 `watchPatterns` 撤掉查原因（撤掉的那次合并要是也没部署，同样手动点一次）。
- **另一条通道**：`JUDGE_BANKS_DIR`、`JUDGE_POLICY_CONFIG`、`JUDGE_HIDDEN_CONFIG` 三个环境变量能把题库和两份配置挪到别的目录。线上要是哪个指进了被排除的目录，那个目录的改动就不会部署。默认都不设（用仓库里的 `banks/`、`config/`）；改排除项或设这三个变量之前先看一眼 Railway 上 `judge` 服务的 Variables（只看有没有、指到哪）。
- **改排除项之前**另外要核：服务除了 import，有没有按路径读被排除目录里的文件（`open`、`Path(...)`、`importlib`）。测试只钉住了 `judge/` 和切片器里的 import，按路径读的要人工 grep。

## 数据出境、暗题、闸二门禁

- **数据出境**（docs/00 #7，`judge/policy.py` + `config/data_policy.yaml`）：公开内容（note / external_note / comment）直接跑；未发布稿（aw_version / ssll_sample）必须带 `project`，
  通用层（fq、人感、评论、三省六部二审、外部分诊）+ 平台层照跑；项目层（brief / 内联 `project_bank` / 项目题库 / `/compile_rules` 的规则原文）只有 `project_layer_cleared` 里的项目才跑，否则整层去掉并在响应的 `policy.dropped_banks` 回显（`/compile_rules` 直接 403）。
  **2026-10-20 起 `project_layer_cleared: ["*"]`**：owner 拍板项目层对所有项目放行（原话「全部放行，一次到位」），`*` = 所有项目，显式列项目代号照旧认；YAML 里 `*` 必须带引号。
  处方药未发布稿的数据出境闸（下文和代码注释里简称「处方药闸」）不受影响、仍先执行：处方药项目（`rx_categories` / `rx_projects`）的未发布稿在合同确认、加进 `rx_cleared` 之前一律 403，一次 Jev 都不调（`rx_cleared` 不认通配）。
  **这道闸管的是数据出境，不是发布合规**（2026-11-15 第三轮外部评审 B，owner 认可）：它只决定处方药项目的未发布稿能不能发给境外的模型，不判断这篇内容能不能发、该怎么发；发布合规由人和客户流程把关，不在系统里。处方药项目的文字往模型去有三个出口：① 本服务的判稿（`/judge_draft` 等）；② 写作台馆员挑经验卡的那次模型调用（会带上项目 brief）；③ 标题的向量调用。**只有 ① 查这份名单**，② ③ 不查；写手自己的 AI 客户端（稿子实际是在那里写出来的）在系统之外，谁也拦不到。所以规矩放在开项目那一步：**处方药项目没进 `rx_cleared` 之前，不在写作台开这个项目**（TV 的新项目接入步骤里同一条）。
  规则只在服务端执行一遍：MCP 是 `/judge_draft` 的薄客户端，只把 `project` / `category` 传过去，403 的 detail 原样带回写手。
  **配置坏了直接报错**（2026-11-04，审计 11-02 F15）：`data_policy.yaml` / `hidden_rotation.yaml` 缺文件、YAML 读不出、少键多键、名单不是字符串列表、`rx_*` 里写了 `"*"`，都不再静默回落成空配置（以前缺文件等于「没有处方药项目」「没有暗题」）。
  服务启动时两份都先校验，坏了起不来、Railway 的 `/health` 探活不过；运行中 `/health` 每次重新校验两份，哪份坏了都回 503（`ok=false`、`config_error` 说清哪里坏）。
  别的端点只在读到坏的那份时回 503（detail 以 `config:` 开头），在调 Jev 之前就返回；不读那份的端点照常（`/judge` 和两个评论端点不读 `hidden_rotation.yaml`，`/banks` 不读 `data_policy.yaml`）。
  `/health` 回显 `policy_sha256` = `data_policy.yaml` 文件字节的 sha256：和仓里 `sha256sum config/data_policy.yaml` 一致，就说明生产跑的是仓里这份出境规则（J-10，不用带鉴权的请求）。
- **Jev 格式题的 `scope`**（2026-10-20）：Jev 格式题（含内联 `project_bank`）可选写 `scope: title | body | full`。只在 `/judge_draft` 的平台层 / 项目层起作用：题干前加「只看【标题】」之类的提示；
  答「是」的证据，`title` 只在标题里找、`full` 在「标题（自成一句）+ 正文各句」里找；稿子没标题时 `title` 题不问、记 `no_title`（不算 unjudged，同 fq）。不写 `scope` 的题行为不变：证据只从正文句里选。
- **`POST /judge` 上的 Jev 格式题库不做证据调用**（S-20 ④ / AU-F03）：题目带证据要求（`evidence: on_true` / `on_choice_except:…`）的，答「是」（choice 题是豁免值以外的选项）没有依据句，
  一律记 `evidence_not_found`、账本 answer 为 NULL，不会以「是」通过，和 TV 格式题库、`/judge_draft` 一个口径；`with_evidence` 管不到这条路。这类题要拿到带依据句的有效「是」，走 `/judge_draft`（平台层 / 项目层有要证据的答案时会再发一次证据调用）。
- **是非题的期望答案先归一成「是」/「否」**（2026-11-25，TV S-18）：`/judge_draft` 的 `target`、`hard_rules` 和 brief 的 `hard_rules[].want` 写成 `true` / `false`、`"true"` / `"false"`（不分大小写）都按「是」/「否」比、取对应的定义；以前 `"true"` 会让修改单给出 `false` 那条定义（正好反了）。选择题照原样。
- **暗题**（docs/00 #4，`judge/hidden.py` + `config/hidden_rotation.yaml`）：人感题库每季度按 sha256(题号|季度) 自动换 1/3；暗题照判（段级）、照落账本，
  **不算硬伤、不影响 `passed`**：人感题库只在段级判，硬伤只看篇级的 `hard_rules`（fq / 平台 / 项目层）；暗题命中时修改单里命中的每一段各一条「第 N 段有一项不公开的检查没过：<段首 60 字>…」，不带题号和答案；修改单的段级条目只来自文案腔、总结收尾、评价词堆叠三项检查，暗题落在别的题上时不进修改单，只照判、照落账本（2026-11-04 改正：以前这里写「照算硬伤」，和代码不符，审计 11-02 F03）。
  暗题的题号、题干、答案不出现在修改单、`/judge_draft` 的 profile / detail / plan / ledger_rows、`/banks` 与 MCP `list_banks` 的题号列表里。
  `judge_paras=on_fail`（默认）时篇级没硬伤也要把暗题逐段判一遍（暗题防的就是对着公开题库写、篇级全过的稿子）；`never` 一次段级调用都不发，暗题也不判。
  段级结果（含暗题）以 `subject_id = <稿 id>:p<段号>` 写进账本；`/judge` 的 ledger_rows 照带全部题，调用方不得转给写手。
- `write=true` 时账本**可能写到一半**（PostgREST 一批一个事务，批之间没有）。2026-10-09 起 `/judge` / `/judge_draft` 不再因此 500：
  回 200，`written` 是真写进去的行数，`write_error` 说清写了多少、第几批炸的；`/judge` 写失败时无论 `return_rows` 都回 `ledger_rows`
  供补写（upsert 幂等，重跑不重复）。调用方要看 `write_error`，别只看状态码。TV 的 `verify_supabase_state.sql` #87 从账本侧反查半写。
- **闸二门禁**（docs/28 §7）：没过闸二的 fq 目标题不进修改单，只进响应的 `recorded`；fq 硬伤只给依据句，不给题干和定义。

## 规则编译：`POST /compile_rules`（2026-10-20）

写作台把存下的自由文本规则一条条编译成「稿子写完之后怎么查」，不再把每条规则塞进写手模型的简报；结果只作建议给写手看、不拦稿。逻辑在 `judge/rules.py`，端点在 `judge/rules_api.py`。

- **鉴权与出境**：只认管理 key（写手 key 403，同 `/judge`）。规则原文是项目层内容，按未发布稿过 `policy.decide`：处方药没清出境 403、项目层没放行 403，都在调生成端之前。
- **请求**：`{"project": "<必填>", "category": "<可选>", "rules": [{"id": "<规则 id>", "text": "<原文，≤4000 字>", "severity": "hard" | "soft", "applicability": "<可选，≤100 字>"}]}`，1–60 条，id 不重复，多余字段 422。
  `applicability` 是写作台 `memories.applicability` 原样：部位（「标题」「正文」）决定 `where` / `scope`；方向词（产品向 / 流量向）写作台自己按方向筛编出来的检查，编译不管。
- **响应**（合成示例）：
  ```json
  {"rules": [
     {"id": "r-001", "sha": "cfb4acd4e688", "verdict": "code",
      "code": {"kind": "forbidden_word", "words": ["最便宜", "第一名"], "where": ["title"]}, "questions": [],
      "coverage": "full", "uncovered": "", "why": "标题禁用词，代码能查"},
     {"id": "r-006", "sha": "e9c631367736", "verdict": "questions",
      "code": {"kind": "forbidden_word", "words": ["闭眼入"], "where": ["title", "body"]},
      "questions": [{"qid": "r006_e9c631_1_f292b1", "ask": "这篇稿子读起来像不像在推销？", "pass_if": "否", "scope": "full", "note": "语气部分"}],
      "coverage": "full", "uncovered": "", "why": "词表走代码，语气要读懂"},
     {"id": "r-007", "sha": "…", "verdict": "code", "code": {"kind": "max_len", "max": 20, "where": "title"}, "questions": [],
      "coverage": "partial", "uncovered": "正文要带 #品牌话题 没查（一条只能填一个 code）", "why": "…"},
     {"id": "r-003", "sha": "09426db7df02", "verdict": "not_checkable", "code": null, "questions": [], "coverage": null, "uncovered": "", "why": "交付命名，稿子里查不到"},
     {"id": "r-009", "sha": "…", "verdict": null, "code": null, "questions": [], "coverage": null, "uncovered": "", "why": "", "error": "模型输出不合格（已重试一次）：…"}],
   "project_bank": {"bank_version": "rules-51b93572efee", "ambiguity": {…}, "questions": [{"id": "r006_e9c631_1_f292b1", "type": "noul", "scope": "full", …}]},
   "errors": 1, "model": "claude-sonnet-5-5", "calls": 1, "usage": {"input_tokens": …, "output_tokens": …}, "latency_ms": …, "policy": {…}}
  ```
  - `sha` = 规则原文（UTF-8 原样）sha256 前 12 位；带 `applicability` 时是「原文 + `\x00` + applicability（去首尾空白）」的。
    写作台的缓存键是 **（规则 id, sha）**，不是 sha 一样：题号里有规则 id，两条原文相同、id 不同的规则只按 sha 复用，会把前一条的题号带进后一条，拼出的题库题号重复（`/judge_draft` 422）。原文和适用范围都没变才不用重编。
  - `verdict`：`code`（禁用词 / 词能不能出现在哪 / 必带话术 / 字数范围，形状同写作台 `deskcore/rulecheck.py`，写作台自己跑——Jev 不会数数、比大小）·
    `questions`（1–3 道只看一篇稿就能答的是非题；分得开时 `code` 也一起给）· `not_checkable`（流程、交付、写作方向菜单）。`where` ⊆ title / body / tags / comments；`max_len` 的 max、min 至少一个。
  - `code` 的执行语义按写作台 `rulecheck`：词表是不分大小写的「包含」（纯英文数字按词边界），所以 prompt 不让模型把单字、常见词放进禁用词（单个汉字直接打回）；
    `forbidden_regex` 是 Python `re.search`、不加 flag（`.` 不跨换行），量词只套单个字符或定长的组、能匹配同样字符的量词不挨着（同写作台 `rulecheck._assert_regex_shape` + `validator.assert_regex_is_safe`：嵌套量词，和 aw#115 加的 `a*a*b` / `.*.*x` 这类「挨在一起」检查，连同 codex review on aw#115 补的「组里的旗只管组里」（`(?i:a*)A*B`、`(?a)\W*é*x`）、「字集交给 re 自己判」（`(?i)[A-Z]*(?-i:a*)x`、`(?i)ß*ẞ*x`）、不收条件组 `(?(1)…|…)`，和之后那一轮的「前瞻 / 占有量词 / 原子组不是隔断」（`\d+(?=\d*元)`、`.*a*+.*x`）、「可选组里的量词和组外的照样挨着」（`\d+(?:[,，]?\d+)?元`），逻辑照搬在 `judge/rules.py`；照的是 aw#115 892769b 的 `validator.py`（函数和常数逐字一样），写作台再改闸要跟着再同步一次；查不过的打回重编，不会编出写作台存不进去的正则。两边收不收由 `tests/test_regex_parity.py` 拿写作台测试里的清单和对拍探针抓到过的不一致对着，两边均限制 pattern 最长 300 字（写作台 aw#121 已对齐））。
    数话题标签个数的正则假定 tags 串里没有重复：写作台 `rulecheck._parts` 把写手的 tags 和正文里的 #话题 直接拼在一起，两处都写了同一组话题会数成两倍，要在写作台那边先去重。
  - `coverage`（verdict 是 code / questions 时）：一条规则只能填一个 `code`、最多 3 道题；装不下的要求模型写进 `uncovered`、`coverage` 记 `partial`。
    **只有 `coverage: full` 的规则才能从写手简报里拿掉**；`partial` 的原文留在简报里（或请写手把规则拆成几条），`not_checkable` 的编译不替代它。
  - `qid` = `<规则 id 只留小写字母数字的前 8 位>_<sha 前 6 位>_<n>_<这道题本身的指纹 6 位>`：带 sha，规则一改题号就变；带题目指纹（问法 + pass_if + scope），重编出来问法变了题号也变，账本里不同问法的答案不会互相覆盖（Jev 格式题的 question_version 永远是 1）；与本服务所有题库的题号、同一请求里别的规则都不撞，撞了那条带 `error`。
  - 单条编不出（输出不是 JSON、形状不对、漏了这条）先带着「哪里不对」重试一次，仍不行只让那一条带 `error`；一条都没编出 → 502。生成端没配密钥 → 503。
    生成端回 4xx / 5xx 时 `error` 带返回体前 300 字（密钥打码，比如中转站不认 `output_config` 时设 `JUDGE_COMPILE_EFFORT=""`）；模型拒答 / 输出被截断报成「模型拒答」「输出被截断」，不重试。
    配了备用中转站时，`error` 里的 HTTP 错误在原因后面标 `[primary]` / `[backup]`（是哪个站回的，比如 `HTTP 529 Overloaded [backup]：…`；两把 key 都打码；标在后面是因为写作台按 `GeneratorHTTPError: HTTP 429/5xx` 认没计费的失败），连不上 / 超时 / 地址写错只写 `primary: …` / `backup: …` 加异常类名（比如 `backup: timed out`、`backup: invalid base URL (ValueError)`），不带地址；没配备用站时报错文字和以前一字不差。
- **送回 `/judge_draft`**：**单独发一次**，不和存档那次评分合在一起（TV docs/32 §E.3 / E.4：存档的判定预算只剩约 1.8 秒，影子题的行不能和 `primary` 混）——
  存档返回之后异步发 `{"banks": [], "project_bank": <拼好的题库>, "project_bank_name": "desk_rules", "run_tag": "shadow-rules", "judge_paras": "never", …}`：
  只判规则题、不重复花 fq / 平台 / 人感的钱，也不判段。写作台缓存的是每条规则的结果，
  可以按需拼：`judge/rules.py` 的 `to_project_bank(规则结果列表, taken=…)` 就是拼法（每题 noul、criteria 是 / 否、`scope` 原样；
  `evidence` 跟着 `pass_if`：`pass_if: 否` 的题 `on_true`，答「是」= 违反时给出依据句，就是要改的那句；`pass_if: 是` 的题 `never`，不找依据句）。
  **不要**把这些题写进 `hard_rules` 或 `brief`：那样会进 `passed`；它们只作建议，写作台对照每题的 `pass_if` 和 `/judge_draft` 返回的 `detail.desk_rules[qid]`（答案、概率、证据句、歧义）自己出提示。
  `detail.desk_rules[qid].invalid_reason` 不为空时这道题当「没判出来」，不报违反也不报守住：`evidence_not_found` = 答了「是」（违反）却找不到依据句（账本里 answer 为 NULL）；`no_title` = 标题题、稿子没标题。
- **延迟与费用**：每次调用编 `JUDGE_COMPILE_BATCH`（默认 10）条，`JUDGE_COMPILE_WORKERS`（默认 6）路并行，60 条是一轮调用的时间。
  最坏耗时 = 2 次调用（格式不合格重试一次）×（`JUDGE_COMPILE_RETRIES` + 1）× `JUDGE_COMPILE_TIMEOUT_SEC` + 退避，默认 2 × 2 × 90 秒 + 1 秒 ≈ 361 秒；
  调用方的 HTTP 超时设 ≥ 400 秒（改了这两个 env 就按公式重算），端点没有整体截止时间，调用方先断开服务端也会把这一轮跑完、照样花钱。
  配了备用中转站（D-148）时：主站挂住、备用站正常 → 头几次调用各多花一个主站超时（`RELAY_PRIMARY_TIMEOUT_S`，默认 = `JUDGE_COMPILE_TIMEOUT_SEC`）再加备用站耗时，之后熔断 20 分钟只走备用站，和没配时差不多；
  两个站都挂住 → 2 ×（`JUDGE_COMPILE_RETRIES` + 1）×（主站超时 + `JUDGE_COMPILE_TIMEOUT_SEC`）+ 退避，默认 2 × 2 ×（90 + 90）秒 + 1 秒 ≈ 721 秒，超过写作台默认 420 秒的调用方超时（只在两个站同时故障时出现，调用方会先超时）。
  **编译不能放在写手工具的调用里**（写作台 MCP 工具的预算封顶 20 秒，`JUDGE_DRAFT_TOOL_TIMEOUT_SEC`）：放在写作台后台（规则存下 / 改了之后按（规则 id, sha）补编），
  写手工具和送回 `/judge_draft` 只用已经缓存的编译结果，没编好的规则这一轮照旧留在简报里。
  按（规则 id, sha）缓存后只有新增或改过的规则才花钱。送回 `/judge_draft` 时多一次 Jev 调用（+ `pass_if: 否` 的题答「是」时一次证据调用），约 0.5–1 秒。
- `JUDGE_MOCK=1`：用 `MockRuleGenerator`（不联网、按关键词给确定的结果），只测流程，不代表编译质量。

## 备用中转站（D-148，可选）

`/compile_rules` 是本仓唯一调中转站的地方（Railway `judge` 服务，`judge/loop.AnthropicCompatGenerator`）；判稿走 TypeSafe Jev、外部语料走 TikHub，都不经过中转站，GitHub Actions 里也不调。逻辑在 `judge/relay.py`（三个仓同一份）。

- **启用**：在 Railway `judge` 服务的 Variables 里加两个变量（三个仓同名）：`ANTHROPIC_BASE_URL_BACKUP`（备用站地址，要带 `https://`，末尾带不带 `/v1` 都行）和 `ANTHROPIC_API_KEY_BACKUP`（备用站 key）。两个都填了才算启用，缺一个等于没配，行为和现在完全一样。改变量会自动重新部署。加完看 `GET /health` 的 `relay.relay_backup_configured` 是 `true`、`relay.relay_mode` 是 `auto`。想确认备用站本身能用：truth-vault 的 Actions → gateway-probe，`target` 选 `backup`（同一个备用站时），或者临时设 `RELAY_FORCE=backup`，等下一次 `/compile_rules` 之后看 `/health` 的 `relay.relay_counts.backup_ok` 涨了，再把 `RELAY_FORCE` 删掉。备用站必须认同样的模型名（`claude-sonnet-5-5` 或 `JUDGE_COMPILE_MODEL`）和 `output_config`（不认就设 `JUDGE_COMPILE_EFFORT=""`），不认会回 404 / 400。
- **自动切换**：配好后每次调用先打主站，但主站只给一次机会且限时（`RELAY_PRIMARY_TIMEOUT_S`，默认沿用 `JUDGE_COMPILE_TIMEOUT_SEC`）。主站超时、连不上、429、5xx（含 520 / 522 / 524 / 529）、401 / 402 / 403（多半是余额或 key 失效）、404（多半是不认模型名）、返回的不是 JSON → 这次立刻改打备用站。400 / 422 这类请求本身有问题的不切；中转站敏感词拦截（`sensitive_words_detected`）也不切。主站连续 2 次失败 → 熔断 20 分钟：这期间所有调用直接走备用站；到点放一个调用去试主站，好了切回，不行再熔断 20 分钟。Jev 默认不按「慢」判（`RELAY_SLOW_S` 默认 0）。同一台机器上的进程共用熔断状态（存在临时目录的一个小 JSON 文件里，文件名和内容都不含地址）。重试照旧：一共 `JUDGE_COMPILE_RETRIES` + 1 次尝试，每次都是「主站一次 → 不行备用站一次」（熔断期间只打备用站），备用站用 `JUDGE_COMPILE_TIMEOUT_SEC`。
- **手动切换**：变量 `RELAY_FORCE`：`backup` = 只走备用站；`primary` = 只走主站、不切换，和没配备用站时一模一样；留空或删掉 = 自动。在 Railway `judge` 服务的 Variables 设（会重新部署）。备用站没配时设 `backup` 不生效，日志会提示一行。
- **怎么看走的是哪条**：`GET /health`（不鉴权）有 `relay` 字段：`relay_mode`（`primary_only` / `auto` / `backup_only`）、`relay_backup_configured`、`relay_force`（`auto` / `primary` / `backup`）、`relay_breaker`（`off` 没在自动模式 / `closed` 正常 / `open` 熔断中 / `half_open` 该试主站了），以及本进程计数 `relay_counts`：`primary_ok` / `primary_slow` / `primary_fail`、`backup_ok` / `backup_fail`、`breaker_open_skips`（熔断期间直接走备用的次数）。服务日志里第一次切换打一行 `relay: primary failed (HTTP 503); failing over to backup`，熔断打 `relay: breaker open for 1200s ...`，进程结束打 `relay summary: {...}`。`/compile_rules` 里规则的 `error`：HTTP 错误在原因后面标 `[primary]` / `[backup]`（如 `HTTP 402 Payment Required [backup]：…`），连不上 / 超时 / 地址写错写成 `backup: timed out`、`backup: ConnectionRefusedError`、`backup: invalid base URL (ValueError)` 这样，说明是哪个站出的错（`invalid base URL` = 备用站地址填错了，多半漏了 `https://`）。日志和 `/health` 只出现 primary / backup、状态码、错误类型、耗时和次数，从不出现地址、key 或中转站返回的报错原文。
- **代价**：备用站另外计费；主站超时那次主站可能已经扣了钱；两个站的 prompt cache 不通用。两个站都挂住时最坏约 721 秒（见上面「延迟与费用」），超过写作台 420 秒的调用方超时。可调（一般不用动）：`RELAY_PRIMARY_TIMEOUT_S`（5–600 秒）、`RELAY_SLOW_S`（0 = 不按慢判）、`RELAY_BREAKER_FAILS`（默认 2）、`RELAY_BREAKER_COOLDOWN_S`（默认 1200 秒）。

## 评论怎么写

`judge/comments.py`：评论位（Slot）是目标画像——要做什么、能不能点名、要不要接住帖子、读者能拿到什么；默认一组 = 提问 ×2 + 补充经验 ×1 + 贴主回复答疑 ×1，brief 可换。
**2026-11-03 评论口径**：各位默认允许自然点名品牌，不要求条条点名；`max_named` 默认 `null`，没有固定点名配额，显式整数上限和 `may_name_brand=false` 仍有效。
经验和答疑位允许有真实素材依据的体验、评价和推荐。「亲历背书 / 旁观推荐」只作表达分类和标记，不因分类自动送复核，也不证明事实属实；生成端仍须核对素材，不编造使用事实。
冻结 `comment_reader_v0.6` 的题面和 digest 不变，其中旧 `feeds` 的高风险路由说明由上述现行路由覆盖；D-192 切换部署以后线上用的 `comment_reader_v0.7`（owner 12-07 同意；部署时刻见 truth-vault D-192）题面相同（只换模型），同样适用。
写手通过 HTTP 判候选时，四项门槛题和门槛漏答/歧义复核照常；语气、价值、像安排及整组四道模型题仅作提示，见 [评论接口口径](docs/comment-tools-rollout-2026-10-12.md)。
内部 `produce_comments(client, generator, post, slots, prompt_for, reader=…, thread=…, ops=…)` 仍按所传题库生成候选、给修改单并处理整组结果；它保留原来的整组模型门槛，不等同于写手 HTTP 的提示口径。
题干里按篇变的部分（帖子要点、主体是机构还是产品）由 `fill_for(post)` 填占位符；漏填会报错，不会拿别的帖子的要点去判。占位符只认英文标识符（`{post_points}`）；模板里写成 `{帖子要点}` 这种填不进去的花括号也按漏填报错（2026-11-25，TV S-18），只查模板原文、不查填进去的帖子正文。

## 外部语料怎么控量

三道闸都在 `config/external_corpus.yaml`：`budget_usd_per_run`（一次运行的硬上限，到了就停并写进报告）、`max_keep_per_category_per_run` / `_per_month`（每品类留多少篇全文）、`pages_per_sort`（每个关键词搜几页）。
钱花在两处：搜索按页（0.01 美元 / 页）、取全文按篇（0.01 美元 / 篇）。分诊（Jev 四题）只看搜索页的摘要，不花抓取费，所以「先分诊再取全文」是省钱的关键。
分诊通过的一律取全文再打 fq：TikHub 搜索页的摘要截在 60 字，拿它打标等于只看半句话。详情接口没有公开 schema，正文从整棵返回里找（id 对得上的优先）；每次运行的前 3 份原始返回进产物 `kept.json` 的 `detail_samples`，开头 5 篇都解析不出正文就整次停、job 红。
默认配置（2026-11-02 起）：8 品类（戒烟、鼻炎、运动补给、术后营养、求职留学、家居家电、个护、藻油）× 4 词 × 2 排序 × 2 页 = 128 页，每品类每次最多 40 篇全文，最坏 4.48 美元 / 次（单次硬上限 6 美元）；2026-11-03 起每周一、周四各跑一次（以前每周一一次），一个月最多 9 次，每月最坏 9 次 ≈ 40.3 美元（平均每月约 8.7 次时约 39 美元，手动触发另算）；每品类每月 360 篇（= 9 × 40，定时跑拦不住任何一次）只封顶入库篇数、不封顶花费；实际到上限的品类就停搜，按 10 月一周一次的量推一次约 3.5～3.9 美元，一周两次后每次新帖少一些、花得更少。加品类要同时在 TV 的 `prompts/external_shelf_v1.json` 补同名一行（外部参考书架按品类名对表），`budget_usd_per_run` 不能低于 `--dry-run` 算出的最坏花费（测试钉住）。
去重靠 `state/external_corpus_state.json`（GitHub Actions 用 cache 保留）和 `--known-ids`（账本里已有的 external note_id）；一条笔记只在有了结局（分诊拒绝 / 太短 / 入账本）后才记为「见过」，因上限、预算或报错没看的下次还会看。例外是取全文时返回里找不到正文（`DetailUnparseable`）的：同一趟换个关键词再碰到不再分诊、不再取；连续 3 个算数的趟次都这样（`DETAIL_GIVE_UP_RUNS`）就记为见过（`why = detail_unparseable`），以后不再取。算数的趟次 = 这一趟至少取到一篇全文、且没有因连续 5 篇取全文失败（`DETAIL_PROBE`）整次停；不算数的趟次不加一，也不会只因为这一篇这趟没取到全文就清零。清零不看这一趟算不算数：这一篇在哪一趟取到过一次全文（之后 Jev 没判成或报错、没进见过的也算；同一趟先取到过、换个关键词再碰到时返回里找不到正文的，按取到过算，不加一），或者有了结局记为见过，计数就清零。这一篇在某一趟只碰到请求层报错（超时 / 5xx）的，不加也不清。计数在同一个 state 文件的 `detail_fail` 里，不动库；这一趟记为见过的，报告出错列表里标「已记进 seen」（2026-11-25，TV S-18：同样几篇每趟都取不到、每趟白付几次详情费）。从库里删掉一批外部笔记后要重抓，手动触发时设 `fresh_state=true`（不恢复 cache 里的 state）。
Jev 回了 200 却缺答（`missing`）或答案不在选项里（`out_of_vocab`）算「没判成」，不算分诊拒绝、也不算判完：分诊的 on_topic / voice 没判成（判成的那一题已足以拒绝时照旧算分诊拒绝：on_topic 判成不是「是」，或 voice 判成不留的视角）、留下的四题没判齐（取全文之前就查）、fq 有一题没判成，这篇都按单条出错处理（不进 seen、不入账本、下次重判；fq 这一步没判成的下次会再付一次全文费），整次全部没判成照旧红。`known_external_ids.py` 只数判成了的 fq 题（`invalid_reason` 为空或是设计内的 no_title / text_too_short / evidence_not_found / span_truncated；分诊那 4 行不算），不再按原始行数（2026-11-04，外部评审 F03）。
翻页按 TikHub 的规矩带首页返回的 `search_id` / `search_session_id`；单条笔记或单页搜索出错只记进报告、不中止整次运行。TikHub 回非 2xx 时，报告的出错行带返回体里的 code / message 摘要（脱敏 API key 和邮箱、每项截到 160 字；参数回显、router、账户字段不留；不是 JSON 的只记长度），不再只有一句「HTTP Error 400: Bad Request」（2026-11-26 那一趟 64 次搜索全是 400，看不出原因）。
搜索返回 HTTP 200、一条笔记都没认出来、且业务报错（顶层 `code` 不是 200，或里层 `success=false` / `code` 不是 0、200）算这页搜索失败（认得出笔记的页不看业务码，照常处理）（`SearchUnparseable`，报错里带脱敏后的前 300 字）；一页一条笔记都没认出来就不再翻这个关键词×排序的后面几页；整次搜了若干页却 0 候选是系统性故障（job 红：多半是返回格式变了或外壳 200 包着上游失败），某品类搜了 ≥2 页 0 候选或搜索全部出错只告警（`::warning::`，报告顶上「注意」）；第一份认不出笔记的搜索原始返回脱敏后进 `kept.json` 的 `search_samples`（2026-11-04，外部评审 F09）。单个关键词真没结果照旧绿。写库走 `scripts/apply_rows.py`（PostgREST upsert，外部笔记表在前、账本行在后），产物先上传再写库。`--mock` 的 state 默认落到临时目录。
写库密钥（`SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY`）在 workflow 一开头就查（`apply_rows.py --check-env`），缺了直接红、一次付费调用都不发；`known_external_ids.py` / `apply_rows.py` 在 GitHub Actions 里缺密钥也退非零（2026-11-04，审计 11-02 F16：以前照样先花钱抓取、判定，写库那步退 0、job 绿，cache 存下 seen state，下周这批被跳过）。本机跑没有密钥时照旧：known_ids 为空、rows 留给人拿 SQL 编辑器跑。
I-35 封面试点（`scripts/cover_pilot.py`，手动 workflow `cover-pilot`，2026-11-18）和定时抓取共用同一个 TikHub 账户，但钱是另算的、写死的：最多 10 次详情调用、0.75 元（`scripts/cover_pilot_core.py` 的常量，外加一道 Jev 的 `Budget`，命令行和 workflow 都改不了），每次发之前查、先记账再发、不重试；只跑一次，第一次付费调用之前建 git tag `cover-pilot-i35-run-claimed` 认领，已有就拒；周一、周四 02:00–13:00 UTC（定时抓取的时段）拒跑。默认 `plan` 只读 TV、不花钱，`rehearse` 在假服务上空跑全流程。它不加任何环境变量或密钥，只用 Actions 里已有的三个和自带的 `github.token`，产物只有计数。说明见 [docs/cover-pilot-2026-11-18.md](docs/cover-pilot-2026-11-18.md)。
`external_notes.publish_time`：平台给了照存；没给（TikHub 搜索页一直不给）就从 note_id 解，前 8 位十六进制 = 发帖时刻的 unix 秒，写成 UTC 的 ISO 时间（和 `fetched_at` 同格式），和 TV 书架、写作台发牌各自现解同一个口径（J-17，TV D-138）；解出来早于 2013 年或晚于抓取 1 天以上的留空。迁移 v1_18 这一列的注释已经改成同一个意思（TV 12-08 改的，照 TV `7a2abb7` 重新 vendor 进来）。2026-11-04 之前入库的行用 `scripts/backfill_external_publish_time.py` 补（默认只看；`--sql` 出 UPDATE 给 SQL editor，`--apply` 才写，都只补仍为空的行）。

## 三个仓库怎么接

- **truth-vault**：两份迁移已落进 TV 的 `schemas/`（排在 notes_v1_13 之后）；特征层用 `scripts/fq_shadow.py --from-db` 影子跑，过线后 worker 的 `/annotate-features` 改调 `/judge`（extractor = `jev:<模型版本>`，写这段时是 `jev:1.13.0`、D-192 切换后是 `jev:1.14.0`；run_tag = primary），Opus 路径留作备份；`annotate_feature_pass` 的续跑判据从 `llm:%` 改成按 extractor 传入。
- **autowriter / deskcore**：`commit_drafts` 写锁释放后 HTTP 调 `/judge_draft`（带 project；层与硬约束按数据出境规则定），答案落 `note_feature_answers(aw_version)`，返回里带修改单；判失败只记状态，不影响入库。deskcore 保持零 LLM。写手的 `judge_draft` / `repair_plan_for` / `list_banks` 也由 deskcore 转发到同一个 `/judge_draft`（2026-10-09 autowriter#95：写手不装本仓、不持 judge 密钥）；`judge.mcp_server` 这个 stdio 薄客户端只给内部 / 运维机器。
- **sanshengliubu**：网感循环的二审影子跑 `/judge`（题库 `ssll_critic_v0.1`，advisory，只写进 `_jev_arbitration` 与 stage_log，不改分流）；`sample_one_cell` 保留正文后用 `feature_questions_v0_1 + human_feel_para` 判 5 篇 / cell；`comment_seeds` 走 `comments.produce_comments`（工部·构建出候选，本仓判和换位）。

## 纪律（改题前先读）

代码先切句再给 Jev；每题留出口；定义里每个词都会被执行；金标准对着定义标、两人独立、不随模型答案改；
题干或定义一改 → bank_version 升一号 → 重跑金标准；模型版本固定（换版本的流程见 docs/jev-upgrade-1.14.md）；同样输入连跑两遍看稳不稳；
概率用「所选答案的概率」，阈值从数据定；题干用中文；人只判分歧和抽检；state 里不放任何表现数据（Mode A）。
