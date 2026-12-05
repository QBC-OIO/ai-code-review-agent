# AI Coding Agent 多轮代码评审与验证平台

面向 AI 生成代码和项目补丁的本地评审工具。上传项目后，评审 Agent 会分批检查代码，输出带文件路径、行号、依据和建议测试的意见。开发 Agent 可逐条接受或反驳，提交修订后再进入独立复评。

## 可以做什么

- **整项目评审**：导入 Python 项目、文件夹或 ZIP，也可以贴入 Git diff。补充描述可留空，平台会按默认规则检查逻辑、边界条件、跨文件调用和回归风险。
- **多轮复评**：使用内置开发 Agent，或上传外部开发 AI 的回复文档与修订。支持只提交回复文档，并在页面上折叠各轮结果、单独下载 HTML 报告。
- **带出处的 RAG**：按代码结构切片，使用关键词召回，可配置 PostgreSQL 与 pgvector 对候选重排。命中项带文件路径和行号，报错经验库支持人工编辑与核验。
- **分层验证**：补丁在临时副本上检查。Python 语法检查、Docker 中的 pytest、SWE-bench 官方评测各自提供不同层次的证据。现有测试通过只代表已执行的用例通过。

## 快速启动

准备 Python 3.11 或更高版本和 Git，在仓库根目录执行：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8090
```

打开浏览器访问 `http://127.0.0.1:8090/`。这个启动方式默认使用 SQLite。先选择页面的内置分页或重试示例，加载预置补丁并对比测试结果。这条流程可以在未配置模型的情况下体验。软件面向本机开发演示，服务只监听回环地址。

### 配置模型与向量检索

在启动 Uvicorn 的同一个终端设置以下环境变量。请换成你有权调用的服务地址和模型 ID。API Key 输入时不回显。

```bash
export LLM_BASE_URL='https://dashscope.aliyuncs.com/compatible-mode/v1'
export LLM_MODEL='qwen4-max'
printf 'API Key: '
read -rs LLM_API_KEY
printf '\n'
export LLM_API_KEY
```

重启服务后，状态区会显示模型是否已配置。也可通过 `AICODING_REVIEW_MODEL` 和 `AICODING_DEVELOPER_MODEL` 分别覆盖两个角色的模型 ID。使用远程模型时，相关代码片段与提示会发送给配置的服务商，演示请用可共享的代码与日志。

PostgreSQL 模式可用 `./scripts/start_local.sh` 启动。macOS 可通过 `AICODING_PG_BIN` 指向 PostgreSQL 的工具目录。向量检索还需安装 PostgreSQL 的 `vector` 扩展，模型服务需要支持 256 维的 `/embeddings` 请求。默认向量模型是 `text-embedding-v4`。向量服务不可用时会回退到关键词检索。

### 容器验证与真实仓库评测

Docker 运行后，在仓库根目录执行 `./scripts/start_docker.sh`，构建上传项目的 pytest 测试镜像。上传项目应包含现有测试，例如 `tests/test_*.py`。可先用 `.venv/bin/python -m scripts.smoke_docker` 检查本机容器验证链路。

真实仓库评测是可选功能。安装 `requirements-benchmark.txt` 中的依赖后，可在页面选择 SWE-bench Verified 目录中的任务，查看普通 Agent 与 RAG 辅助方式的运行记录。官方评测依赖任务镜像，首次运行可能需要下载镜像。任务目录是可选任务清单，具体结果以每次的官方评测为准。

## 推荐演示顺序

1. 导入一个可共享的小型 Python 项目，例如本仓库的 `fixtures/pagination/`。
2. 点「运行整项目评审」，按报告中的路径和行号核对意见。
3. 让开发 Agent 回应，或上传外部开发 AI 的逐条回复。只有回复文档时也可复评，报告会记录代码是否改过。
4. 打开各轮记录，对照意见、回应与测试证据，下载单轮或全部 HTML 报告。

## 代码结构

- `frontend/` 使用原生 HTML、CSS 和 JavaScript，展示评审、Diff、进度和历史。
- `app/main.py` 提供 FastAPI 路由，`app/review.py` 管理评审状态。
- `app/model.py` 调用兼容的模型服务，`app/retrieval.py` 与 `app/knowledge.py` 分别管理代码检索与报错经验。
- `app/evaluation.py` 处理容器测试，`app/benchmark.py` 管理真实仓库评测。
- `fixtures/`、`solutions/` 与 `tests/` 提供内置示例、参考补丁和项目测试。

运行项目测试：

```bash
.venv/bin/python -m pytest -q
```
