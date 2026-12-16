-- 进阶加餐 01：MySQL 持久化检查点与动作幂等键增量迁移脚本（MySQL 8.0 可重复执行，不影响已有业务数据）
-- 说明：重启后端时 main.py 也会自动建表并补齐缺失列与唯一索引；
-- 如需在 MySQL 客户端手动执行，先选中目标数据库后直接运行本脚本即可。

SET NAMES utf8mb4;

-- 1. LangGraph 检查点主表与中间写入表
CREATE TABLE IF NOT EXISTS `agent_checkpoints` (
  `thread_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'LangGraph 线程 ID',
  `checkpoint_ns` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '子图命名空间，主图为空串',
  `checkpoint_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '单调递增检查点 ID',
  `parent_checkpoint_id` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '父检查点 ID',
  `checkpoint_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '检查点序列化类型标识',
  `checkpoint_blob` longblob NOT NULL COMMENT '序列化后的完整检查点字节流',
  `metadata_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '元数据序列化类型标识',
  `metadata_blob` longblob NOT NULL COMMENT '序列化后的检查点元数据字节流',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`thread_id`, `checkpoint_ns`, `checkpoint_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='LangGraph 检查点主表';

CREATE TABLE IF NOT EXISTS `agent_checkpoint_writes` (
  `thread_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'LangGraph 线程 ID',
  `checkpoint_ns` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '子图命名空间',
  `checkpoint_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '关联检查点 ID',
  `task_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'LangGraph 任务 ID',
  `idx` int NOT NULL COMMENT '写入序号（特殊通道如 __interrupt__ 为负数）',
  `channel` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '写入目标通道名',
  `task_path` varchar(255) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '任务路径，用于确定性回放排序',
  `value_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '值序列化类型标识',
  `value_blob` longblob NOT NULL COMMENT '序列化后的写入值字节流',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`thread_id`, `checkpoint_ns`, `checkpoint_id`, `task_id`, `idx`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='LangGraph 检查点中间写入表';

-- 2. diagnosis_reports 增量补列与唯一索引（按 INFORMATION_SCHEMA 判重，支持重复执行）
SET @sql = IF(
  EXISTS (
    SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'diagnosis_reports' AND COLUMN_NAME = 'run_id'
  ),
  'SELECT 1',
  'ALTER TABLE `diagnosis_reports` ADD COLUMN `run_id` int DEFAULT NULL COMMENT ''来源运行 ID'''
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @sql = IF(
  EXISTS (
    SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'diagnosis_reports' AND COLUMN_NAME = 'action_key'
  ),
  'SELECT 1',
  'ALTER TABLE `diagnosis_reports` ADD COLUMN `action_key` varchar(128) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT ''动作幂等键（同运行同动作唯一）'''
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @sql = IF(
  EXISTS (
    SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'diagnosis_reports' AND COLUMN_NAME = 'run_id'
  ),
  'SELECT 1',
  'CREATE INDEX `idx_diagnosis_reports_run_id` ON `diagnosis_reports` (`run_id`)'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @sql = IF(
  EXISTS (
    SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'diagnosis_reports' AND COLUMN_NAME = 'action_key' AND NON_UNIQUE = 0
  ),
  'SELECT 1',
  'CREATE UNIQUE INDEX `uq_diagnosis_reports_action_key` ON `diagnosis_reports` (`action_key`)'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- 3. alert_notifications 增量补列与唯一索引
SET @sql = IF(
  EXISTS (
    SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'alert_notifications' AND COLUMN_NAME = 'run_id'
  ),
  'SELECT 1',
  'ALTER TABLE `alert_notifications` ADD COLUMN `run_id` int DEFAULT NULL COMMENT ''来源运行 ID'''
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @sql = IF(
  EXISTS (
    SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'alert_notifications' AND COLUMN_NAME = 'action_key'
  ),
  'SELECT 1',
  'ALTER TABLE `alert_notifications` ADD COLUMN `action_key` varchar(128) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT ''动作幂等键（同运行同动作唯一）'''
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @sql = IF(
  EXISTS (
    SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'alert_notifications' AND COLUMN_NAME = 'run_id'
  ),
  'SELECT 1',
  'CREATE INDEX `idx_alert_notifications_run_id` ON `alert_notifications` (`run_id`)'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @sql = IF(
  EXISTS (
    SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'alert_notifications' AND COLUMN_NAME = 'action_key' AND NON_UNIQUE = 0
  ),
  'SELECT 1',
  'CREATE UNIQUE INDEX `uq_alert_notifications_action_key` ON `alert_notifications` (`action_key`)'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
