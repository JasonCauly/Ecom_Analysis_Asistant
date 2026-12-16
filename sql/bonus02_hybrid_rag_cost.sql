-- 进阶加餐 02：模型调用 Token 用量与成本明细增量建表脚本（MySQL 8.0 可重复执行，不影响已有业务数据）
-- 说明：重启后端时 main.py 也会通过 Base.metadata.create_all 自动建表；
-- 如需在 MySQL 客户端手动执行，先选中目标数据库后直接运行本脚本即可。

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `agent_run_usages` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `run_id` int DEFAULT NULL COMMENT '关联运行 ID',
  `step_name` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '触发调用的节点或阶段名',
  `call_type` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '调用类别：llm / embedding / rerank / vision',
  `model_name` varchar(100) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '实际请求的模型名称',
  `prompt_tokens` int NOT NULL DEFAULT '0' COMMENT '输入 Token 数',
  `completion_tokens` int NOT NULL DEFAULT '0' COMMENT '输出 Token 数',
  `total_tokens` int NOT NULL DEFAULT '0' COMMENT '总 Token 数',
  `estimated_cost` decimal(12,6) NOT NULL DEFAULT '0.000000' COMMENT '估算费用（元）',
  `usage_available` int NOT NULL DEFAULT '1' COMMENT '用量可用标记：1真实返回 0缺失降级',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  KEY `idx_agent_run_usages_run_id` (`run_id`),
  KEY `idx_agent_run_usages_create_time` (`create_time`),
  CONSTRAINT `fk_agent_run_usages_run` FOREIGN KEY (`run_id`) REFERENCES `agent_runs` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='Agent 模型调用 Token 与成本明细表';
