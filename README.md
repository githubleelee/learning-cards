# 碎片学习卡

用几分钟空当学一份 PDF 或文本讲义的本机网页工具：大模型把资料整理成知识卡片，学完做一组小练习，错题自动进错题本，大纲用颜色标掌握度。

learning-cards: a local-first web app for micro-learning in short breaks. Turn PDF, txt, or Markdown notes into 3–5 card lessons with practice quizzes, a pressure-free wrong-answer book, and color-coded mastery tracking. Runs on the Python standard library alone in demo mode.

> 代码正在整理，近日上传；目前仓库里先放说明和截图。

<p align="center">
  <img src="docs/screenshots/home.png" width="165" alt="首页">
  <img src="docs/screenshots/card.png" width="165" alt="带公式的讲解卡">
  <img src="docs/screenshots/quiz.png" width="165" alt="检验卡答错解析">
  <img src="docs/screenshots/wrongbook.png" width="165" alt="错题本详情">
  <img src="docs/screenshots/outline.png" width="165" alt="大纲掌握度">
</p>

从左到右依次为：首页、带公式的讲解卡、答错后显示解析的检验卡、错题本详情、用颜色标出掌握度的大纲。

## 怎么用

几十页的 PDF 讲义在手机上字小，读到一半被打断后难接上；看资料、找题练和记错题分散在不同工具里，几分钟空当往往花在切换上。碎片学习卡把这几步收进同一个竖屏网页：

1. **打开即学**：首页点一次“开始学”或“继续”，直接回到上次停下的那张卡，任意时刻退出都会保存进度。
2. **一节 3–5 张卡**：先讲后考，单张讲解卡正文不超过 300 字，整节不超过 1200 字，末尾附本节要点。
3. **成套小练习**：每组 5 道选择题，只从学过的概念出题，优先答错和到了复习间隔的概念，中途退出下次可续做。
4. **错题本**：答错的题自动收进来，可看当时选的答案、正确答案、解析并跳转对应讲解卡；重练时打乱选项顺序，答对后仍保留并标“后来答对过”。
5. **大纲**：列出全部章节和小节，只用颜色区分“未接触 / 学习中 / 已掌握 / 需巩固”，点开任意一节可学习或重看。

界面提供“终端（深色）”和“黑白（浅色）”两套配色，可在设置页切换。

## 设计取舍

- **不显示错题总数、不催促**：页面和接口不返回错题数量，不设打卡、倒计时、待复习提醒或浏览器通知，减少长期学习的心理负担。
- **选择题入库前独立重做校验**：每道题在入库前先打乱选项，再另发一次模型调用，只给题干和选项、不给答案和解析；重做答案与标注不一致就重写，最多重写 2 次，仍不一致则丢弃。
- **掌握度按全部作答记录重算**：数据库只保存原始作答记录，不单独存状态字段。同一概念一天内答对多次只算一次进步，须在两个不同的日子答对且中间未答错才变为“已掌握”；复习间隔按 1、3、7、16、35 天及后续乘 2.2 递进，仅用于小练习抽题排序，不展示给用户。
- **演示模式只用 Python 标准库**：后端不依赖第三方 Python 包，前端由原生 HTML/CSS/JS 编写，无构建步骤、不需要 Node；数学公式由随工程附带的 KaTeX 本地渲染，断网也能运行。

## 快速开始

需要 Python 3.10 或更高版本。演示模式自带 12 节卡片和 66 道选择题（由 deepseek-flash 根据一份 Transformer 课程讲义生成，再经人工核对），不需要安装依赖、不需要联网，也不需要密钥。

```bash
git clone https://github.com/githubleelee/learning-cards.git
cd learning-cards
python app.py --demo
```

启动后用浏览器打开 http://127.0.0.1:8000/ ，按 `Ctrl+C` 停止。演示模式每次启动都从零记录开始，退出不保留学习进度。

端口被占用时可加 `--port` 指定其他端口，例如：

```bash
python app.py --demo --port 8001
```

Windows 下如果提示找不到 `python`，可把命令中的 `python` 换成 `py`。

## 在手机上用

启动时加上 `--lan`，程序会打印同一 Wi-Fi 下手机可打开的网址：

```bash
python app.py --demo --lan
```

- 手机和电脑需要在同一个 Wi-Fi 下；部分公共网络禁止设备互通，可让电脑连手机热点。
- 加上 `--lan` 后页面没有密码，同一 Wi-Fi 下的人都能打开，所有设备共用一份学习记录。
- 为避免他人触发接口扣费，导入资料只允许在运行程序的那台电脑本机操作。

## 导入自己的资料

去掉 `--demo` 即进入日常模式，学习记录和导入的主题保存在 `data/` 目录（可用 `--data` 指定其他目录）：

```bash
python app.py
```

- **配置密钥**：只从环境变量 `DEEPSEEK_API_KEY` 读取，不写入代码或配置文件。未配置密钥时，已有的卡片、小练习和错题本仍可正常使用，仅导入页会提示缺少密钥。
- **安装 PDF 读取依赖**：导入 `txt` 和 `md` 不需要额外依赖；导入 PDF 前先安装 `pypdf`：

  ```bash
  python -m pip install -r requirements.txt
  ```

- **选择页码与模型**：支持带文字的 PDF、txt 和 md，可指定页码范围（单次不超过 100 页）；先生成大纲确认章节，再逐节在后台生成，生完一节即可学。默认模型为 `deepseek-flash`，可通过环境变量 `DEEPSEEK_MODEL` 切换（接口地址可用 `DEEPSEEK_BASE_URL` 覆盖）。导入会调用大模型接口，产生少量费用。

## 自检

仓库自带 13 项自动化检查脚本，使用临时数据，不修改日常学习记录，也不需要密钥和网络：

```bash
python check.py
```

检查涵盖仅标准库启动、断网零外连、演示数据规模、单卡与整节字数上限、随时可断、小练习抽题、错题本、无压力接口约束、掌握度规则（含 720 种乱序写入）、选择题独立重做校验、密钥不外泄、无密钥兜底和响应时间。全部通过时最后一行输出 `ACCEPTED`，退出码为 0。

## 目录结构

```text
learning-cards/
├── app.py            # HTTP 服务、API 路由与命令行入口
├── store.py          # SQLite 学习记录、进度与错题存取
├── mastery.py        # 掌握度重放状态机与小练习抽题规则
├── generate.py       # 提示词、格式检查、选择题独立重做与统计
├── llm.py            # DeepSeek 流式接口调用、重试与用量记录
├── material.py       # PDF / txt / md 文本提取与页码范围解析
├── topics.py         # 主题存盘与网页端后台导入队列
├── formula.py        # LaTeX 公式校验、按显示算字数与转义修复
├── check.py          # 13 项自动化验收脚本
├── pack.py           # 生成精简运行压缩包
├── web/              # 原生前端页面、双配色样式与本地 KaTeX
└── demo/             # 预生成的 Transformer 演示卡片库与配图
```

## 已知限制

- “已掌握”需要在两个不同的日子答对才会出现，初次体验当天看不到该状态。
- 目前为本机运行，出门在外无法使用；手机访问需与电脑在同一 Wi-Fi 下，且 `--lan` 模式没有密码。
- 独立重做只能拦住答案与题干对不上的题，无法检查讲解卡正文或解析细节，重要资料仍需人工核对。
- 导入只支持带文字的 PDF、txt 和 md，不支持扫描版 PDF 和 PPT，也不会自动提取配图。
- 已在 Windows 和 Linux 上测试，尚未在 macOS 上测试。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。数学公式排版使用随仓库附带的 KaTeX（MIT 许可），文件位于 `web/katex/`。
