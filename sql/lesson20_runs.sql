-- Agent 运行追踪、步骤明细与用户反馈增量建表脚本（可重复执行，不影响已有业务数据）
-- 说明：重启后端时 main.py 也会通过 Base.metadata.create_all 自动建表；
-- 如需在 MySQL 客户端手动建表，直接选中目标数据库后执行本脚本即可。

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `agent_runs` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `thread_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'LangGraph 线程 ID',
  `question` varchar(1000) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '用户原始问题',
  `user_id` int NOT NULL COMMENT '提问用户 ID',
  `route` varchar(30) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '查询方式：sql / semantic_product / semantic_review / clarify',
  `status` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'running' COMMENT '运行状态：running / awaiting_confirm / success / cancelled / error',
  `elapsed_ms` int DEFAULT NULL COMMENT 'Agent 执行总耗时（毫秒，不含人工等待时间）',
  `error_message` varchar(500) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '用户可见的失败提示',
  `answer_preview` text COLLATE utf8mb4_unicode_ci COMMENT '回答摘要（前 500 字）',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_agent_runs_thread_id` (`thread_id`),
  KEY `idx_agent_runs_user_id` (`user_id`),
  KEY `idx_agent_runs_create_time` (`create_time`),
  CONSTRAINT `fk_agent_runs_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='Agent 运行记录表';

CREATE TABLE IF NOT EXISTS `agent_run_steps` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `run_id` int NOT NULL COMMENT '所属运行 ID',
  `step_order` int NOT NULL COMMENT '步骤序号，从 1 开始递增',
  `step_name` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '节点或阶段名，如 structured_query / answering',
  `summary` varchar(500) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '步骤摘要说明',
  `success` int NOT NULL DEFAULT '1' COMMENT '执行结果：1成功 0失败',
  `elapsed_ms` int DEFAULT NULL COMMENT '本步耗时（毫秒）',
  `detail` text COLLATE utf8mb4_unicode_ci COMMENT '可选结构化明细 JSON（如 SQL 或动作结果）',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_run_step_order` (`run_id`, `step_order`),
  KEY `idx_agent_run_steps_run_id` (`run_id`),
  CONSTRAINT `fk_agent_run_steps_run` FOREIGN KEY (`run_id`) REFERENCES `agent_runs` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='Agent 运行步骤明细表';

CREATE TABLE IF NOT EXISTS `agent_feedbacks` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `run_id` int NOT NULL COMMENT '关联运行 ID',
  `user_id` int NOT NULL COMMENT '反馈用户 ID',
  `rating` int NOT NULL COMMENT '反馈评分：1有用 / -1没用',
  `comment` varchar(500) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '可选备注说明',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_feedback_run_user` (`run_id`, `user_id`),
  KEY `idx_agent_feedbacks_run_id` (`run_id`),
  KEY `idx_agent_feedbacks_user_id` (`user_id`),
  CONSTRAINT `fk_agent_feedbacks_run` FOREIGN KEY (`run_id`) REFERENCES `agent_runs` (`id`),
  CONSTRAINT `fk_agent_feedbacks_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='Agent 回答反馈表';
