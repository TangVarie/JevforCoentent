# Jev · 批 4 ②：`/health` 按 key 角色数请求（S-21 ②，12-28 读）

`GET /health`（不鉴权）多了一块 `auth_requests`：`{since, admin, writer, writer_denied, anonymous, rejected, unconfigured}`。它数的是这个进程起来以后，每个要鉴权的请求用的是哪种 key：管理 key 记 `admin`，`JUDGE_WRITER_API_KEYS` 里的任何一把记 `writer`（写手 key 打 `/judge`、`/compile_rules` 被 403 的另记一次 `writer_denied`），key 不对记 `rejected`，没配 `JUDGE_API_KEY` 时记 `unconfigured`，本地匿名模式记 `anonymous`。`/health` 自己不算。只有角色名和个数，没有 key、没有 key 的 hash，也不分第几把。数在内存里，**重新部署或重启就清零**，`since` 是这个进程开始数的 UTC 时刻。日志里第一次用到写手 key 记一行 `auth: writer-role key used (first since …)`，关停时记一行 `auth summary: {…}`（Railway 似乎只留当前部署的日志，只当备份）。

12-28 怎么读：① 读 `/health` 的 `auth_requests`。② 看覆盖：`since` 要不晚于 12-14；批 4 合并以后到 12-28 之间，Jev 每次合并或重新部署之前都先读一次 `/health`，把 `since` 和各个数记进 TV 的 S-21 那一行，前后几段接起来没有空档才算覆盖。③ 先看 `admin` > 0（写作台每天用管理 key 转发 `/judge_draft`）；是 0 就说明计数或部署有问题，不下结论。④ 连续 14 天以上 `writer` + `writer_denied` 都是 0：告诉 owner，建议把 judge 服务 Railway 变量里的 `JUDGE_WRITER_API_KEYS` 删掉（owner 拍板的配置改动，删完 `/health` 的 `auth.writer_keys` 读 0）。只要有一个大于 0，就留着这些 key，把数记下来。中间有没接上的空档，就从那次部署重新数 14 天，2027-01-04 周检再读。

---

# Jev · 2026-12-08：处方药项目 LKN 放行（truth-vault D-155）

owner 12-08 答 truth-vault D-155：12-01 新来的处方药项目，合同允许把未发布稿交给模型分析。照 OKMAN 10-08 的先例，`config/data_policy.yaml` 把 `LKN`（三省六部 / MCP 用）和 `LKN_phase1`（写作台走的 TV 项目号）同时加进 `rx_projects` 和 `rx_cleared`。放行后和 OKMAN 一样：未发布稿跑通用层 + 平台层，项目层看 `project_layer_cleared`（现在是 `"*"`）。药名不进任何仓库。

合并会重新部署 judge（`config/` 在监视路径里）。合并后核：`/health` 的 `policy_sha256` 等于这份文件的 sha256。TV 那边接这张表（W-69 ② Phase C）要等这一步上线以后再做，而且不对这张表跑 onboarder。

---

# Jev · 2026-12-07：换到 jev-1.14.0（D-192 第 5 条）

owner 12-07 同意切换（truth-vault DECISIONS D-199 第 2 条，在 truth-vault#356）。这次 PR 加了 `banks/comment_reader_v0.7.yaml`：和 v0.6 同题，只把模型换成 `jev-1.14.0`，digest 是 `297646db…`。写手评论工具和评论回填改用它；在用的六份题库和代码里的默认模型都改成 `jev-1.14.0`；冻结的题库、合同和评测产物都没动。做法、不动的清单和怎么退，见 [docs/jev-upgrade-1.14.md](docs/jev-upgrade-1.14.md) 文末「切换」一节。合并会让 Railway 的 `judge` 重新部署；要在 2026-12-13 16:00 UTC 之前上线，部署时刻记进 truth-vault D-192 和 W-62。合并后核：`/health` 的题库里有 `comment_reader_v0.7`；新写进账本的行 extractor 是 `jev:1.14.0`。合并前先确认 truth-vault#356 已合（TV 的外部方向复核改成分开两个抽取器，同一节「TV 那边要先改」），否则切换后第一个周一会整题不判。

---

# Jev · 2026-11-18：I-35 封面试点（手动 workflow `cover-pilot`）

TV 里没有飞书首图的 310 篇爆帖，封面能不能从发布链接经 TikHub 详情接口拿到（TV [OPEN-ITEMS I-35](https://github.com/TangVarie/truth-vault/blob/main/OPEN-ITEMS.md)、[docs/33 第 7 节](https://github.com/TangVarie/truth-vault/blob/main/docs/33-first-image-trial.md)）。owner 11-18 同意先花约 0.7 元试 10 篇。本仓加了一条只能手动点的命令和 workflow：`plan`（默认，只读 TV、不花钱）、`rehearse`（假服务上空跑全流程、不花钱）、`run`（最多 10 次详情、0.75 元，写死在代码里；confirm=I-35、只在 main；git tag `cover-pilot-i35-run-claimed` 认领唯一一次；周一、周四 02:00–13:00 UTC 拒跑）。不加任何新密钥或环境变量，不写库，定时任务不变，产物只有计数。合并会让 Railway 重启 Jev 服务（服务代码没变），别在夜跑调 Jev 的时候合。**还没跑**：合并后先 `plan`、再 `rehearse`、再 `run`，结果填进 [docs/cover-pilot-2026-11-18.md](docs/cover-pilot-2026-11-18.md)「结果」，再开 TV 只改文档的 PR 更新 I-35。

---

# Jev 移交下一位 · 2026-10-22

先读 [Jev接手卡](docs/handoff-2026-10-22-next-owner.md) 与 [三仓执行书PR TV#215](https://github.com/TangVarie/truth-vault/pull/215)。本轮未改Jev实现；评论v0.6已上线、编译接口已在线，aw也已限制正则源长300字（148条对拍差异0）。aw#121已合并但生产部署待核，#117最终head fdeaa9f过审/CI、未合并。用户要求本轮交接给同事，已有生产授权与私有操作包见总执行书。下方10-21及更早段落是历史快照，与本节冲突时按本节。

---

# Jev 交接 · 2026-10-21（历史快照）

快照 **2026-10-21 08:25 UTC**（上一位接手的 Claude 会话到这里停手，owner 换人接手）。三库总交接看 [truth-vault HANDOFF.md 最上面一节](https://github.com/TangVarie/truth-vault/blob/main/HANDOFF.md)，未完成清单看 [OPEN-ITEMS.md](https://github.com/TangVarie/truth-vault/blob/main/OPEN-ITEMS.md)。下面 10-15 那一版里**评论线的状态已过时**：D-112 10-16 owner 验收，C4 原样发布成 `comment_reader_v0.6`，写手评论工具和评论回填默认用它（`comment_reader_v0.4` 只剩内部 stdio 工具在用）；10-16 07:15 UTC 生产开关已开（J-01 已关）。所以下面写「C4 不推广」「生产评论关闭」「`comment_reader_v0.4` 生产默认」「待 owner 验收」的几处都以这里为准，现行口径看 [docs/comment-tools-rollout-2026-10-12.md](docs/comment-tools-rollout-2026-10-12.md) 开头。其余照旧有效。

### 线上

- main `c2183fe`（Jev#25：只改这份交接和 `tests/test_regex_parity.py` 的计时前置条件，服务代码和 `a8285aa` 一样），Railway 自动部署。
- `/health`（`https://judge-production-601c.up.railway.app/health`）10-21 读到：
  - `comment_tools_enabled: true`、`write_enabled: true`；
  - `auth.writer_keys: 2`、`workers: 4`；
  - `compile.key: true`、`compile.model: claude-sonnet-5-5`。
- 最近两次合并：
  - **Jev#23**（10-20，`dde0e4f`）：`project_layer_cleared` 改 `["*"]`，Rx 闸不变（D-121）；新增 `POST /compile_rules`，把规则编成是非题、能用代码查的给出代码检查，题号带规则原文 sha 和题目指纹；Jev 格式题可带 `scope`。
  - **Jev#24**（10-20，`a8285aa`）：`judge/rules.py` 的静态正则闸（几道安全判据）照写作台 aw#115 `892769b` 同步，写作台测试里拒收 / 放行的两张清单原样抄进 `tests/test_regex_parity.py`。唯一的差别是 Jev 另限 pattern 最长 300 字（`MAX_PATTERN_CHARS`，写作台不限），所以写作台收的正则在 `/compile_rules` 编题时仍可能因为太长被拒。

### Jev 这边没有做到一半的

- 10-21 核过：aw#115 从 `892769b` 到 `c709793`（10-21 03:25 的 head），写作台静态正则闸（`validator.assert_regex_is_safe`、`deskcore/rulecheck._assert_regex_shape` 和它们调的函数）只改了说明文字，放行 / 拒绝没变（Jev 多出的 300 字上限照旧）。之后加的是执行期限时（`validator.search_user_regex`），Jev 不跑用户正则，用不着。**Jev 不用跟进。** aw#115 之后的提交要是动了这两处静态闸，合并前再核一次。
- 以后写作台再改静态闸，照 Jev#24 的做法同步，并在 `judge/rules.py` 顶部注释写明对齐到 aw 的哪个提交。
- Jev#25 顺带改了 `tests/test_regex_parity.py`：「例子本身得慢」的前置条件不再看机器快慢，不够慢就把字数翻倍再试，最多翻两次（同写作台 aw#115 `18dd530`）。CI 上 `.*a++.*x` 配 1000 字只跑了 0.049 秒，10-21 红过两次。

### 依赖 Jev 的在路上的东西

- 写作台 aw E：TangVarie/autowriter#117，08:16 UTC 改成 ready、Codex 在审，叠在 aw#115 上（base 还是 aw#115 的分支，aw#115 合并前不能合它）。
  - `check_rules` 工具和后台补编调 `/compile_rules`。
  - 编题按次计费：后台补编每批记一行 INFO，进程退出时还在路上的那一批记 WARNING。
  - 规则原文会发给 Jev 编题，owner 10-20 放行（D-121）。
- aw E 上线前要先跑 aw 的迁移 015。Jev 这边不用改。

---

# Jev交接 · 2026-10-15

> **后来变了（2026-11-15 补）**：这一节是 2026-10-15 当晚的快照，结论「C4 不推广、生产评论关闭」**已经不是现状**。10-16 按 truth-vault DECISIONS D-112 换了判法（只用判得稳的四道题做门槛，另三道降为参考），新抽的 40 条先冻结人工参考再评估，按预注册判据通过，owner 验收，读者侧题库 `comment_reader_v0.6` 上线、评论工具随后开放；11-03 的 D-145 又调整了通过口径（写法底线由代码查，背书类型本身不再送复核，整组不再默认只许点名一条）。现状以 truth-vault 的 D-112、D-145 和本仓 README 的评论一节为准，下文只作当时的记录。

> **评论线云端交接**：[完整中文交接和180条对照](docs/handoff/2026-10-15/README.md)，可直接在GitHub阅读；完整Excel和交接包已于2026-12-08删除，对照页里的品牌、人名等换成了项目代号和泛称，见该页说明。

> 评论线本轮最终核对：2026-10-15 20:28（北京时间）；C4不推广。其他生产快照仍按各段原时间，不表示一并重测。

本轮接管记录覆盖10-12～15；此前生产快照核对 **10-15 12:04，北京时间**；本次评论返回、C3真实复验及结果核对 **10-15 19:34，北京时间**。本库默认分支`main`，功能基线为已合并 [PR12](https://github.com/TangVarie/JevforCoentent/pull/12)，merge `59e4f6f7fb4fa0f0a51ee30b29b6306561f3b3a7`。

跨库总览和统一待办：[TV交接](https://github.com/TangVarie/truth-vault/blob/main/HANDOFF.md)、[OPEN-ITEMS](https://github.com/TangVarie/truth-vault/blob/main/OPEN-ITEMS.md)；写手端：[autowriter交接](https://github.com/TangVarie/autowriter/blob/claude/xhs-content-workstation-BSEuH/HANDOFF.md)。

## 当前可以直接接着做什么

**本轮收尾结论：C4不推广。** 初次工程231项通过，审阅后242项通过，合成20条131/140；用户明确许可后真实旧40开发回归187/280、新40 AI参考225/280，80/80有效、0缺答。新40总分/语气/安排/背书边界未达事先诊断标准，按停止规则不追加候选或调低标准。纯虚构本地HTTP联真实Jev通过，不冒充生产验收；无shadow/primary写库，生产评论关闭。见[完整收尾与下一轮边界](docs/comment-line-closeout-2026-10-15.md)。下面C3记录原样保留。

**40条人员复核已返回并核验，280格原判已另存为固定参考。** 与AI草稿92格不同，AI覆盖0格；来源为单人判断，保留题意边界差异，不称双人金标准。专用评估入口已完成、全量217项测试通过，真实输入离线预检0调用。已获此次明确许可并完成C3独立复验：172/280一致、137无歧义一致、69歧义、0缺答/无效；相对参考背书漏报0/28、误报4/12。不推广C3；下一步先统一分类边界，生产评论仍关闭。详见[本次返回报告](docs/comment-holdout-return-2026-10-15.md)。

## 实际改动与证据

| PR | 已完成 |
| --- | --- |
| [9](https://github.com/TangVarie/JevforCoentent/pull/9) | 单条评论修改单/整组HTTP、受限writer权限、未发布出境检查；缺答/歧义/背书/运营不明进入复核；独立shadow回填/续跑/完整快照；100条标注准备工具 |
| [10](https://github.com/TangVarie/JevforCoentent/pull/10) | 原A/B标准化、ID/上下文/题面/闭集对账、占位替换及分歧包准备；原始表不修改 |
| [11](https://github.com/TangVarie/JevforCoentent/pull/11) | 固定参考本地真实模型评估、完整概率验证、来源先验、原子checkpoint、严格resume、错误/歧义/漏报报告 |
| [12](https://github.com/TangVarie/JevforCoentent/pull/12) | 候选仅改两题文字，锁模型/标签/顺序/阈值/fill/路由/其余5题，隔离runtime discovery；历史C1/C2保留、当前C3采用owner确认的文本细节范围 |

审阅已处理：全选项概率的有限/范围检查、完整checkpoint无需密钥恢复、来源元数据调用前拒绝、候选选项顺序、缺失回复对象不作否定证据。本次新增独立40条评估后，本地全量217项测试通过；此前基线200项通过，PR/main CI通过；都是合成工程验证，不能代替模型效果。

### 生产接口核对

- 正确服务：`https://judge-production-601c.up.railway.app`，旧`judge-production.up.railway.app`是另一服务。
- 10-15 `/health`：`ok=true`、`mock=false`、`auth.required=true`、writer keys=2、`comment_tools_enabled=false`；候选目录未被发现。
- `POST /comment_repair_plan_for`、`POST /judge_thread`已经实现并部署，默认关闭返回503。管理key或受限writer key可调用只读接口；额外write/published参数拒绝。deskcore已转发，HTTP和MCP工具存在不等于可对用户宣布评论通过。
- 单条与整组沿用同一slot角色；正文与自动要点限同一600字片段。缺答、歧义、亲历背书/旁观推荐、运营“其他”等仍进复核。模型不验证亲历真假。
- **纠正旧待办**：`config/data_policy.yaml`在10-08既有 [PR5](https://github.com/TangVarie/JevforCoentent/pull/5)已将OKMAN与OKMAN_phase1加入`rx_cleared`；本轮没新增该许可。未清出的Rx项目仍403；`project_layer_cleared`为空，项目层权限另算。本次只读健康检查没有重新实测鉴权后的policy回显。
  - **勘误（2026-10-20）**：上一条「`project_layer_cleared`为空」是10-15的快照。10-20 owner拍板项目层对所有项目放行（原话「全部放行，一次到位」），`config/data_policy.yaml`现在是`project_layer_cleared: ["*"]`，见[docs/00 #7](docs/00-decisions.md)；处方药闸不变，没进`rx_cleared`的Rx项目照样403。本节其余10-15快照不动。

## 参考数据与来源：不要合并成一个“已验收”状态

1. 原100条有2条占位，已用同品类/角色实质评论替换，A/B各补14格。新版100条共700格，522格A/B一致、178格分歧（原174+新增4）。
2. 两份仲裁178格的仲裁人均填AI。此前漏查来源已向用户纠正；用户知情后指示“直接按照最终裁决来对待”。因此700格已冻结为最终参考，保留AI来源，不再追索这批真人重裁；**不称独立真人金标准**。
3. 原标签/题面/state/fill/模型摘要严格绑定。`reference_ready=true/label_decisions_final=true`只表示标签已定，不表示`release_accepted`、`gold_ready`或上线已通过。
4. 独立40条来自新帖子及同项目不同文本，OTC14/保健14/Rx12、36素人/4贴主；无新OTC贴主，配额变更已记录。样本冻结不等于参考标签冻结。
5. owner先选AI拟稿，已本地写满280格、逐格理由与边界说明。之后owner明确暂不冻结，并安排人员复核。已重做中文答题Excel/说明，不预填AI答案；10-15已收到填写表并获委托完成处理；核验40条/280格完整、上下文及隐藏映射未变。返回原判另建固定参考，92格不同于AI稿、覆盖0格；来源为一位复核人员，题意差异另记，未接受为上线金标准。

### 真实评估结果

| 题 | cb-v0.4一致/100 | C1一致/100 | C1修复/新回退 |
| --- | --- | --- | --- |
| speech_act | 73 | 75 | 9 / 7 |
| names_brand | 96 | 96 | 0 / 0 |
| echoes_post | 78 | 77 | 2 / 3 |
| detail_level | 39 | 86 | 58 / 11 |
| register | 76 | 77 | 2 / 1 |
| reader_value | 69 | 69 | 2 / 2 |
| arranged | 72 | 73 | 1 / 0 |

正式eval-v2基线：503/700=71.9%，无歧义一致414，歧义172，0缺答/无效。初次503/411/173试跑因概率校验修复重跑，保留但不混算。基线2条无歧义背书漏报均另有其他歧义题，没有证据称为实际HTTP绕过。

C1获owner“允许这一次候选试跑”后完整跑一次：553/700=79.0%，无歧义一致470，歧义142，0无效；74修复、24新回退。原背书漏报改善，但无歧义背书误报4→12，总答案误报4→14；不推广。其他5题的浮动不自动归因于改题。旧100条参与过诊断，只能作为开发回归。

### 当前题库及定义

| 文件 | 版本/状态 |
| --- | --- |
| `banks/comment_reader_v0.4.yaml` | 生产默认；未改（11-15 只改了注释里的品牌名，题目未动，校验和变了，见下表） |
| `banks/candidates/comment_reader_v0.5_candidate1.yaml` | C1历史原样保留；仅此版本试跑一次 |
| `banks/candidates/comment_reader_v0.5_candidate2.yaml` | 未试跑；修缺回复对象，仍采用个人经历细节提案 |
| `banks/candidates/comment_reader_v0.5_candidate.yaml` | 当前C3；本次一次40条独立复验172/280，不能套C1分数 |

owner确认合成A（12W/三档亮度/129元）和D（官网搜索型号→售后页→上传订单号）都算“具体”。C3因此衡量**可核对文本细节，不要求个人经历**；规格/价格/年龄/时长/数量/明确步骤可计，品牌、术语或笼统动作本身不够。C1把个人年龄/实际购买价格降档也属于过严，不能全归因于定义范围。speech_act按主要目的；看不到回复对象不等于没有问题，中性款型/渠道回复不自动等于推荐。

arranged定义及阈值未改；原A/B仅50/100一致，这题仍是普通读者文本读感，不是运营安排的事实证明。

## 新40条返回后的状态和下一步

1. **已完成**：只读解析原Excel，核对44个工作表、40条原文/角色/ID/qid、280格闭集及填写人；缺答/答案公式/映射和原文变化均0。逐格与AI草稿对账，188格相同、92格不同；只保留实际返回原判，AI覆盖0格。用户此次完整返回并委托处理后，固定为单人参考v1；原稿/旧700格未改。
2. **已完成**：`scripts/evaluate_comment_holdout.py`严格验证40条/280格、C3/模型/参考/题面/原工作簿摘要，重新生成上下文、检查开发帖及同项目同文零重叠。共用汇总按实际条数计分，旧100条loader保持100/700。完整checkpoint可无凭据生成报告；待调用部分须有绑定摘要及输出目录的该批许可。合成回归和调用前真实离线预检已过，预检0调用。
3. **已完成一次独立复验**：用户明确“允许本次40条C3独立复验”，40/40有效、172/280一致、137无歧义一致、69歧义、0缺答；相对参考背书漏报0/28、误报4/12（无歧义）。checkpoint摘要见返回报告；本次许可已用完，无追加调用。
4. **待边界复核/下一版设计**：不推广C3。优先可行动信息/判断依据互斥顺序、具体承接范围、数值细节与品牌/药名边界；7条输入含编辑标记需在下一批明确处理。只称与单人参考一致性，不能拿旧100与新40总分差证明提升；若据本40条改题，记录其参与开发，下一版另用新样本验证。
5. **待owner验收**：之后才小批开放接口、shadow/primary和W-02。primary现有CLI还要求`sample_count>=100`、两位独立标注人及绑定两个bank摘要的验收记录；独立40条不自动满足该结构。如需调整验收契约应显式设计，不能造人名/验收字段。

## 本地材料与摘要

此前评估材料仅本地保存。2026-10-15 owner在知悉三仓公开后，明确许可本批完整Excel/交接包及同批对照材料公开归档，现见[云端交接与许可范围](docs/handoff/2026-10-15/README.md)。2026-12-08 owner 同意清理旧内容，完整Excel/交接包已从当前目录删除，对照页里的品牌、人名等换成了项目代号和泛称。以下为原工作区索引，接手优先用云端材料；凭据不入库，未来数据不自动继承此次许可。

| 目录 | 内容 |
| --- | --- |
| `/workspace/annotation-packets/J03-health-20261013-final-reference/` | 冻结旧参考/manifest；`evaluation-live-4wj31n53`为正式eval-v2 |
| `/workspace/annotation-packets/J03-health-20261013-round2/` | 新版原样本、合并补标、原逐条题面 |
| `/workspace/annotation-packets/J03-health-20261013-candidate-experiment/` | C1许可、`candidate1-live-gnjpf90t`完整批次、24回退/74修复及本地报告 |
| `/workspace/annotation-packets/J03-health-20261013-independent-holdout/` | 新样本/抽样SQL、C3题面、AI稿、`40条评论_复核人员直接填写包.zip` |
| `/workspace/annotation-packets/J03-health-20261015-holdout-reference/` | 返回单人参考/manifest、92格差异、备注、核验说明、零调用预检、一次C3真实结果、中文结果Excel；原Excel另在attachments目录 |

| 绑定 | SHA-256 |
| --- | --- |
| 返回单人280格参考 | `953dc0975d58574045324d55b7f01b97a352b724c12e2c08ee8ff616045341d3` |
| 旧700格参考 | `18ac3677862d62f72a4d48287ce26e39a1cc623fdb10dfd067e47435d04cdcf6` |
| cb-v0.4 | `e7c4c14da386fc1d10f3bd5989a9a29571157039b95b0cd7816a2c1db249fbda`（11-15 之前的文件；11-15 只改注释后为 `58e28ba6505b144f5fbf036ba84049eab84a1f1e64b35ea4522cc573c0815a67`，题目未动，见 `fixtures/README.md`） |
| C1 | `82d159dc2481afecf813d0e61c280aece2623e5dcff9e8444656ffc49b488f64` |
| C2 | `c81abda5d74c2f42a13786acd395e381cf076280a75a51579fa74b9e537edc45` |
| 当前C3 | `ac8260ddbe5a5614fa9da31154f9eb2f5438e444b2141bf55ef1c74d89fea48e` |
| 独立40样本 | `acd6b5de112eb15000f2b9aa91226a8374fd363bc879af5bdd2c15a774544d38` |
| 新40逐条题面 | `c48ffab04fb79dea43f630cc361d512b88ce1528fb89aa412894d2b2a339e941` |
| AI草稿 | `42de2e005027378739d2a53977a57dea1984cffcf6a07e2beda8eca9c360ede6` |
| 正式基线checkpoint | `6682c83625be22cb4c4b107d129ac43e7b723179de73541f28aa5208be9583cc` |
| C1 checkpoint | `4f44eef7aaa969908a7072893f9d073c0f4fe54dc762caa888bcbd68c2275cf7` |

## 继续跟踪与常用检查

外部语料周跑 [38237686717](https://github.com/TangVarie/JevforCoentent/actions/runs/38237686717)在10-12 schedule成功，job日志的apply_rows报告external_notes178行、note_feature_answers4272行；“从没跑成功”已过时。后续仍核对正文、账本写入与新鲜度，不能只用抓取job的绿色替代实际入库。评论回填尚未执行真实shadow或primary，三省六部/借卡/发牌的其他接线继续按TV清单推进。

```bash
python -m pytest -q
sha256sum banks/comment_reader_v0.4.yaml banks/candidates/comment_reader_v0.5_candidate*.yaml
curl -fsS https://judge-production-601c.up.railway.app/health
gh run list --repo TangVarie/JevforCoentent --limit 10
```

`TYPESAFE_API_KEY`或既有key-file机制只在运行环境使用，不写文档/源码/产物。完整有效checkpoint可无凭据重建报告；错误/无效要重试才会新调用，先核对授权与摘要。更细资料：[原参考评估](docs/comment-reference-evaluation-2026-10-13.md)、[候选与回退](docs/comment-reader-candidate-2026-10-13.md)、[HTTP和回填合同](docs/comment-tools-rollout-2026-10-12.md)。这些早期文档的阶段性“尚未标注”描述以本交接明确日期的状态为准。

**C4审阅补丁说明：** 当前评估器v2已补原判独立摘要、20/40/40范围、调用前阈值类型/范围和全选项概率检查。初次v1批次未保存完整概率向量，仅作为历史诊断，不能追认严格v2验收；无追加模型调用。三组v2零调用预检与242项工程回归通过，见Jev收尾报告。
