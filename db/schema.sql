-- =====================================================================
-- 个人财务记账系统 数据库初始化脚本（SQLite 3）
-- 版本：1.0     生成日期：2026-12-25
-- 用法一（推荐，程序首次启动会自动建库，无需手工执行）：
--     python app.py
-- 用法二（手工建空库）：
--     sqlite3 data/finance.db < db/schema.sql
-- 兼容性：全部语句使用 IF NOT EXISTS / INSERT OR IGNORE，可重复执行，
--         不会删除或覆盖已有数据。字段类型按 SQLite 的动态类型规则书写，
--         长度与精度不做强制约束，仅作说明保留在注释中。
-- 表清单：t_transaction 记账流水、t_category 分类、t_budget 月度预算、
--         t_force_config 强制存款全局配置、t_force_month 月度存款单、
--         t_force_bucket 三桶额度、t_force_goal 存钱目标、
--         t_force_ledger 资金流水（账本式，只增不改）。
-- =====================================================================

PRAGMA encoding = 'UTF-8';
PRAGMA journal_mode = WAL;      -- 允许读写并发，避免单写锁阻塞页面读
PRAGMA foreign_keys = OFF;      -- 关联字段用应用层维护，不用外键约束

-- ---------------------------------------------------------------------
-- 1. t_transaction 记账流水
--    tx_type：1 = 收入，2 = 支出（写入前由 tx_type_num() 统一归一）
--    category：直接存分类名称，与 t_category.name 逻辑对应
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS t_transaction (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,   -- 流水号
    tx_date  TEXT    NOT NULL,                    -- 发生日期 YYYY-MM-DD
    tx_type  INTEGER NOT NULL,                    -- 1 收入 / 2 支出
    category TEXT    NOT NULL,                    -- 分类名称
    amount   REAL    NOT NULL,                    -- 金额，始终为正数
    note     TEXT    DEFAULT ''                   -- 备注
);
CREATE INDEX IF NOT EXISTS idx_tx_date ON t_transaction(tx_date);

-- ---------------------------------------------------------------------
-- 2. t_category 分类
--    kind：1 = 收入分类，2 = 支出分类；同一名称可同时存在于两个 kind
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS t_category (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT    NOT NULL,                        -- 分类名称，最长 20
    kind INTEGER NOT NULL,                        -- 1 收入 / 2 支出
    sort INTEGER DEFAULT 0,                       -- 展示顺序
    UNIQUE(name, kind)
);

-- ---------------------------------------------------------------------
-- 3. t_budget 月度预算：一个月一个分类只能有一条记录
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS t_budget (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    month    TEXT    NOT NULL,                    -- 归属月份 YYYY-MM
    category TEXT    NOT NULL,                    -- 分类名称
    amount   REAL    NOT NULL,                    -- 预算金额
    UNIQUE(month, category)
);

-- ---------------------------------------------------------------------
-- 4. t_force_config 强制存款全局配置：单行表，主键固定为 1
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS t_force_config (
    id     INTEGER PRIMARY KEY CHECK(id = 1),     -- 固定 1，保证只有一行
    target REAL    DEFAULT 0,                     -- 每月强制存款目标
    updated TEXT   DEFAULT ''                     -- 最后修改时间
);

-- ---------------------------------------------------------------------
-- 5. t_force_month 月度存款单
--    settled：0 未结算，1 已结算（已结算不可再存入或调额度）
--    net：本月净存入，reward：抽奖返还未中部分
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS t_force_month (
    month   TEXT PRIMARY KEY,                     -- 月份 YYYY-MM
    target  REAL    DEFAULT 0,                    -- 当月目标（快照）
    deposit REAL    DEFAULT 0,                    -- 当月累计存入
    settled INTEGER DEFAULT 0,                    -- 0 未结算 / 1 已结算
    net     REAL    DEFAULT 0,                    -- 净存入
    reward  REAL    DEFAULT 0,                    -- 抽奖退回金额
    created TEXT    DEFAULT ''                    -- 创建时间
);

-- ---------------------------------------------------------------------
-- 6. t_force_bucket 三桶额度：一种消费方式一行，联合主键
--    bucket：must 必交 / life 生活 / grow 成长
--    base 基础额度，elastic 弹性额度，shrink 已收缩金额
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS t_force_bucket (
    month  TEXT NOT NULL,                         -- 月份 YYYY-MM
    bucket TEXT NOT NULL,                         -- must / life / grow
    base   REAL DEFAULT 0,                        -- 基础额度
    elastic REAL DEFAULT 0,                       -- 弹性额度
    shrink REAL DEFAULT 0,                        -- 已收缩金额（可逆）
    PRIMARY KEY(month, bucket)
);

-- ---------------------------------------------------------------------
-- 7. t_force_goal 存钱目标：同一时间只有一条 active
--    kind：item 物品 / money 金额；periods：0 或 1 表示不分期
--    status：active 进行中 / done 已完成 / archived 已归档
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS t_force_goal (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    kind     TEXT    NOT NULL,                    -- item / money
    name     TEXT    NOT NULL,                    -- 目标名称
    price    REAL    NOT NULL,                    -- 目标金额，需大于 0
    periods  INTEGER DEFAULT 0,                   -- 分期期数 0~36
    status   TEXT    DEFAULT 'active',            -- active / done / archived
    created  TEXT    DEFAULT '',
    finished TEXT    DEFAULT ''
);

-- ---------------------------------------------------------------------
-- 8. t_force_ledger 资金流水：账本式记录，只增不改
--    pool：vault 存款库 / free 自由资金库
--    kind：deposit 存入 / shrink 收缩 / reward 抽奖 / goal 结算或购买 /
--          undo 撤销 / withdraw 取回
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS t_force_ledger (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,                        -- 发生时间
    ym      TEXT DEFAULT '',                      -- 归属月份
    pool    TEXT NOT NULL,                        -- vault / free
    kind    TEXT NOT NULL,                        -- 流水类型
    amount  REAL NOT NULL,                        -- 有符号金额，支出为负
    note    TEXT DEFAULT '',
    goal_id INTEGER DEFAULT 0                     -- 关联目标，0 表示无
);
CREATE INDEX IF NOT EXISTS idx_force_ledger_pool ON t_force_ledger(pool);

-- =====================================================================
-- 初始数据
-- =====================================================================
-- 8 个支出分类（kind = 2）
INSERT OR IGNORE INTO t_category(id, name, kind, sort) VALUES
    (1,  '餐饮',     2, 0),
    (2,  '交通',     2, 1),
    (3,  '购物',     2, 2),
    (4,  '居住',     2, 3),
    (5,  '娱乐',     2, 4),
    (6,  '医疗',     2, 5),
    (7,  '学习',     2, 6),
    (8,  '人情',     2, 7),
    (9,  '话费',     2, 8),
    (10, '其他',     2, 9),
    (11, '强制存款', 2, 10);

-- 5 个收入分类（kind = 1）
INSERT OR IGNORE INTO t_category(id, name, kind, sort) VALUES
    (12, '工资',   1, 0),
    (13, '兼职',   1, 1),
    (14, '奖学金', 1, 2),
    (15, '理财',   1, 3),
    (16, '其他',   1, 4);

-- 强制存款默认目标 1000 元/月（仅当不存在时插入，不覆盖用户改过的值）
INSERT OR IGNORE INTO t_force_config(id, target, updated) VALUES
    (1, 1000.0, '2026-12-25 00:00:00');
