## 电商数据分析 Agent

基于 **FastAPI + LangGraph + Chroma + FastMCP + Vue 3 + MySQL** 的电商数据分析 Agent 课程项目，围绕商品、订单与买家评价数据，完整贯通自然语言查询、多模态晒图语义检索、受控业务动作与人工确认、运行追踪与观测看板、MCP 只读工具拆分、首页一键巡检与 20 例自动化评测。

本仓库用于同步课堂代码，主线 23 节与进阶加餐 01～02（MySQL 持久化检查点与动作幂等键、BM25+向量+Rerank 混合检索与 Token 成本监控）已全部完结。**课程笔记和详细操作步骤在[课程网站](https://ai.codenice.cn/courses/ecom-analysis-agent)阅读。**

## 已包含能力

| 模块 | 能力 |
| --- | --- |
| 电商数据与详情 | 商品、订单、评价的列表查询、详情抽屉（商品详情按本人隔离关联报告与预警，订单详情区分无关联评价）与买家晒图查看 |
| 首页概览与一键巡检 | 8 张全局/本人指标卡、锚定最新下单日的近 30 天订单趋势、评分分布、低分关注商品 Top 5、本人最近预警，以及按用户加锁复用挂起运行的一键巡检 |
| 入口分流与多轮路由 | 入口纯规则零模型拦截寒暄、纯标点、跑题与无历史空洞提问；单次模型输出结构化路由决策，承接多轮指代补全与混合补查拆分 |
| 自然语言查询（NL2SQL） | 生成单条 `SELECT`，经 SQLGlot AST 白名单（表/函数/节点）、200 行上限与 5 秒超时约束后在只读数据库连接执行，仅对 MySQL 1054 未知列修复一次 |
| 多模态混合检索（BM25 + Chroma + Rerank） | 商品、评价与经原图路径/魔数/SHA-256 核验的买家晒图描述增量同步入 Chroma；零依赖中文与型号 BM25 配合向量双路召回、RRF 融合与可选 Rerank（异常自动降级），回查 MySQL 原文二次核验原图后再经主题相关性核对与 `review_id` 去重 |
| 受控动作与人工确认（HITL） | LangGraph 9 节点状态图划分查询分析（6 节点）与报告决策（3 节点）；白名单仅允许写报告、发预警、标待复核，高风险经 `interrupt()` 持久化挂起至 MySQL，支持重启恢复、行锁围栏与 `action_key` 幂等单事务执行或整组回滚 |
| 运行追踪、观测看板与成本监控 | 基于 LangGraph v2 `tasks` 事件记录每步耗时、实际 SQL 与失败节点；穿透 MCP 子进程与 SSE 流式采集 LLM/向量/重排 Token 与估算费用落库 `agent_run_usages`，支持本人历史抽屉明细、点赞/点踩反馈及 ECharts 四图与分模型成本看板 |
| MCP 只读工具边界 | 使用官方 FastMCP 以 `stdio` 子进程封装 `query_mysql_tool`、`query_chroma_tool`、`query_logs_tool` 三个只读工具，按次建连并统一超时 `504`、异常映射与模型用量回传 |
| 自动化评测与单元测试 | `backend/tests/` 内置 47 条 `unittest`（42 条纯离线隔离 + 5 条真实 MCP `stdio`）；`backend/eval/` 内置 20 例固定测试集（`run_eval.py`）与混合检索消融评测脚本（`eval_hybrid_rag.py`） |
| 基础功能与安全边界 | 登录注册、UTC JWT 认证、6～64 位密码与 `{bcrypt-sha256-v1}` 长中文密码兼容、流式上传真实字节与图片魔数校验删盘、顶栏未读预警全站联动 |

技术栈：Vue 3、Vite、Element Plus、ECharts、Axios / Fetch、FastAPI、SQLAlchemy 2、MySQL 8、LangGraph、Chroma、FastMCP、OpenAI 兼容接口、SQLGlot。

## 环境要求

- Node.js：按 `frontend/package.json` 的 `engines` 要求配置（建议 22 LTS 或 24 LTS）
- Python：3.12+，依赖版本见 `backend/requirements.txt`
- MySQL：8.0+

## 目录结构

```text
ecom-analysis-agent/
├── sql/
│   ├── ecom-analysis-agent.sql           # 全部 12 张表的完整表结构与基准数据快照
│   ├── lesson19_actions.sql              # 第 19 节诊断报告与预警通知增量建表脚本
│   ├── lesson20_runs.sql                 # 第 20 节运行记录、步骤与反馈增量建表脚本
│   ├── bonus01_checkpoint_idempotency.sql # 加餐 01 检查点表与动作幂等键增量升级脚本
│   └── bonus02_hybrid_rag_cost.sql       # 加餐 02 模型调用 Token 与成本明细增量建表脚本
├── backend/                              # FastAPI + LangGraph + FastMCP 后端
│   ├── app/
│   │   ├── agent/                        # 入口分流、问题改写、状态图、9 节点、MySQL 检查点与相关性核对
│   │   ├── api/                          # HTTP / SSE 路由（含对话、巡检、运行历史、文件上传）
│   │   ├── common/                       # 统一返回与业务异常
│   │   ├── dependencies/                 # JWT 登录态与权限依赖
│   │   ├── mcp_client/                   # stdio MCP 客户端与超时/异常映射
│   │   ├── mcp_server/                   # FastMCP 服务端与 3 个只读查询工具
│   │   ├── models/                       # 12 张业务、动作、观测、检查点与用量表 ORM 模型
│   │   ├── multimodal/                   # 买家晒图路径/魔数核验、视觉描述与本地缓存
│   │   ├── schemas/                      # Pydantic v2 请求与响应模型
│   │   ├── services/                     # NL2SQL、混合检索、重排、动作确认、运行追踪、用量统计与首页巡检等服务
│   │   ├── utils/                        # 密码哈希兼容与 UTC JWT 工具
│   │   └── vectorstore/                  # Chroma 集合管理、零依赖 BM25 分词检索与增量 upsert
│   ├── eval/                             # 20 例固定测试集（run_eval.py）与混合检索消融评测脚本（eval_hybrid_rag.py）
│   ├── tests/                            # 8 份单元测试（共 47 条用例）
│   ├── uploads/                 # 上传目录（含 review_samples/ 演示晒图）
│   ├── requirements.txt
│   ├── .env.example
│   └── .env                     # 本地配置（勿提交真实密钥）
├── frontend/                    # Vue 3 + Vite 管理端
│   ├── src/
│   │   ├── api/
│   │   ├── components/          # OverviewCharts、QueryResult 等组件
│   │   ├── composables/         # useEchart、useAlertUnread
│   │   ├── layouts/
│   │   ├── router/
│   │   ├── utils/
│   │   └── views/               # 首页、对话、历史、看板、报告预警、商品/订单/评价管理
│   └── .env.development
└── README.md
```

## 1. 准备数据库

先在 MySQL 中创建空库（库名可自定，需与 `.env` 一致），例如：

```sql
CREATE DATABASE `ecom-analysis-agent` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

使用 Navicat、DBeaver、MySQL Workbench 等工具，在刚创建的数据库中打开并执行 `sql/ecom-analysis-agent.sql`，还原项目全部 12 张表的结构与基准演示数据。

该文件包含 `products`、`orders`、`reviews`、`users`、`diagnosis_reports`、`alert_notifications`、`agent_runs`、`agent_run_steps`、`agent_feedbacks`、`agent_checkpoints`、`agent_checkpoint_writes`、`agent_run_usages` 十二张表（基准数据为 20 商品、49 订单、46 评价与 3 个演示账号）。

说明：

- 后端启动时会在 MySQL 命名锁保护下串行执行首次建表（含检查点表与模型用量表）及既有动作表幂等补列（`diagnosis_reports`、`alert_notifications` 补齐 `run_id` 与 `action_key`）；若表已由 SQL 建好，不会覆盖已有数据。
- 若从第 23 节或加餐 01 旧库升级，直接重启后端自动升级，或在客户端按需执行 `sql/bonus01_checkpoint_idempotency.sql` 与 `sql/bonus02_hybrid_rag_cost.sql` 即可。
- `sql/ecom-analysis-agent.sql` 包含 `DROP TABLE IF EXISTS` 与重建语句，重复导入会覆盖现有表和数据，请仅在空库或专门的测试库中执行。

## 2. 配置并启动后端

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

参照 `backend/.env.example` 在 `backend` 目录创建 `.env`（`QUERY_DATABASE_URL` 请配置仅具 `SELECT` 权限的只读数据库账号）：

```env
DATABASE_URL=mysql+pymysql://用户名:密码@127.0.0.1:3306/ecom-analysis-agent
QUERY_DATABASE_URL=mysql+pymysql://只读用户:密码@127.0.0.1:3306/ecom-analysis-agent
JWT_SECRET_KEY=请换成足够长的随机字符串
JWT_EXPIRE_HOURS=24
JWT_ALGORITHM=HS256

LLM_BASE_URL=模型兼容接口地址
LLM_API_KEY=对话模型密钥
LLM_MODEL=对话模型名称
LLM_TIMEOUT_SECONDS=60

VISION_BASE_URL=视觉模型兼容接口地址
VISION_API_KEY=视觉模型密钥
VISION_MODEL=视觉模型名称
VISION_TIMEOUT_SECONDS=90

EMBEDDING_BASE_URL=向量模型兼容接口地址
EMBEDDING_API_KEY=向量模型密钥
EMBEDDING_MODEL=向量模型名称
EMBEDDING_TIMEOUT_SECONDS=15
```

首次启动前，在 `backend` 目录激活虚拟环境并初始化本地 Chroma 向量索引（本地索引与视觉描述缓存存放在 `backend/data/`，不随 Git 提交）：

```powershell
# 全量建立 20 商品 + 46 评价索引（含 4 张买家晒图描述）
python -c "from app.services import semantic_service; print(semantic_service.rebuild_index())"

# 后续仅评价或晒图变动时，可执行增量同步
python -c "from app.services import semantic_service; print(semantic_service.sync_review_index())"
```

启动后端服务（人工确认检查点已持久化至 MySQL，代码热重载或重启后端后仍可在「运行历史」恢复确认）：

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

浏览器访问：

- 健康检查：<http://127.0.0.1:8000/>
- 接口文档：<http://127.0.0.1:8000/docs>

VS Code Python 常用配置（打开 `settings.json`）：

```json
{
  "python.analysis.typeCheckingMode": "off",
  "redhat.telemetry.enabled": true,
  "python.analysis.autoImportCompletions": true,
  "python.languageServer": "Pylance",
  "python.analysis.extraPaths": ["./backend"],
  "editor.quickSuggestions": {
      "other": true,
      "comments": false,
      "strings": false
  },
  "[python]": {
    "editor.codeActionsOnSave": {
      "source.organizeImports": "explicit",
      "source.fixAll": "explicit"
    },
    "editor.defaultFormatter": "ms-python.black-formatter"
  }
}
```

## 3. 启动前端

```powershell
cd frontend
npm install
npm run dev
```

开发地址一般为 <http://127.0.0.1:5173>。

`frontend/.env.development` 默认：

```env
VITE_API_BASE_URL=http://127.0.0.1:8000
```

开发模式下，Vite 已将 `/api`、`/uploads` 代理到 `127.0.0.1:8000`，一般无需改前端代理配置。

VS Code 前端配置示例（`settings.json`）：

```json
{
  "editor.formatOnSave": true,
  "editor.formatOnPaste": true,
  "[vue]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode"
  },
  "[javascript]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode"
  },
  "[json]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode"
  }
}
```

## 4. 内置演示账号

导入 `sql/ecom-analysis-agent.sql` 后可用：

| 用户名 | 密码 | 角色 | 用途 |
| --- | --- | --- | --- |
| `admin` | `admin` | 管理员 | 登录后可见「用户管理」及看板全站切换 |
| `aaa` | `123` | 普通用户 | 常规演示与自动化评测主账号 |
| `bbb` | `123` | 普通用户 | 跨用户数据隔离与越权 `403`/`404` 验证账号 |

说明：

- 所有账号的密码已按当前 SQL 中的哈希校验通过，可直接登录；新注册或改密统一限制 6～64 位。
- 页面自行注册的用户角色固定为 `user`，不会自动成为管理员。

## 5. 单元测试与 20 例自动化评测

在 `backend` 目录激活虚拟环境后可执行：

```powershell
# 运行全仓 47 条单元测试（含 42 条离线隔离单测 + 5 条真实 MCP stdio 联调）
python -m unittest discover -s tests -v

# 启动后端且数据库为基准 20/49/46 快照、Chroma 已同步 66 条多模态索引后，运行 20 例端到端评测
python -u -m eval.run_eval --base-url http://127.0.0.1:8000

# 运行混合检索消融对比评测（纯向量 vs BM25+向量+RRF vs 可选 Rerank）
python -m eval.eval_hybrid_rag
```

评测报告会输出至 `backend/data/eval-reports/latest.md` 与 `latest.json`。

## 常见问题

| 现象 | 排查 |
| --- | --- |
| 后端启动报数据库连接错误 | 确认 MySQL 已启动、库已创建、`.env` 中 `DATABASE_URL` 与 `QUERY_DATABASE_URL` 账号密码正确 |
| 前端登录后接口 401 | 确认后端已启动；浏览器本地是否仍有过期 token，可清站点数据后重登 |
| 语义检索报索引不存在或配置变更 | 确认 `.env` 中 `EMBEDDING_*` 与 `VISION_*` 已配置，在 `backend` 目录执行 `semantic_service.rebuild_index()` |
| 确认待执行动作时报 409 失效或处理中 | 旧版升级前遗留的 `awaiting_confirm` 无 MySQL 检查点需重新提问；若提示「正在处理中」说明另一实例/窗口正在执行，或前一次异常中断未满 120 秒租期 |
| 注册或改密报 422 | 新密码长度需为 6～64 位；旧演示账号（如 `aaa` / `123`）登录不受该下限限制 |
| 上传图片报格式或大小错误 | 上传接口校验后缀白名单、非零真实字节数、前 12 字节图片魔数与大小上限 |

## 说明

- `.env` 中的真实密码和 API Key 不提交到仓库，分享配置时使用占位内容。
- 课程笔记在网站阅读，`docs/`、AI 协作说明、本地依赖、运行数据和发布包均不纳入版本管理。
