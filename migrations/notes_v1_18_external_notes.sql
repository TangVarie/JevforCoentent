-- ════════════════════════════════════════════════════════════════════
-- truth_vault v1.18 · 外部笔记表（judge 仓 docs/31 §3 位置 ⑧；TV D-085）
-- ════════════════════════════════════════════════════════════════════
-- 存外部公开笔记的正文与互动数；判定答案在 note_feature_answers(subject_type='external_note', subject_id=note_id)。
-- 互动数只在这张表里，参考分布按它分组；任何进 Jev 的 state 都不带它（Mode A）。
-- 不进 v_l2_labels、不进书架、不进 reference_samples 的自动通道；要给三省六部用时带 source='tikhub' 另走一条。
-- 幂等：IF NOT EXISTS。RLS 与 TV 其余表同（ENABLE，service_role 写）。
--
-- 部署: 在 notes_v1_17 之后（视图读 v1_13 建的 note_feature_answers；external_note 的账本行要先有
--   v1_17 放宽的 subject_type CHECK 才写得进）。TV 部署链: … → v1_13 → v1_17 → v1_18。
-- 这份文件由 judge 仓提供，TV 只在头注释加了出处与部署顺序，SQL 一字未改。
-- ════════════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS truth_vault.external_notes (
    note_id        TEXT PRIMARY KEY,          -- 平台 note_id
    platform       TEXT NOT NULL DEFAULT 'xiaohongshu',
    category       TEXT NOT NULL,             -- config 里的品类名
    keyword        TEXT NOT NULL,             -- 搜到它的关键词
    sort_type      TEXT,                      -- popularity_descending / general / …（哪一半来的）
    title          TEXT,
    body           TEXT NOT NULL,
    author         TEXT,
    author_id      TEXT,
    liked          INT,
    collected      INT,
    comments       INT,
    shares         INT,
    publish_time   TEXT,                      -- 平台给了就照存；没给的从 note_id 前 8 位十六进制解（J-17、D-138；早于 2013 或晚于抓取 + 1 天的留空）
    voice          TEXT,                      -- 分诊：普通用户 / 达人测评 / 商家或品牌 / 媒体或科普
    ad_like        BOOLEAN,
    has_product    BOOLEAN,
    run_id         TEXT NOT NULL,
    source         TEXT NOT NULL DEFAULT 'tikhub',
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tv_external_notes_cat ON truth_vault.external_notes (category, fetched_at DESC);
ALTER TABLE truth_vault.external_notes ENABLE ROW LEVEL SECURITY;

-- 参考分布视图：每题每取值在「高互动组（同品类互动数前四分之一）」和其余里的占比
-- 分位数按品类先 GROUP BY 算成一张 CTE 再 JOIN：PostgreSQL 不允许有序集聚合（percentile_cont）配 OVER 窗口
-- （报错 "OVER is not supported for ordered-set aggregate percentile_cont"）。PG 16 实跑验证过能建、能查，share 每组求和为 1。
-- 分组带 question_version / bank_sha256 / extractor：题目改版、题库改字、模型升级后新旧两套行不混在一个分母里
-- （v_feature_contrast 还多按 bank_version 分，这里 bank_version 由 bank_sha256 蕴含）。
-- 先 DROP 再建：CREATE OR REPLACE VIEW 不允许改列序 / 在中间插列，从更早的草案版视图升级会报 "cannot change name of view column"。
DROP VIEW IF EXISTS truth_vault.v_external_reference;
CREATE VIEW truth_vault.v_external_reference AS
WITH eng AS (
    SELECT e.note_id, e.category,
           (COALESCE(e.liked,0) + COALESCE(e.collected,0) + COALESCE(e.comments,0)) AS engagement
    FROM truth_vault.external_notes e
), cut AS (
    SELECT category, percentile_cont(0.75) WITHIN GROUP (ORDER BY engagement) AS cut
    FROM eng GROUP BY category
), grp AS (
    SELECT eng.note_id, eng.category,
           CASE WHEN eng.engagement >= cut.cut THEN 'top' ELSE 'rest' END AS grp
    FROM eng JOIN cut USING (category)
)
SELECT g.category, a.question_id, a.question_version, a.bank_sha256, a.extractor, a.answer, g.grp, COUNT(*) AS n,
       ROUND(COUNT(*)::numeric / SUM(COUNT(*)) OVER (PARTITION BY g.category, a.question_id, a.question_version, a.bank_sha256, a.extractor, g.grp), 3) AS share
FROM truth_vault.note_feature_answers a
JOIN grp g ON g.note_id = a.subject_id
WHERE a.subject_type = 'external_note' AND a.run_tag = 'external' AND a.answer IS NOT NULL
GROUP BY 1, 2, 3, 4, 5, 6, 7;
