# BOSS 投递助手

在 BOSS 直聘上按城市、关键词和岗位要求筛选职位，结合简历起草招呼语，审核后发送，并跟踪投递结果和回复。可选用本地模板或接入兼容 OpenAI 的模型服务。

第一次使用建议先体验演示，或在插件里选择**手动审核**。启用授权自动投递后，符合条件的岗位会收到真实消息。

## 选择使用方式

| 方式 | 适用场景 | 快速开始 |
| --- | --- | --- |
| [Chrome / Edge 插件](browser-extension/README.md) | 直接在浏览器里筛选、审核和查看记录 | 下载并解压源码，在扩展管理页开启开发者模式，加载解压后的 `browser-extension` 目录 |
| [Python 工作台](工作台使用说明.md) | 体验模拟投递、在本机保存批次数据和分析结果 | Windows 可双击 `打开工作台.bat`，macOS 可按下方命令启动 |

两种方式可以独立使用，投递记录各自保存。请勿同时操作同一个账号，以免重复联系。插件可手动导入工作台的投递台账。

## 启动 Python 工作台

建议使用 Python 3.12。在项目根目录执行以下命令，保留隐藏的 `.claude` 目录，其中包含工作台依赖的脚本。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m workbench.server --open
```

打开本机工作台后，先在投递页选择「体验演示」。也可以运行 `python replay_workflow.py`，用虚构岗位和临时文件验证采集、筛选、发送预览及台账去重。两种演示都不会联系招聘方。

## 真实投递前

- 默认筛选示例偏向 AI 和后端实习。先修改城市、关键词、公司规模和薪资要求，再核对候选岗位、文案及附图。图片可能包含完整联系方式。
- 开启 AI 会向所选服务商提交生成所需的简历信息和岗位内容。只使用可信服务，勿将密钥写入源码或 `config.json`。
- 请勿公开 `data/`、简历、投递台账、登录信息、Webhook 或含个人信息的日志。提交问题前请先给截图和示例脱敏。
- 本项目与 BOSS 直聘无官方关联。请遵守平台规则，控制发送频率，避免重复打扰。遇到验证或限流请暂停，人工处理。页面变化可能导致识别失效。

## 开发与测试

在已安装 Python 依赖的环境中运行下列命令。插件测试和打包使用 Node.js 22，生成 ZIP 还需要系统提供 `zip`。

```sh
python -m unittest discover -s tests
python replay_workflow.py
npm --prefix browser-extension test
npm --prefix browser-extension run build
```

浏览器交互测试还需安装 Google Chrome、Python 的 `playwright` 包和 Playwright Chromium。缺少可选依赖时相关用例会跳过。插件构建产物位于 `browser-extension/dist/`。

## 许可

项目原创代码采用 [MIT 许可证](LICENSE)。随附的 [PDF.js](browser-extension/vendor/pdfjs/LICENSE) 和 [Adobe CMaps](browser-extension/vendor/pdfjs/cmaps/LICENSE) 保留各自的许可声明。
