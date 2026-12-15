# BankScanExtractor

本地银行扫描流水识别与人工核对工具。读取 `pdf.env` 指定目录，通过本机视觉模型识别，保存为 JSONL；浏览器提供识别任务、原页对照、字段修改、转账关联和处理记录。

## 安装与启动

需要 Python 3.12 或更高版本。Windows、macOS、Linux 应分别创建本地虚拟环境，不同步环境目录。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item common.env.example common.env
Copy-Item pdf.env.example pdf.env
.venv\Scripts\python.exe main.py
```

已经有本地环境配置时，保留已有 `common.env` 和 `pdf.env`，不要覆盖。

macOS / Linux 使用 `.venv/bin/python`。程序在 HTTP 服务就绪后打开页面。Windows 优先新建 Edge / Chrome 窗口，定位到主显示器工作区并最大化；失败则回退默认浏览器。配置端口被占用时自动分配空闲端口，实际 URL 写入控制台与 `logs/`。

```powershell
# 后台页面服务，不自动打开浏览器
.venv\Scripts\python.exe main.py --no-browser --port 8765
# 仅运行批处理；没有 CLI 子命令分发
.venv\Scripts\python.exe flows/scan.py
```

`bank-scan-extractor.py` 为初始文件名的兼容入口，启动相同工作台。关闭浏览器不会关闭服务；通过页面左下角“关闭工作台服务”或终端 Ctrl+C 退出。只停止本程序启动的 AI 子进程，不停止预先存在的服务。

## 输入与配置

- `common.env`：通用配置、CloudStation 平台根目录、本地 AI 的地址、模型、视觉投影、启动路径、超时与日志位置。
- `pdf.env`：`TARGET_PDF_PATH` 指定输入目录。
- `config.yaml`：页面端口、输出目录、识别分辨率、最大输出长度、重试次数和转账日期窗口。
- 优先级：进程环境变量高于本地 env 文件；YAML 提供默认值，支持 `${VAR:-default}`。相对路径相对于项目根目录。
- `CLOUDSTATION_ROOT` 优先于 `CLOUDSTATION_ROOT_WINDOWS`、`CLOUDSTATION_ROOT_MACOS`、`CLOUDSTATION_ROOT_LINUX`，自动选择当前平台并展开 `~`。

只读取目标目录这一层，文件名必须完整符合：

```text
202x-xx-xx_被告发来银行流水_xx银行.pdf
```

`202x` 表示 2020–2029 年，月份和日期必须有效。汇总文件、后缀附加文字、副本命名、子目录不会进入识别。文件内容 SHA-256 是持久标识；重命名后内容相同仍会跳过。相同文件仅在成功处理全部页面后跳过；失败、取消或中断会从未完成页恢复。不同 PDF 的相似流水保留，不自动删行。

本地 AI 使用 OpenAI 兼容 `/v1/models`、`/v1/chat/completions` 接口，要求支持图片和 JSON 输出。`LLAMACPP_AUTOSTART=true` 时可根据 `common.env` 启动 llama.cpp，启动参数包含视觉投影和 32768 上下文。已运行的服务会优先复用。仅允许回环 HTTP AI 地址；原件不发送到外部模型。

图片推理显式关闭 prompt 缓存，并在图片前添加每次不同的任务标识，避免某些本地服务在不同扫描页之间错误复用视觉上下文。识别流水线升级后，未人工修改的旧页会重新识别，原结果完整归档；已有人工修改、核对、排除或补录的页面予以保留。

默认单次推理超时 180 秒。长页推理超时可提高 `LLAMACPP_TIMEOUT_SEC`；输出截断可调整 `config.yaml` 的 `max_tokens`，同时确保服务上下文足够。失败页会留存错误信息并允许重试，其他页继续处理。

## 核对与转账

首次识别的流水全部为“待核对”。打开流水的“核对”，左侧查看原页并可缩放、旋转及切换页码，右侧修改字段；旋转只作用于预览，不改写 PDF。“保存修改”保留待核对状态，“保存并标记已核对”校验关键字段后更新状态。原始识别内容与修订前后值会留存。另一个窗口修改过同一条记录时会阻止覆盖，需刷新后重新打开。

原页窗口可选择本页流水、手工补录漏识别条目，以及排除或恢复误识别条目。排除记录仍保存在权威数据库与修订历史中，不参与有效流水导出或转账关联。手工补录需在本页识别完成后进行，避免与正在进行的页提交冲突。

姓名、账号、卡号和对方账号以完整字符串保存，保留前导零。银行主体优先使用扫描页内明确识别的银行名，并归一化常见全称；页内只有支行名或缺失主体时暂采用文件名并提示核对。一份 PDF 可混有不同银行页面，页内银行与文件名不同时保留页内银行并提示，不用文件名覆盖。扫描识别原文另存。账户键为 `[银行名称, 完整户名, 完整账号]` 的 JSON 字符串。卡号与表格中的银行账号分别保存；转账匹配可以使用两者作为账号证据。金额为两位小数字符串，以 Decimal 运算；方向未明确时 `signed_amount` 保持空白，不因正数猜测收入。

转账关联要求金额、币种一致，日期相差不超过 `transfer_days`（默认 1 天），且至少一侧对方账号与另一笔本方完整账号/卡号吻合。明确账号冲突时不生成关联。双方账号互证、候选唯一时显示“自动匹配”，其余显示“待确认”；可人工确认或排除。修改流水后重算关联，原确认仅在双方记录版本未变化时有效。无账号证据时不会仅凭姓名或金额关联。第一版不做收支分类或财务统计。

AI 的完整性和输出结构会校验；声明行数与条目数不一致时，保留可核对条目并对整页及每条流水标记数量警告，不自动删行或补造条目。这些校验不能证明扫描识别没有漏行或错字；应逐页对照原件，尤其检查账号、金额和盖章遮挡处。模型声明为空白/封面的页面也可从文件列表查看原页。失败输出同样在页记录中保留，便于核对与重试；重试优先尝试解析缓存的原始输出。

## 本地数据

默认写入 `output/`，所有文件均为 UTF-8 JSONL，每行一个 JSON 对象：

| 文件 | 内容 |
| --- | --- |
| `state.jsonl` | 权威数据库，文件、页、流水、修订与关联决定的原子快照 |
| `transactions.jsonl` | 归一化流水，包含完整账号、来源 PDF/页码/行号、原始识别和核对状态 |
| `processing.jsonl` | 文件 SHA-256、处理状态、页数及完成进度 |
| `pages.jsonl` | 页面结果、AI 原文、失败信息 |
| `transfer_links.jsonl` | 转账关联与证据 |
| `corrections.jsonl` | 人工修订的前后值与版本 |
| `events.jsonl` | 扫描、跳过重复文件、取消与完成记录 |
| `recognition_history.jsonl` | 识别流水线升级前的页面及流水完整归档 |

`state.jsonl` 以临时文件写入、flush/fsync 后原子替换，页面结果与该页流水在同一快照提交。Windows 云盘或杀毒软件短暂占用文件时有限重试；导出被持续占用会显示提示，数据库保留成功提交的内容，导出在下载或启动时重建。不要在运行时手动修改这些文件；备份应在退出程序后复制整个输出目录。损坏的权威数据库会明确报错，不跳过坏行继续覆盖。进程锁防止本机多个实例同时写同一目录；不要在两台同步电脑上同时运行。

操作台仅绑定 `127.0.0.1`，校验 Host、Origin 和页面令牌；原页访问只接受已筛选且内容 hash 仍匹配的 PDF 标识。无需云服务或外部前端资源。源 PDF 始终只读。

## 代码与验证

采用基础模块 `flows/modules/`、工作流 `flows/workflows/`、独立入口 `flows/scan.py` 与工作台 `flows/gui/`。共享日志配置位于根目录 `logging_config.py`，输出到 `logs/`，单文件 10 MB，保留 5 份。

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.venv\Scripts\python.exe -m compileall -q main.py flows logging_config.py
.venv\Scripts\python.exe -m flake8 main.py bank-scan-extractor.py flows tests logging_config.py
# 首次浏览器测试安装 Chromium
.venv\Scripts\python.exe -m playwright install chromium
$env:RUN_BROWSER_TESTS='1'
.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
```

自动化测试使用临时目录、合成 PDF 与模拟 AI，不调用真实模型、不修改真实业务数据。浏览器测试默认跳过，设置 `RUN_BROWSER_TESTS=1` 后验证原页、编辑、筛选、关联及移动布局。

## Git 同步

按项目要求，`docs/` 不入库。`common.env`、`pdf.env`、所有 PDF、JSONL、`output/`、`logs/`、`tmp/` 和虚拟环境也不入库；仅提交脱敏的 `.example` 配置。处理结果和修订记录需要自行本地备份。

```powershell
git status -sb
git diff --check
git push origin main
```
