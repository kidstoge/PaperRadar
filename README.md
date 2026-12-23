<img src="static/icon.png" width="96" align="right" alt="PaperRadar 图标">

# PaperRadar

监控关注的人工智能、嵌入式、FPGA 公众号，每日筛出其中分享的**顶会论文**与**开源项目**，自动溯源、下载、摘要，并汇总成日报。

- **Windows 桌面客户端**：独立窗口运行，不是浏览器页面；窗口关闭即退出
- **桌面快捷方式**：`PaperRadar`，指向 `PaperRadar.exe`，带自定义雷达论文图标
- **搜索公众号**：微信读书按名称搜索任意公众号（需扫码登录）＋ 375 个公开 RSS 公众号目录
- **内置 PDF 阅读器**：在摘要/论文列表中点击「右侧阅读 PDF」，论文会在客户端右侧打开
- **每日自动运行**：每天 08:30 生成日报
- **自动下载**：arXiv PDF、GitHub 仓库 ZIP、README、元数据、外部 PDF
- **可选大模型**：接入 **DeepSeek** 或其他 OpenAI 兼容 / Anthropic / Gemini / Ollama 接口
- 18 个公众号已预置（见下），公开 RSS 源可直接抓取

## 快速开始

### 1. 安装与启动

**从源码运行**（需要 Windows 10/11、Python 3.10+，开发环境为 3.12）：

```powershell
git clone https://github.com/kidstoge/PaperRadar.git
cd PaperRadar
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe client.py
```

**使用打包好的客户端**：按「客户端构建说明」生成 `PaperRadar.exe` 后，双击它或桌面快捷方式 **`PaperRadar`** 即可启动。

客户端会打开一个名为“PaperRadar”的原生窗口。它没有地址栏、标签页，也不会启动外部浏览器；关闭窗口即退出客户端。

> 客户端内置了界面文件和默认配置。运行数据（数据库、登录凭证、历史记录、下载的论文）保存在程序所在目录的 `data\`、`library\` 等目录下，方便备份和查看。
> 如果只把 exe 复制到其他文件夹，它会在所在目录自动初始化默认配置后运行。

### 2. 配置 DeepSeek（可选但推荐）

在客户端顶部进入 **API 设置**：

1. 勾选「启用大模型摘要」。
2. 接口协议选择 **OpenAI 兼容接口（DeepSeek / OpenAI / 通义 / 硅基流动等）**。
3. Base URL 填 `https://api.deepseek.com`，模型填 `deepseek-chat`。
4. 粘贴你的 DeepSeek API Key，保存后点击「测试已保存的配置」。

> API Key 只写入本机 `data/api_settings.json`，页面中不回显，也不会发送到除你配置的接口之外的任何地方。  
> **不要**把 API Key 发到聊天窗口里；请直接在客户端内输入。

未配置 API 时，应用使用本地规则分类和抽取式摘要。启用 DeepSeek 后，分类请求只发送标题，摘要请求另外使用正文和资源信息。两者共用每轮调用额度。

也支持下列协议，在 API 设置页中选择即可：

| 协议 | 用途 |
|---|---|
| OpenAI 兼容 | DeepSeek、OpenAI、通义、硅基流动、Moonshot、本地 OpenAI 兼容服务等 |
| Anthropic Messages | Claude |
| Google Gemini | Gemini |
| Ollama 原生 | 本地 Ollama 模型，无需 Key |

如果不想把 Key 保存在文件里，可以在 API 设置页填写 Key 环境变量名（DeepSeek 默认 `DEEPSEEK_API_KEY`），然后在系统里设置该环境变量。也可以把 `.env.example` 复制为 `.env` 并填写，程序会自动加载。要获取更多 GitHub 仓库元数据，可额外设置 `GITHUB_TOKEN`。

### 3. 搜索公众号并添加追踪

在客户端顶部进入 **搜索公众号**：

- **微信读书**：登录后可按名称搜索任意公众号，选择分类后点击「添加追踪」；需要先完成下一节的微信读书扫码。
- **公开 RSS 目录**：内置 375 个公开 RSS 公众号（来自 Wechat2RSS / BestBlogs 公开目录），不需要登录即可搜索和添加。
- 搜索结果会标出「已追踪」，不会重复添加；添加后下一次「立即更新」即可开始追踪。
- 如果两个来源都找不到，可到「订阅源」页面粘贴该公众号任意一篇文章的链接绑定，或手动填写 RSS 地址。

### 在客户端内阅读论文 PDF

论文条目的资源区会显示 **「右侧阅读 PDF」** 按钮（需要本地已下载 PDF）：

- 点击后左栏保留文章摘要/列表，右侧打开 PDF 阅读器，不需要离开当前页面；
- 阅读器支持上一页/下一页、页码直达、缩放、适合宽度和键盘方向键翻页；
- 右上角点击「× 返回主界面」或按 `Esc` 关闭阅读器；再点其他论文的按钮会直接切换右侧 PDF；
- 论文资源中的「本地 PDF」链接也会在右侧阅读器中打开，不会整页跳走；「打开论文」等外部链接仍保留，用于访问 arXiv 等原文页面。

### 4. 接入微信读书并绑定公众号

1. 打开 **微信读书** 页面，点击「生成二维码」。
2. 用手机微信扫码，并在手机上确认登录**微信读书**（不是登录公众号后台，也不需要你自己有公众号）。
3. 登录后回到 **订阅源** 页面。预置的 18 个公众号中，12 个需要微信读书接入；其中 11 个已经预填了公众号 ID，只有 **机器学习和人工智能AI** 还没绑定 ID。
4. 在「订阅源」里给该公众号粘贴任意一篇历史文章链接（微信里打开文章 → 右上角“…”→ 复制链接），点击「识别并绑定」即可。
5. 回到首页点 **立即更新**。留空回看天数时，首次运行或新接入的公众号会自动回看最近 7 天；想在绑定后手动补抓也可以填 `7`。

公开 RSS 源不需要登录，随时可以更新。

> 微信读书接口是非官方接口，存在限频、失效和风控风险。工具已经加入了限速与停止重试：遇到“操作频繁/环境异常”时请等待，不要连续点击更新。工具不做验证码绕过，不使用代理池，也不操作微信客户端 UI。

### 5. 每日自动运行（可选）

注册 Windows 计划任务后，每天 **08:30** 会自动在后台静默抓取并生成日报；如果电脑当时休眠或关机，开机后会补跑。

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1     # 注册/重建任务
powershell -ExecutionPolicy Bypass -File scripts\uninstall_schedule.ps1   # 删除任务
```

任务名为 **`PaperRadar Daily`**，执行的命令等价于：

```text
PaperRadar.exe --run --quiet
```

> 注册前需要先构建好 `PaperRadar.exe`（见「客户端构建说明」）。

- 查看任务：`schtasks /Query /TN "PaperRadar Daily" /V /FO LIST`
- 在客户端里手动更新：首页点击「立即更新」
- 在客户端外手动更新：双击 `更新日报.bat`

每日生成的文件：

- `digests\latest.html` / `latest.md` —— 最新一期日报归档
- `digests\YYYY-MM-DD.html / .md` —— 按日期归档
- `logs\radar.log` —— 后台更新日志
- `logs\client.log` —— 客户端窗口日志

## 当前监控清单（18 个公众号）

方案确定后，竞赛类与技术目标无关的公众号已排除（完整排除记录见 `config\excluded_accounts.yaml`）。

**AI（14 个）**  
机器之心、PaperWeekly、集智俱乐部、AI科技评论、AI TIME 论道、AI4System、3D视觉工坊、深蓝AI、人工智能学社、机器学习和人工智能AI、RLCN强化学习研究、Datawhale、DeepSeek、SuperRadar开源社区

**嵌入式 / 芯片（3 个）**  
嵌入式微处理器、嵌入式专栏、硅基之声

**FPGA（1 个）**  
OpenFPGA

- 公开 RSS 接入（6 个）：机器之心、PaperWeekly、集智俱乐部、AI科技评论、Datawhale、DeepSeek
- 微信读书接入（12 个）：其余公众号（含 SuperRadar开源社区）
- 被排除的：大学生FPGA创新设计竞赛、嵌入式芯片与系统设计竞赛、人民日报、大唐芙蓉园、大众点评、电子课本网、提瓦特小助手、对策府库、多多买菜代收点、爱查分系统、电子工程世界活动汇，以及 ArthurAI、AutoDL算力云、科学数据之美、柳叶方舟、淘个代码、射频硬件前线。

## 抓取与内容处理方式

### 公开 RSS 源

直接读取公开 RSS（Wechat2RSS / BestBlogs 镜像）。RSS 已带文章正文 HTML，因此不需要登录，也不需要访问微信文章页面。工具用 `feedparser` 解析，再用 `BeautifulSoup` 提取正文、链接和摘要。

### 微信读书接入的公众号

1. 使用扫码登录后保存的微信读书凭证（本机 `data/weread_credentials.json`）。
2. 调用微信读书的 `/mp/chapters` 接口读取公众号最近的文章目录，取得标题、摘要、原文链接与原始文章短链。
3. 用浏览器 User-Agent 访问 `mp.weixin.qq.com/s/<短链>`，解析 `#js_content` 正文。
4. 长链或搜狗等入口会触发验证码，所以工具不使用；也不会绕过验证。

**搜索公众号** 时：
- 已登录微信读书：调用 `/store/search`（scope=2）按名称搜索任意公众号，返回 `MP_WXS_<数字>` 账号 ID 后可直接添加追踪。
- 未登录或微信读书搜索不到：仍可搜索本地 `config\public_account_catalog.json` 中的 375 个公开 RSS 公众号。

### 更新进度和中断恢复

首页会先显示本地筛选出的论文、开源项目和拓展阅读，原始链接可以直接打开。微信读书和微信正文请求保留串行限速，RSS 正文单独处理。收集完成后，应用并行执行 AI 分类、摘要和资源处理。最多 3 个资源任务共用请求间隔与下载额度，同一资源只排队一次。首页自动刷新进度，更新结束后导出完整日报。

正常关闭桌面窗口后，已启动的任务会在后台完成。重新打开应用可查看进度。桌面端和定时任务共用运行锁，意外退出后会自动解锁，下次更新优先处理新文章，并补抓之前排队的资源。

### 阅读与筛选

日报分为「推荐的论文」「有用的开源项目」「拓展阅读」。技术解读、教程、产品动态和长文即使没有论文或仓库链接，也可以入选。活动报名、直播预告、招聘等内容仍保留在「本期全部文章」目录中。多篇报道涉及相同资源时，推荐列表优先展示高分文章，也保留带有新论文或新仓库的报道。

在 `config/config.yaml` 中，`digest.max_items` 和 `digest.max_items_per_category` 分别控制每天及每个技术方向的推荐条数。默认值 0 表示不限。每轮抓取仍受新文章分析量、接口可见历史和回看天数限制。

点击「公众号主页」可用微信扫码或复制链接到微信中打开。部分公众号可能需要在原文顶部点击公众号名称进入。主页入口依据微信原文里的账号标识或微信读书绑定信息生成。

**下载上限**：默认每个 PDF/仓库不超过 30/200 MB，每次运行最多下载 20 个资源，超出部分会在下次运行继续补齐；GitHub 未配置 `GITHUB_TOKEN` 时每次运行最多调用 45 次仓库 API，避免触发匿名额度。可在 `config\config.yaml` 调整。

## 项目结构

```text
client.py              桌面客户端入口（pywebview 原生窗口 + 本地 Flask 服务）
radar.py               命令行入口：抓取、解析、生成日报
radar/
  pipeline.py          抓取 → 筛选 → 摘要 → 下载 的主流程与并发调度
  sources.py           公开 RSS / 微信读书文章采集
  weread.py            微信读书扫码登录、凭证刷新与接口封装
  extract.py           论文 / GitHub 仓库链接识别与元数据提取
  llm.py               可插拔大模型客户端（OpenAI 兼容 / Anthropic / Gemini / Ollama）
  digest.py            每日日报的筛选、打分与渲染
  web.py               本地界面路由与接口
  db.py                SQLite 存储（文章、资源、运行记录）
  catalog.py           公开 RSS 公众号搜索目录
  config.py            配置加载与首次运行初始化
  util.py / trace.py / health.py  工具函数、日志追踪、逐源运行状态
templates/  static/    界面模板、样式与脚本、PDF.js 与图标
config/                默认配置与公众号清单（不含密钥）
scripts/               打包 exe、创建快捷方式、注册计划任务、生成图标
tests/                 单元测试（pytest）
docs/                  README 截图
```

## 配置与数据位置

| 路径 | 说明 |
|---|---|
| `PaperRadar.exe` | 桌面客户端与后台抓取入口 |
| `config\config.yaml` | 全局抓取窗口、下载上限、限速等 |
| `config\accounts.yaml` | 当前 18 个公众号、接入方式、权重与标签 |
| `config\excluded_accounts.yaml` | 已识别但不纳入监控的公众号及原因 |
| `config\public_account_catalog.json` | 375 个公开 RSS 公众号搜索目录 |
| `data\radar.db` | 所有已分析文章、资源、运行记录 |
| `data\api_settings.json` | 大模型接口配置与 Key（本机文件，务必不要分享） |
| `data\weread_credentials.json` | 微信读书登录凭证（本机文件，务必不要分享） |
| `library\papers\` | 下载的 arXiv PDF |
| `library\repos\` | GitHub 仓库 ZIP、README、metadata.json |
| `library\projects\` | 外部 PDF 等资源 |
| `library\articles\` | 文章正文 HTML 快照 |
| `digests\` | 每日 Markdown / HTML 日报 |
| `logs\` | 客户端与后台任务日志 |

## 命令行用法

客户端 exe 同时支持后台模式：

```powershell
cd PaperRadar

# 打开桌面客户端窗口
.\PaperRadar.exe

# 后台抓取并生成日报（计划任务使用的方式）
.\PaperRadar.exe --run --quiet

# 指定回看天数
.\PaperRadar.exe --run --days 7

# 只抓取指定公众号（id 见 config\accounts.yaml）
.\PaperRadar.exe --run --only jiqizhixin,paperweekly

# 只解析，不下载 PDF/ZIP
.\PaperRadar.exe --run --no-downloads
```

源码开发时也可以直接运行：

```powershell
.\.venv\Scripts\python.exe client.py
.\.venv\Scripts\python.exe radar.py status
```

## 客户端构建说明

客户端用 PyInstaller 打包，界面运行在自带的 WebView2 原生窗口内，不启动外部浏览器。
PDF 阅读器使用随客户端打包的 PDF.js 3.11.174，无需联网加载阅读器资源。

- 重新构建客户端（需先在项目根目录创建 `.venv` 并安装 `requirements.txt` 中的依赖，其中已包含 `pyinstaller`）：
  ```powershell
  powershell -ExecutionPolicy Bypass -File scripts\build_client.ps1
  ```
- 构建脚本在 `scripts\build_client.ps1`。
- 打包时会把 `templates\`、`static\`、`config\` 一并嵌入 exe；首次在一个新目录运行时，会自动把默认配置复制到 exe 所在目录。
- 运行依赖 Windows 自带的 WebView2 Runtime（当前 Windows 11 已安装）。
- 客户端图标源文件在 `static\icon.ico` / `static\icon.png`，生成脚本在 `scripts\make_icon.py`。

## 注意事项与已知限制

- 微信读书接口、Wechat2RSS 等第三方来源可能随时变更或失效；失效时工具会记录错误，不会反复强求。
- 微信公众号没有开放“关注列表”接口，本工具不会、也不能读取你的聊天记录或通讯录。公众号来源来自你提供的截图/清单、搜索添加或已绑定的公众号链接。
- 微信读书的“搜索任意公众号”和文章抓取共用同一套非官方接口，真实搜索效果需要你扫码登录后验证；扫码失败或被限频时，请稍后再试，不要连续重试。
- 自动下载仅用于个人阅读与归档，请遵守各平台条款与版权要求，不要二次分发下载内容。
- 日报摘要旨在快速筛选，具体数字、结论与贡献请以论文原文、GitHub 仓库和公众号原文为准。
- 客户端内部页面中的公众号原文、论文、GitHub 等外部链接，按系统默认方式打开外部浏览器或客户端新窗口，这是查看原文的正常行为。

## 界面预览

![首页](docs/preview-home.png)

![搜索公众号](docs/preview-discover.png)

![右侧 PDF 阅读器](docs/preview-pdf-split.png)

![日报归档](docs/preview-digest.png)

## 参考与致谢

- 公开公众号 RSS：Wechat2RSS、BestBlogs 公开 RSS 镜像
- 微信读书扫码、文章接口与搜索接口实现思路参考开源项目 [WechRss](https://github.com/johamwon/wechrss)（MIT）以及 weread-omni / weread-cli 的接口文档
- 论文元数据：arXiv API；代码仓库：GitHub API / codeload
- Python 依赖见 `requirements.txt`

## 参与贡献

欢迎提 Issue 和 Pull Request。

- 提交前请先运行测试：`.\.venv\Scripts\python.exe -m pytest`
- 不要提交 `data/`、`library/`、`digests/`、`logs/`、`.env`，以及任何 API Key 或微信读书凭证（`.gitignore` 已默认忽略这些路径）
- 代码、配置或默认公众号清单的较大改动，建议先开 Issue 讨论

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
