# BOSS 投递助手

[商用须事先书面授权](LICENSE)
[![Chrome / Edge](https://img.shields.io/badge/Chrome%20%2F%20Edge-Manifest%20V3-16835d)](browser-extension/manifest.json)
[![Python](https://img.shields.io/badge/Python-3.12-3776ab)](requirements.txt)

按城市和关键词搜索 BOSS 直聘岗位，读完职位描述（JD）再筛选，用简历里的真实经历起草招呼语。你可以逐条修改、确认发送，再按城市、薪资或文案查看回复情况。

**Chrome / Edge 插件 v0.3.0**　**[下载完整版 ZIP](https://github.com/hust-changge/boss-apply-agent-oss/releases/download/v0.3.0/boss-helper-full-0.3.0.zip) · [下载免费版 ZIP](https://github.com/hust-changge/boss-apply-agent-oss/releases/download/v0.3.0/boss-helper-free-0.3.0.zip) · [查看发布说明](https://github.com/hust-changge/boss-apply-agent-oss/releases/tag/v0.3.0)**

两个版本都可免费下载，选一个即可。完整版可自备 API Key 启用 AI，免费版只用本地模板。解压后按下方步骤加载，无需安装 Python。

**[下载源码 ZIP](https://github.com/hust-changge/boss-apply-agent-oss/archive/refs/heads/main.zip) · [安装插件](#安装浏览器插件) · [体验工作台](#启动-python-工作台) · [常见问题](#常见问题) · [反馈问题](https://github.com/hust-changge/boss-apply-agent-oss/issues)**

![Python 工作台演示，展示四个虚构岗位的筛选进度、投递方式和本轮设置](docs/workbench.png)

> **想先试用？** 打开 Python 工作台，点右上角「体验演示」。演示使用虚构岗位和本地模板，无需登录 BOSS 或填写 API Key，也不会联系招聘方。上图来自演示模式。

## 选哪种方式

|  | 浏览器插件 | Python 工作台 |
| --- | --- | --- |
| 适合谁 | 想直接在 Chrome 或 Edge 里使用 | 想先离线演练，或在本机管理投递批次 |
| 安装 | 下载插件 ZIP，解压后加载 | 安装 Python 和依赖，启动本机服务 |
| 浏览器 | Chrome 116+ 或支持 Manifest V3 的 Edge | Windows 使用 Chrome / Edge，macOS 默认使用 Safari |
| 读岗位详情 | 每次读取一个岗位 | Chrome / Edge 自动模式可设置并发读取，逐条发送 |
| 简历与文案 | 本地模板、自定义模板轮换、可选 AI | 本地模板、可选 AI 提取档案和试写招呼语 |
| 记录位置 | 当前浏览器的扩展存储 | 本机 `data/` 目录和投递台账 |
| 详细说明 | [插件使用指南](browser-extension/README.md) | [工作台使用指南](工作台使用说明.md) |

**选一种即可。** 两端的发送记录不会自动同步。由工作台切换到插件时，可在「投递记录」粘贴导入 `投递台账.md`，帮助识别已联系的公司和岗位。请避免两端同时操作同一账号。

## 安装浏览器插件

1. 下载上方的完整版或免费版 ZIP，解压到固定文件夹。建议每个版本使用单独的目录。
2. 在地址栏输入 `chrome://extensions` 或 `edge://extensions`，开启「开发者模式」。
3. 点「加载已解压的扩展程序」，选择解压后**直接包含 `manifest.json` 的文件夹**。如果下载的是整个项目源码，请选其中的 [`browser-extension/`](browser-extension/) 目录。
4. 点工具栏上的插件图标，选择「打开 BOSS 窗口」，在新窗口手动登录。
5. 在「设置」导入文字版 PDF、TXT、Markdown 或粘贴简历正文，填写关键词和城市。首次使用建议点「从 BOSS 同步筛选项」，再保存设置。

直接加载源码使用完整版，可以关闭 AI，只用本地模板。更新时先暂停任务，覆盖原目录中的源码，再到扩展管理页刷新插件，方便保留本机记录。

## 启动 Python 工作台

建议使用 Python 3.12。下载并完整解压仓库，保留隐藏目录 [`.claude/skills/boss-zhipin-apply/scripts/`](.claude/skills/boss-zhipin-apply/scripts)，工作台会直接调用其中的 Python 和 AppleScript 脚本，无需安装 Claude。

**Windows** 安装 Python 并确认终端可以运行 `python --version`，然后双击 [打开工作台.bat](打开工作台.bat)。脚本会检查并安装缺少的依赖。使用期间请保留终端窗口。

**macOS** 在项目根目录执行以下命令。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m workbench.server --open
```

下次启动只需执行最后的激活和启动命令。工作台默认打开 `http://127.0.0.1:8765/`，端口占用时会尝试 8766、8767。以终端显示的地址为准。

- **体验演示**　点右上角「体验演示」，勾选虚构岗位，点「核对已选岗位的招呼语」，修改文案后生成预览。完成后点「退出演示」。
- **命令行演练**　在已激活的环境中运行 `python replay_workflow.py`。脚本使用临时目录验证采集、筛选、发送预览和重复记账，成功时输出「离线流程复现通过」。
- **连接真实账号**　在「统一设置」检查登录。使用 Safari 时需先打开一个窗口，按工作台提示在「开发」菜单允许 Apple 事件中的 JavaScript。仅在信任本机脚本时开启这项权限。

## 第一次投递

建议先选 **1 个城市、1 个关键词、手动审核**，暂时关闭附图。先看筛选结果，再决定是否增加范围。

| 步骤 | 该检查什么 |
| --- | --- |
| 选岗位 | 例如搜索「Python 后端实习」，确认城市、招聘类型、公司规模和薪资符合预期。 |
| 读 JD | 展开岗位详情，核对毕业年份、每周出勤天数、实习时长和技术要求。留意没有写明的条件。 |
| 写招呼语 | 对照简历核对技能、项目和数字，删掉没有依据的描述。使用模板也可以逐条编辑。 |
| 确认发送 | 复核招聘公司、岗位、文案和附图。插件点「确认发送所选」，工作台先生成发送预览，再确认发送。 |
| 查结果 | 在「投递记录」或「结果分析」查看已发送、跳过和待核验的岗位。待核验时先查原会话，避免重复发送。 |

![使用虚构简历和两条示例岗位生成招呼语，可在发送预览前分别修改](docs/review.png)

> **授权自动投递会真实发送消息。** 通过筛选的岗位将按本轮设置逐条联系。插件默认间隔 30–90 秒，每天默认最多 60 条。Python 工作台默认没有额外发送间隔，请在启动前检查投递策略。关闭面板或标签页不能代替暂停，已发消息无法通过本项目撤回。

### 调整筛选条件

项目自带的示例偏向 **AI 应用和后端实习**，包含日薪下限 200 元、公司规模下限 500 人等条件。如果你想找小团队、其他岗位方向或校招机会，仅修改搜索关键词可能仍会漏掉岗位。

- **搜不到岗位**　先检查城市、搜索模式和 BOSS 网页筛选项。用更宽泛的关键词试搜，再逐项加回限制。
- **有搜索结果，初筛后为零**　检查标题包含词和排除词。例如示例规则会排除部分纯前端岗位。工作台的规则在 [config.json](config.json)，插件有独立的 [默认配置](browser-extension/lib/defaults.js)。
- **读完 JD 后为零**　查看剔除原因，逐项检查招聘类型、公司规模、薪资和出勤要求。有历史记录时，也要检查公司去重和排除名单。

### 选择文案来源

两端都支持本地模板。插件还可以轮换自定义模板，按模板比较回复率。下面是一条可直接粘贴的插件模板。

```text
您好，看到{公司}在招{岗位}，我有{匹配技能}相关经历，希望进一步了解团队的工作内容，期待您的回复。
```

`{匹配技能}` 取自简历与岗位要求的交集。没有匹配技能时，这条模板会被跳过。可以再准备一条只含 `{公司}` 和 `{岗位}` 的模板。

如需 AI，在设置中填写受信任的服务地址、模型名称和 API Key。工作台支持 Chat Completions 和 Responses，可先用「测试连接」和「试写招呼语」检查效果。开启 AI 后，接口失败会暂停或中断生成，避免在不知情时切换到其他文案。

### 查看回复和跟进

插件的「投递记录」支持按时间、城市、薪资和模板查看结果。**回复率 = 收到回复的岗位数 ÷ 确认发出的岗位数**。同一岗位多条回复只计一次，待核验和历史导入记录不参与计算。

打开 BOSS 消息页的目标会话，确保完整招呼语和后续消息都已加载，再点「立即检查」。自动识别仅检查已打开页面中显示的会话，不会逐个打开聊天或代你回复。图片回复、内容未加载和同名公司都可能造成漏记，可手动标记。插件的「待跟进」可查看发出满 24 小时仍未记录回复的岗位。

## 数据与隐私

| 操作 | 数据会去哪里 |
| --- | --- |
| 保存简历和设置 | 插件写入浏览器扩展存储。工作台将简历、档案和偏好写入 `data/`，密钥及企业微信地址保存在 `secrets.local.json`。这些本地文件未加密。 |
| 启用 AI | 模型服务商会收到生成所需的简历信息和岗位内容，调用可能产生费用。请自行移除敏感信息。 |
| 勾选图片简历 | 文字确认后会尝试将图片发给招聘方。图片可能包含电话、邮箱和照片，请先预览。 |
| 启用企业微信通知 | 任务状态和汇总信息会发往所配置的群机器人。请妥善保管 Webhook。 |
| 导出或分享 | CSV、台账及日志可能包含公司、岗位链接和招呼语。删除本地简历不会清除历史投递记录。 |

请勿直接分享工作目录、浏览器配置、密钥或真实简历。提交 Issue 前请检查截图和日志。项目与 BOSS 直聘无官方关联，请遵守平台规则和沟通限制，尊重招聘方意愿。

## 常见问题

<details>
<summary>PDF 导入后为空或出现乱码怎么办？</summary>

插件适合文字版 PDF。扫描件可以先做文字识别，或直接粘贴校对后的正文。Windows 工作台会在部分解析失败的情况下尝试本机 OCR。请重点检查日期、数字和技术名词。

</details>

<details>
<summary>任务遇到验证、登录失效或额度用完怎么办？</summary>

保持任务暂停，在原浏览器窗口手动完成验证或登录。工作台可点「重新检查页面」，这一步不会恢复发送。额度用完请等待平台恢复。继续自动任务前先核对剩余名额和待核验记录。

</details>

<details>
<summary>为什么显示「待核验」？可以直接重发吗？</summary>

程序没有从页面确认发送结果，消息可能已经送达。请先打开对应会话核对文字和图片。若文字已确认、图片待核验，只需核对图片，避免重复发送整条消息。

</details>

<details>
<summary>修改了 config.json，为什么插件设置没有变化？</summary>

插件使用独立的默认配置和浏览器里已保存的设置。Python 工作台也会读取已保存的 `data/workbench-settings.json`。请优先在当前使用的界面修改偏好，并在下一轮启动前复核。

</details>

## 开发与测试

| 路径 | 内容 |
| --- | --- |
| [browser-extension/](browser-extension/) | Manifest V3 插件、后台任务、页面交互和统计 |
| [workbench/](workbench/) | Python 本机服务、工作台界面、简历解析与投递流程 |
| [scripts/](.claude/skills/boss-zhipin-apply/scripts/) | 浏览器操作、岗位采集、规则筛选、发送核验和台账 |
| [tests/](tests/) · [插件测试](browser-extension/tests/) | Python 单元测试、浏览器交互测试和 JavaScript 测试 |
| [replay_workflow.py](replay_workflow.py) | 使用模拟浏览器和虚构岗位的离线演练 |

在项目根目录、已安装依赖的 Python 环境中运行。插件测试和构建可使用 Node.js 22，生成 ZIP 还需要系统提供 `zip`。

```sh
python -m unittest discover -s tests
python replay_workflow.py
npm --prefix browser-extension test
npm --prefix browser-extension run build
```

浏览器交互测试需要 Google Chrome。可选安装以下依赖后重新运行 Python 测试，覆盖工作台和扩展交互。

```sh
python -m pip install playwright
python -m playwright install chromium
```

构建产物在 `browser-extension/dist/`。其中 `free/` 仅使用本地模板，`full/` 支持可选 AI。两者都可以直接加载为已解压的扩展程序。

欢迎提交 [Issue](https://github.com/hust-changge/boss-apply-agent-oss/issues) 或 Pull Request。报告问题时请注明使用方式、系统和浏览器版本、复现步骤、预期结果及实际表现，尽量提供虚构样例。

## 许可

**未经 [@hust-changge](https://github.com/hust-changge) 事先书面授权，禁止将本人享有著作权的原创代码及修改用于商业目的**，包括销售、收费服务、集成到商业产品及企业内部经营使用。第三方代码沿用各自的许可，已按其他许可授予的权利不受影响。非商业使用、修改与分发须遵守[完整许可](LICENSE)。随附的 [PDF.js](browser-extension/vendor/pdfjs/LICENSE) 和 [Adobe CMaps](browser-extension/vendor/pdfjs/cmaps/LICENSE) 保留各自的许可声明。

**No Claude** 适用于上述原创内容。[许可第 2 条](LICENSE)排除 Anthropic、其关联方、代表其行事的人员及为其利益运行的 Claude、Claude Code 等系统。商业授权不豁免该限制。
