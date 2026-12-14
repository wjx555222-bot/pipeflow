# 阶段一维修说明（2026-09-20）

本轮范围是构建、启动和安全边界。前后端完整契约、工作流/RAG核心结果正确性仍按后续阶段维修，当前并不代表完整业务已经验收。

## 环境与启动

- 使用 Python 3.12 和 Node 24；后端核心依赖由 `constraints-core.txt` 约束，前端使用提交的 `package-lock.json` 和 `npm ci`。核心约束不是所有可选模型依赖的完整锁文件。
- 在 backend 中复制 `.env.example` 为 `.env`，保留已有有效配置。为每个项目配置不同的随机 SECRET_KEY（至少32字符）；生成命令：`python -c "import secrets; print(secrets.token_urlsafe(48))"`。不要把生成值提交进仓库。
- 空密钥、已知示例密钥会阻止启动。更新密钥会使原登录令牌失效，需要重新登录。
- 后端：`pip install -r requirements.txt`，然后 `uvicorn app.main:app --host 127.0.0.1 --port 8000`。
- 前端：`npm ci`，然后 `npm run dev`；构建：`npm run build`。本机同时启动三套服务时按下方端口配置 `API_PROXY_TARGET`，或使用各项目的 Compose。
- Compose 从 `backend/.env` 读取配置；端口只绑定本机。当前 frontend 是开发服务器，不是正式生产发布方案。
- 当前工作区的全局 Python 存在标准库加载问题，本轮使用隔离 Python 环境验证；启动本机项目时请选择正常的 Python 3.12 安装或虚拟环境。

## 验证方法

在 backend 执行 `python -m unittest tests.test_security -v`。测试自动使用临时数据库、独立密钥和模拟网络，不修改现有业务数据库，不调用真实模型。

验证包括：空库启动、未认证访问、伪造令牌、停用账号、资源归属、项目特有的安全修复。HTTP 安全验证使用模拟 DNS/传输层；真实模型、向量模型下载、容器运行不在本轮已通过的验证范围。

## PipeFlow 变更

- 已修复前端 TypeScript 构建错误，并正确应用画布节点/边变化。
- 补上邮箱校验依赖；停用用户的登录与已有令牌访问均被拒绝。
- 代码节点暂时禁止执行，画布入口标记不可用；Branch 和 Calculator 不再使用 Python eval，只接受有限表达式。表达式不支持函数调用、属性访问、幂运算；字典可用 `input['score']` 访问。
- HTTP 节点只访问公网 HTTP(S) 的80/443端口。DNS结果全部检查后固定连接到已检查IP，保留原Host/TLS主机名；禁用重定向与环境代理，设置超时和1MiB响应上限。
- 发布 API 改为使用所有者的 Bearer 登录令牌；其他用户和匿名调用不能执行。没有增加共享发布或独立API Key管理功能。
- WebSocket `/api/workflows/ws/{run_id}` 使用原始UUID；连接后5秒内首帧发送 `{"token":"登录令牌"}`，通过身份与运行归属校验后才能订阅。连接期间定期重新校验。
- 每个进程最多4个工作流并发、每用户最多2个并发/每分钟10次启动；单次300秒、最多100节点/400边、输入约100KB。配额为进程内机制，当前仅支持单后端进程；多进程部署前需要共享限流。
- 执行异常会落为failed，不再一直pending；图解析、分支调度、并行事务、版本回滚等仍待第三阶段。
- 补齐Dockerfile，移除引用不存在worker的Compose服务。当前运行方式仍为进程内任务，没有宣称支持Celery分布式执行。

Compose端口：前端5173，后端8000。本机代理默认8000。

原README中的功能列表部分领先于实际实现，以本说明及检查报告中的限制为准。本轮保留检查前已存在的README修改。
