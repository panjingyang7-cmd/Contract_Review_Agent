<div align="center">

# 商务合同辅助审阅 Agent

**让合同初审有据可查，让法务复核有迹可循。**

基于 LangGraph 与 RAG 的合同辅助审阅平台，连接业务发起、知识检索、风险草稿、法务复核与报告交付。

[快速开始](#快速开始) · [业务流程](#业务流程) · [系统架构](#系统架构) · [项目结构](#项目结构) · [使用限制](#使用限制)

![License](https://img.shields.io/badge/license-MIT-blue) ![Backend](https://img.shields.io/badge/backend-FastAPI-009688) ![Frontend](https://img.shields.io/badge/frontend-Vue%203-4FC08D) ![Orchestration](https://img.shields.io/badge/orchestration-LangGraph-1C3C3C)

</div>

> 本项目提供辅助意见，合同最终审阅结论由法务人员确认。项目适合学习、演示与试用；投入真实业务前，需要结合组织要求完成安全、容量和合规验证。

## 项目简介

合同审阅往往需要业务人员补充背景、系统检索制度与范本、法务核对原文并形成意见。本项目将这些步骤组织为可追溯的工作流：业务人员上传合同并指定法务，系统生成带原文位置和依据的风险草稿，法务逐条复核后发布最终报告。

**覆盖角色：**业务人员发起审阅并查看结果；指定法务处理发现并发布报告；管理员维护用户、检查项和知识材料，查看任务及审计记录。

## 核心能力

| 能力 | 说明 |
| --- | --- |
| 合同解析 | 支持电子版 PDF、DOCX；保留段落或页码定位，扫描版 PDF 暂不支持 OCR。 |
| AI 辅助审阅 | 按合同类型与我方立场匹配检查项，结合合同和知识材料生成风险说明与修改建议。 |
| 可追溯依据 | 风险条目关联原文摘录、位置、检查项和知识材料版本；无法核验的信息标记为待人工核实。 |
| 人工复核与交付 | 法务可确认、修改、驳回或补充风险；发布后可导出 Word 报告，驳回条目单列附录。 |
| 知识库与问答 | 管理员维护制度和范本；本地 BGE 生成向量，Milvus 检索，回答附带来源。 |
| 质量评测 | 保存法务反馈与固定评测样例，对比不同运行的发现、引用、耗时和模型用量。 |
| 任务与权限 | PostgreSQL 持久化任务队列；提供角色权限、租户隔离、任务监控、审计与备份恢复工具。 |

## 业务流程

```mermaid
flowchart LR
    A[业务上传合同<br/>选择类型与立场] --> B[解析文本与定位]
    B --> C[匹配规则与检索知识]
    C --> D[生成并校验风险草稿]
    D --> E[法务逐条复核]
    E --> F[发布最终报告]
    F --> G[业务查看或导出 Word]
    E --> H[质量反馈与固定样例]
    H --> I[运行评测与版本对比]
```

## 系统架构

```mermaid
flowchart TB
    U[业务人员 / 法务 / 管理员] --> UI[Vue 3 + Vite + Element Plus]
    UI --> API[FastAPI API]
    API --> DB[(PostgreSQL<br/>业务数据 / 任务 / 审计)]
    API --> FS[本地文件存储<br/>合同原件]
    DB --> W[独立工作进程]
    W --> G[LangGraph 审阅流程]
    G --> LLM[OpenAI 兼容聊天模型<br/>默认 DeepSeek]
    G --> R[规则匹配与知识检索]
    API --> R
    R --> BGE[本地 BGE 嵌入模型]
    BGE --> MV[(Milvus 向量检索)]
    MV --> INFRA[etcd + MinIO<br/>Milvus 依赖服务]
```

LangGraph 包含五个顺序节点：`extract` 文本提取、`facts` 合同要素提取、`context` 规则与知识上下文、`assess` 风险分析、`validate` 原文和引用校验。审阅与评测任务由独立工作进程领取；任务执行历史、租约和状态写入 PostgreSQL。MinIO 在此作为 Milvus 的依赖服务，合同原件默认保存于本地 `storage/`。

**技术栈：**Python、FastAPI、LangGraph、SQLAlchemy、Alembic、PostgreSQL、Milvus、Transformers / BGE、Vue 3、Vite、Element Plus。

## 快速开始

### 环境准备

- Python 3.11+、Node.js 20+、Docker Desktop / Docker Compose。
- 可用的 OpenAI 兼容聊天模型 API 密钥；默认配置为 DeepSeek。
- 首次下载本地嵌入模型需要网络。以下以 Windows PowerShell 为例，所有命令均在项目根目录执行，前端命令除外。

### 1. 获取代码和配置

```powershell
git clone https://github.com/panjingyang7-cmd/Contract_Review_Agent.git
cd Contract_Review_Agent
Copy-Item .env.example .env
```

编辑 `.env`，设置至少 32 字符的 `JWT_SECRET`、`MODEL_API_KEY` 和不少于 10 位的 `BOOTSTRAP_ADMIN_PASSWORD`。按需修改模型地址、模型名与管理员邮箱。不要将 `.env` 或真实合同提交到公开仓库。

### 2. 启动基础服务并初始化

```powershell
docker compose up -d
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m scripts.migrate_database
python -m scripts.download_embedding_model
```

Compose 启动 PostgreSQL、Milvus 及其依赖；BGE 模型下载到 `models/bge-small-zh-v1.5`。初始化完成后，分别打开三个终端运行以下服务。

### 3. 启动 API 和工作进程

```powershell
# 终端 1：项目根目录，激活虚拟环境后
python -m uvicorn backend.main:app --reload
```

```powershell
# 终端 2：项目根目录，激活虚拟环境后
python -m backend.worker
```

工作进程必须运行，否则审阅和评测任务会停留在排队状态。

### 4. 启动前端

```powershell
# 终端 3
cd frontend
npm install
npm run dev
```

访问 [http://localhost:5173](http://localhost:5173)，使用 `.env` 配置的管理员账号登录，默认租户为 `default`。API 交互文档位于 [http://localhost:8000/docs](http://localhost:8000/docs)。

### 5. 跑通一次审阅

1. 管理员创建业务账号和法务账号，并在「知识与规则」中维护检查项和知识材料。
2. 业务人员登录，上传 `samples/` 中的虚构合同，选择合同类型、我方立场和指定法务。
3. 等待任务进入法务复核；法务逐条确认、修改或驳回，必要时补充风险。
4. 法务发布报告后，业务人员可查看结果并导出 Word 报告。

## 主要配置

| 变量 | 用途 |
| --- | --- |
| `DATABASE_URL` | PostgreSQL 连接地址。 |
| `JWT_SECRET` | 登录令牌签名密钥。 |
| `MODEL_API_KEY` / `MODEL_BASE_URL` / `MODEL_NAME` | OpenAI 兼容聊天模型的密钥、地址和名称。 |
| `MILVUS_URI` / `EMBEDDING_MODEL` | Milvus 地址与本地嵌入模型路径。 |
| `STORAGE_DIR` | 合同文件本地保存目录。 |
| `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` | 初始管理员账号与密码。 |
| `WORKER_LEASE_SECONDS` / `WORKER_HEARTBEAT_SECONDS` | 工作进程租约及心跳间隔。 |

完整示例见 [.env.example](.env.example)。默认数据库与 MinIO 凭据仅供本地开发。调用聊天模型时，相关合同内容及知识片段可能发送到配置的模型服务，请按组织要求选择服务和数据。

## 项目结构

```text
backend/       API、审阅工作流、检索、任务、权限和报告导出
frontend/      Vue 页面与组件
migrations/    Alembic 数据库迁移
scripts/       模型下载、备份恢复与验证脚本
tests/         后端测试
samples/       虚构合同测试样本
docs/          配置与功能说明
docker-compose.yml  PostgreSQL 和 Milvus 等基础服务
```

## 测试与运维

```powershell
python -m pytest tests -q
cd frontend
npm run build
```

配置 Milvus 并下载 BGE 模型后，从项目根目录运行 `python -m scripts.check_knowledge_upload`。它用仓库内的虚构合同检查知识材料上传、向量索引、版本停用及检索，使用临时数据库和独立向量集合。

更新代码后，在启动 API 和工作进程前执行 `python -m scripts.migrate_database`。已有数据的部署应先备份，并在隔离环境验证恢复。备份、恢复、租户、安全和任务队列的操作细节见 [部署与运维详解](docs/部署与运维详解.md)。

更多说明：[合同类型与规则配置](docs/合同类型与规则配置.md) · [耗时与评测对比](docs/耗时与评测对比.md) · [Word 最终报告导出](docs/最终报告导出.md)。

## 使用限制

- 支持可提取文本的 PDF 和 DOCX；扫描版 PDF 暂不支持 OCR。
- 不提供外部法规实时检索、自动签约判断或原合同 Word 修订痕迹。
- 向量模型默认本地运行；聊天模型默认调用外部兼容 API。模型生成内容需要法务核对，评测结果不能单独证明法律判断正确。
- 审计记录不等同于防篡改审计，Word 导出文件可编辑；正式部署还需完善密钥管理、HTTPS、备份及权限配置。

## 致谢与许可证

项目参考 [EduAgent](https://github.com/panjingyang7-cmd/EduAgent) 的分层与编排方式，并借鉴 [Fayan](https://github.com/Nakoem/fayan-contract-review) 和 [LexReviewer](https://github.com/LexStack-AI/LexReviewer) 的相关思路。项目自有代码采用 [MIT License](LICENSE)；第三方依赖和模型遵循各自许可证。
