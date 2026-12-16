-- 诊断报告与站内预警通知增量建表脚本（可重复执行，不影响已有业务数据）
-- 说明：重启后端时 main.py 也会通过 Base.metadata.create_all 自动建表；
-- 如需在 MySQL 客户端手动建表，直接选中目标数据库后执行本脚本即可。

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `diagnosis_reports` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `question` varchar(1000) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '用户问题',
  `summary` text COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '诊断摘要',
  `route` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '查询方式',
  `risk_level` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'low' COMMENT '风险等级 low/high',
  `evidence_count` int NOT NULL DEFAULT '0' COMMENT '评价证据条数',
  `product_id` int DEFAULT NULL COMMENT '关联商品 ID',
  `created_by` int DEFAULT NULL COMMENT '触发用户 ID',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  KEY `idx_diagnosis_reports_product_id` (`product_id`),
  KEY `idx_diagnosis_reports_created_by` (`created_by`),
  CONSTRAINT `fk_diagnosis_reports_product` FOREIGN KEY (`product_id`) REFERENCES `products` (`id`),
  CONSTRAINT `fk_diagnosis_reports_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='诊断报告表';

CREATE TABLE IF NOT EXISTS `alert_notifications` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `title` varchar(100) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '预警标题',
  `content` text COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '预警内容',
  `level` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'warning' COMMENT '预警等级 warning/critical',
  `product_id` int DEFAULT NULL COMMENT '关联商品 ID',
  `is_read` int NOT NULL DEFAULT '0' COMMENT '已读状态：0未读 1已读',
  `created_by` int DEFAULT NULL COMMENT '触发用户 ID',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  KEY `idx_alert_notifications_product_id` (`product_id`),
  KEY `idx_alert_notifications_created_by` (`created_by`),
  CONSTRAINT `fk_alert_notifications_product` FOREIGN KEY (`product_id`) REFERENCES `products` (`id`),
  CONSTRAINT `fk_alert_notifications_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='预警通知表';
