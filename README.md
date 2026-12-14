# PipeFlow

Visual AI Pipeline Orchestration Engine — drag-and-drop workflow editor with dependency-ordered execution and real-time progress tracking.

## Features

- **Visual Workflow Editor** — Drag-and-drop canvas with React Flow. Connect nodes, build DAG pipelines
- **DAG Engine** — Topological ordering and per-node snapshots; independent non-model nodes run before paid model calls, then sibling LLM nodes run concurrently with at most three calls at once
- **10+ Node Types** — LLM, Code, HTTP, Branch, Loop, Merge, Normalize, Input/Output, Sub-Workflow, Tool
- **Real-Time Tracking** — WebSocket live logs, per-node progress, execution snapshots
- **Publish as API** — Deploy any workflow as a REST endpoint
- **Template Marketplace** — 5 built-in workflow templates, import with one click
- **Version History** — Full version tracking and rollback
- **JWT Authentication** — User registration/login with role-based access
- **Dark Mode** — Full light/dark theme
- **List Tools** — Filter, deduplicate, sort (including top N), group, and join lists without writing Python code

## Architecture

```
┌─────────────────┐     ┌──────────────┐     ┌──────────────┐
│   React Flow     │────▶│   FastAPI     │────▶│   SQLite     │
│   Canvas Editor  │     │   Backend     │     │  (Metadata)  │
└─────────────────┘     └──────┬───────┘     └──────────────┘
                               │
                        ┌──────▼───────┐     ┌──────────────┐
                        │ Background   │     │   Docker     │
                        │   Tasks      │     │ Code Runner  │
                        └──────┬───────┘     └──────────────┘
                               │
                        ┌──────▼───────┐
                        │   DeepSeek   │
                        │   AI Nodes   │
                        └──────────────┘
```

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python + FastAPI + SQLAlchemy (async) + SQLite |
| Execution | FastAPI background tasks; independent sibling LLM nodes run concurrently, other nodes execute in order |
| AI Engine | LangChain + DeepSeek |
| Real-Time | WebSocket |
| Frontend | React 18 + TypeScript + Tailwind CSS + React Flow |
| State | Zustand |
| Auth | JWT + sha256_crypt |

## Quick Start

### Prerequisites

- Python 3.10+, Node.js 18+
- A model provider API key for LLM nodes; Docker for Code nodes

### 1. Backend

```bash
cd backend
cp .env.example .env
# Edit .env: set a strong SECRET_KEY; configure model connections in the app
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Workflows run as in-process background tasks. Keep the backend running while a workflow executes.

### 2. Frontend

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173

### 3. Docker Compose (all-in-one)

```bash
DEEPSEEK_API_KEY=sk-xxx docker-compose up
```

## Node Types

| Node | Icon | Description |
|------|------|-------------|
| Input | ↓ | Workflow entry point |
| LLM | 🧠 | DeepSeek-powered AI text generation |
| Code | ⌨ | Python in a disposable, restricted Docker container; disabled until configured |
| HTTP | 🌐 | Make API requests |
| Branch | 🔀 | Conditional routing (true/false) |
| Loop | 🔁 | Iterate over items |
| Merge | 🔗 | Combine multiple inputs |
| Normalize | 🔧 | Transform/format data |
| Output | ↑ | Workflow exit point |
| Sub-Workflow | 📋 | Nest another workflow |
| Tool | 🔨 | Dispatch to external tool |

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/auth/register` | Register new user |
| POST | `/api/auth/login` | Login and get JWT |
| GET | `/api/auth/me` | Get current user |
| GET/POST | `/api/workflows` | List / Create workflows |
| GET/PUT/DELETE | `/api/workflows/:id` | CRUD workflow |
| POST | `/api/workflows/:id/execute` | Execute workflow (creates run) |
| GET | `/api/workflows/:id/runs` | List workflow runs |
| GET | `/api/workflows/:id/runs/:run` | Get run details + snapshots |
| WS | `/api/workflows/ws/:run_id` | Live progress via WebSocket |
| POST | `/api/workflows/:id/publish` | Publish as API endpoint |
| GET | `/api/workflows/:id/versions` | List versions |
| POST | `/api/workflows/:id/rollback/:v` | Rollback to version |
| GET | `/api/templates` | Browse templates |
| POST | `/api/templates/:id/import` | Import template |
| POST | `/api/published/:path` | Execute published workflow |

## Project Structure

```
pipeflow/
├── backend/
│   ├── app/
│   │   ├── core/               # Config, database, auth, logging, websocket
│   │   ├── models/             # User, Workflow, Run, Snapshot, Template
│   │   ├── schemas/            # Pydantic validation
│   │   ├── services/           # DAG engine, template seeder
│   │   ├── routers/            # Auth, workflows, templates, published
│   │   └── main.py
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── api/                # API client + WebSocket
│   │   ├── components/
│   │   │   ├── nodes/          # LLMNode, CodeNode, HttpNode, BranchNode
│   │   │   └── panels/         # NodeConfig, ExecutionLog, Template
│   │   ├── pages/              # Dashboard, Workflows, Editor
│   │   ├── stores/             # Auth, Workflow, Editor stores
│   │   └── hooks/              # useWebSocket
│   └── package.json
├── docker-compose.yml
└── README.md
```

## Built-in Templates

| Template | Description |
|----------|-------------|
| Simple Q&A | Input → LLM → Output |
| Code Review | Input → LLM → Code → LLM (review) → Output (requires Code runner) |
| Web Research | Input → LLM → HTTP → Normalize → LLM → Output |
| Multi-Branch | Input → Branch → [LLM-A, LLM-B] → Merge → Output |
| Data Processing | Input → Code → Code → Code → Output (requires Code runner) |

### Enable the Python Code node (local host deployment)

The Code node is disabled by default. On Windows, start Docker Desktop with the Linux engine, then run `docker pull python:3.12-alpine` once as the administrator of this PipeFlow installation. Set `CODE_RUNNER_ENABLED=true` in `backend/.env`, optionally pin `CODE_RUNNER_IMAGE` to an approved digest, and restart the backend. The editor checks runner availability periodically; Code becomes draggable when the backend can inspect the local image. The image is never pulled during a workflow run.

Code receives upstream JSON data as `input`. Set `result` to a JSON-serializable value, for example `result = input.get("value", 0) * 2`; if `result` is not set, captured `print` output is used. Each run gets a new container with no network, host mounts, or inherited API keys; it runs as a non-root user with a read-only filesystem, reduced privileges, a 12-second deadline, and CPU, memory, process, input, and output limits. The local backend accepts at most two concurrent Code containers per process. Only Python is supported. A Code node already saved in a workflow remains blocked while the runner is unavailable.

In the editor, connect Input → Code → Output. The run dialog accepts plain text or a JSON object. For example, enter `{"a":2,"b":3}` and use `result = {"sum": input["a"] + input["b"]}` in Code; the output is `{"sum":5}`. The execution log lets you reopen recent successful and failed runs after refreshing the page.

For a real local runner check without touching saved workflows, run `python -m tests.smoke_code_runtime` from `backend` while Docker Desktop is running. It creates a temporary account and database, executes Input → Code → Output, then cleans up.

The bundled Docker Compose backend does not have access to the host Docker daemon and therefore does not enable Code. Do not mount the Docker socket into the web backend or a user-code container. A multi-user deployment exposed to untrusted users needs a separately secured worker service and operational monitoring; these local-container controls do not constitute a hardened multi-tenant sandbox.

### 子流程预检查

编辑器的“只检查”现在同时读取当前账号可访问的子流程，提前报告循环引用、超过三层嵌套、缺少 Output、内部表达式或节点配置错误。子流程中的 HTTP 写入和模型调用仍按原规则显示提示，并标明子流程路径；不会执行它们、保存画布或创建运行。对不存在和不可访问的流程使用相同错误，不显示其他账号的流程名称。

子流程的实际输入取决于上游结果，预检查不猜测动态字段，也不替代运行时的权限、节点预算、模型额度和输出大小检查。一次检查最多遍历 200 个子流程引用，并缓存同一个子流程的检查结果；重复引用仍按各自路径检查循环与深度。

## License

MIT

运行前检查补齐模型输入、HTTP 请求体和 Output 模板语法检查，复用运行时解析规则；合法 JSON 花括号及尚未生成的上游占位字段保留。属性访问、索引、转换格式及超过 100 KB 的模板提前报告，检查过程不调用模型或发送 HTTP 请求。安全、协议和配置相关 66 项通过。

多个 Code 子流程的预检查共用一次 Docker 状态查询；根流程已检查时复用该次结果，根流程没有 Code 时由首个含 Code 的子流程查询。缓存只在这一次预检查内存在，下一次重新查询；实际 Code 执行仍独立检查并隔离运行。7 项预检查相关测试通过，包括环境状态在两次请求之间由就绪变为不可用、多个子流程分别收到运行器错误、无任何代码执行和原有权限/嵌套/模板检查。
