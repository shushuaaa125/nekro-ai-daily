# AI 前沿速递（NA 插件）

每天把 **AI 厂商官方发布的新模型、能力和升级点** 整理成中文日报；同时抓取 **腾讯研究院 AI速递** 做对照，按证据给置信度。

- 插件键：`shushu.ai_daily`
- 面板：`/plugins/shushu.ai_daily/panel`
- 状态：`GET /plugins/shushu.ai_daily/api/status`
- 最新：`GET /plugins/shushu.ai_daily/api/latest`
- 历史：`GET /plugins/shushu.ai_daily/api/history?limit=14`
- 立即生成：`POST /plugins/shushu.ai_daily/api/run?push=0`（`push=1` 会推送到会话）

## 安装

- **NA 插件市场**：搜索「AI 前沿速递」安装（模块名 `ai_daily`）。
- **手动安装**：把本仓库内容放到 `plugins/packages/ai_daily/`，重启 NA 后在插件管理中启用。
- 需要 NA 2.4.0+，Python 3.11+。

## 发布前脱敏检查

本仓库每次推送到 GitHub 前都必须先通过脱敏扫描：

```bash
python scripts/privacy_check.py
```

检查范围包括 onebot 私聊/群会话 key、`[@id:QQ@]` 提及标记、私网 IP、本机用户目录、独立数字 ID（QQ/群号）、邮箱、常见 token 和 PNG 文本元数据。脚本会扫描 `git ls-files` 中所有已跟踪/未忽略文件；可在仓库根目录放一个不提交的 `.privacy-denylist.txt`（已在 `.gitignore`）补充昵称等本地敏感词。

在本地启用 Git pre-push 钩子（本仓库已配置）：

```bash
git config core.hooksPath .githooks
```

## 信源

### 官方一手来源（自动抓取）

| 来源 | 用途 | 抓取方式 |
|---|---|---|
| OpenAI News | 官方模型/功能更新 | 官方 RSS `https://openai.com/news/rss.xml` |
| Google DeepMind Blog | Gemini/Lyria 等官方发布 | 官方 RSS `https://deepmind.google/blog/rss.xml` |
| Anthropic News | Claude 等官方发布 | 官方新闻页 `https://www.anthropic.com/news` |
| DeepSeek 官方更新日志 | DeepSeek 新模型/API 更新 | 官方 markdown `https://api-docs.deepseek.com/zh-cn/updates.md` |
| 阿里云百炼「模型上架与更新」 | 阿里云/千问/DeepSeek 等模型上架记录 | 官方 markdown `https://help.aliyun.com/zh/model-studio/newly-released-models.md` |
| Microsoft Research Blog | 微软研究院技术发布 | 官方 RSS（可能超时，失败不影响其他源） |
| 月之暗面 Kimi | Kimi 模型/研究博客 | 官方博客 `https://www.kimi.com/blog`（解析 RSC 文章列表） |
| MiniMax | MiniMax 模型发布/研究/新闻 | 官方 sitemap `https://www.minimaxi.com/sitemap.xml`，按水位线/日期抓取 |
| 智谱 AI | GLM 模型与产品上线记录 | 智谱开放文档 `https://docs.bigmodel.cn/cn/update/new-releases.md` |
| 字节跳动 Seed | Seed/Seedance/Seedream 等模型与技术博客 | 官方 sitemap `https://seed.bytedance.com/sitemap.xml`，回读文章真实发布日期 |
| 百度 ERNIE | 文心/ERNIE 模型发布与研究 | `https://ernie.baidu.com/research` 官方列表 |

> 阿里云百炼是**平台官方上架公告**，不是每个模型厂家的官网。来自这里的条目置信度默认“官方一手（平台）”，如果不属于模型厂家自己的官网，会在证据里保留平台名。

### 国内厂商官方公众号/官方渠道（人工查证用）

- **DeepSeek**：唯一官方微信公众号 `DeepSeek`；官方模型更新以 [DeepSeek API 更新日志](https://api-docs.deepseek.com/zh-cn/updates/) 为准。
- **千问**：官方微信公众号 `千问AI平台`（原公众号「阿里云开发者」于 2026-07 更名）；官方博客为 [qwen.ai/blog](https://qwen.ai/blog)。
- **阿里云**：`阿里云` / `阿里云云栖号` 官方账号；其中 `阿里云云栖号` 有周报栏目《一周AI大事件》，不是独立每日速递。
- **腾讯研究院**：公众号 `腾讯研究院` 的「AI速递」是每日行业速递；自动抓取时使用当天文章的公开镜像（x-techcon / 搜狐），附原文链接。
- “AI进化速递”是 **第一财经** 的栏目，不是阿里官方账号；可以补充参考，但不应当当作厂家一手来源。

## 置信度口径

1. **交叉确认 · 高**：同一条模型/技术信息同时出现在厂家官方来源（或阿里云百炼官方上架页）与腾讯研究院 AI速递中。
2. **官方一手 · 高**：只找到厂家官方来源，未在当天的腾讯研究院速递中检索到。仍然是一手来源，但标记为“未交叉”。
3. **仅腾讯研究院 · 中**：只有腾讯研究院速递提到，未找到官方原文。日报会摘录腾讯原文并明确标为二手参考。
4. **未证实 / 观察**：腾讯研究院原文本身说“传闻、尚未确认、预计”的内容，单独列出，不混入已确认条目。

在 **腾讯研究院二手参考** 和 **未证实 / 观察** 中，模型可以挑出真正值得追的条目，加 `attention: true` 和高亮的 **“★ 值得关注 · 仍待核实”** 标记，并给出 `attention_reason`。这个标记只表示推荐关注，不改变它的未证实状态。

程序会从模型返回的引用编号里回查真实抓取到的官方条目；不在证据列表里的链接不会被当成官方来源。模型用于整理文字，**置信度与链接由代码按证据计算**。

## 调度

- 默认每天 **08:30（Asia/Shanghai）** 自动生成；到点之后每 5 分钟检查一次。
- 默认推送形式是 **卡片图片日报**（`PUSH_STYLE: card`，1080px 宽）；长内容会自动拆成多张、每张约 2100-2700px 高，正文与标签字号已放大，英文按单词换行；每张底部都有色标/来源/页码页脚。
- 卡片顶部显示更新时间；置信度四色：绿=交叉确认、蓝=官方一手、金=仅腾讯二手、灰=未证实。也可设为 `text` 或 `both`。
- 卡片按**模型厂家分组**：每个厂家的官方图标 + 名称 + 条数（如 OpenAI 4 条），下面列该厂家的全部相关新闻；周报沿用同一分组，仍保留“本周趋势 / 下周关注”。
- 卡片会写清 交叉确认/官方一手/仅腾讯/未证实 的色块和置信度；面板 `/api/card` 可看最新卡片。
- **事件印章**：日报/周报卡片中，符合「新模型 / 大版本 / 重大能力 / 价格变动」四类的条目会在新闻卡片右上角盖斜向双线印章；模型没把握就留空 `event_type`，不硬贴。
- 默认不主动推送；在 NA 插件配置的 `PUSH_CHAT_KEYS` 里填会话 key，或用群订阅命令加入。
- 推送用 `send_text(..., record=False)`，不会进入会话的 AI 上下文。
- 长日报按段落拆成多条，默认每条不超过 1400 字符。
- 失败不会写“已完成”，并会在 30 分钟后重试；手动面板可以随时重跑。
- 模型整理失败时不会编造：降级为官方来源的标题/摘要/链接索引，并明确标出降级原因。

### 时间口径与去重

- 正常日报从 **上次成功生成时间（`last_success_ts`）到现在** 的滚动窗口取新内容；没有上次成功时间时才用 `LOOKBACK_HOURS`（默认 48 小时）做首次兜底。
- 带具体时刻的 RSS / sitemap 条目按时间戳比较；只有 `YYYY-MM-DD` 的来源按**日历日**放开到当天，再用已报道指纹过滤，避免午后发布但只写到日期的条目被漏掉。
- 已报道条目指纹保存在 `plugin_data/shushu.ai_daily/seen.json`：官方来源用 URL+标题组成的指纹（因为 DeepSeek/智谱等更新页 URL 长期不变），Tencent 参考/未证实条目用标题指纹。已报道的条目不会在后续日报重复出现。
- 腾讯研究院仍然只检索当天文章；搜不到才回退到前 1~2 天。回退文章里的旧条目会被标题指纹过滤，标题略有改写时仍可能偶发重复。
- 日报每天只自动跑一次；08:30 后发布会进入下一次日报，或手动在面板点“立即生成日报”，不会实时刷新。
- **快讯独立检查**：默认每 60 分钟检查一次官方来源新增（`ALERT_ENABLED` / `ALERT_INTERVAL_MINUTES`），23:00–07:00 静默；只发「新模型/大版本/重大能力/价格变动」类高信号快讯，普通更新继续进日报。快讯有独立水位线和去重，不改变日报的 08:30 一次、`last_success_ts` 或 `seen`；同一条可能既出快讯也进下一份完整日报。

## 周报 · 一周 AI 大事件

分栏形式参考阿里云云栖号《一周AI大事件》：**本周趋势 / 01 模型风向标 / 02 科技第一线 / 03 下周关注**。

- 默认每周一 **09:00** 自动生成；无论定时还是手动，都只汇总**上一个完整自然周（周一至周日）**，不会把当天/本周未完成的内容算进去。
- 优先使用上周已核验的日报条目；如果历史不足 3 天，会抓取覆盖该周的官方来源按日期过滤后补全。周报只留 4-5 条重点和本周趋势，下周关注条目尽量带预计日期。
- 和日报一样使用低亮度暗色卡片；周报有独立存储与接口：
  - `/api/weekly/latest` 最新周报
  - `/api/weekly/card` 最新周报卡片
  - `/api/weekly/history?limit=12` 历史周报
  - `POST /api/weekly/run?push=0|1` 立即生成周报
  - `POST /api/weekly/push` 重新推送最新周报
- 周报条目仍带官方来源与置信度，候选编号会回查证据；不把公众号二手转述当官方结论。

## 群订阅

- 支持四条自然语言指令（无需斜杠；兼容空格与中英文括号）：
  - `订阅<群号>AI前沿日报`
  - `订阅<群号>AI前沿周报`
  - `退订<群号>AI前沿日报`
  - `退订<群号>AI前沿周报`
- 日报/周报是分开订阅、分开退订的；退订一个不影响另一个。
- 默认只有高级用户/超级用户可以操作（`SUBSCRIBE_ADMIN_ONLY: true`）；需要放开时在插件配置里关闭。
- 订阅保存在 `subscriptions.json`；推送目标是 `PUSH_CHAT_KEYS`（始终推送的私聊/群）加上对应类型的订阅群。日报和周报分别取自己的订阅集。
- 面板「群订阅」卡片可查看/移除订阅；`GET /api/subscriptions` 可读。
- `POST /api/push?date=YYYY-MM-DD&chat_key=...` 可按日期只发一个会话；`POST /api/weekly/push?chat_key=...` 可定向发周报。

## 配置（NA 插件管理页）

- `ENABLED`：是否启用日报
- `AUTO_GENERATE`：到点自动生成
- `AUTO_PUSH`：生成后是否自动推送到会话
- `PUSH_CHAT_KEYS`：逗号分隔的聊天频道
- `PUSH_HOUR` / `PUSH_MINUTE`：本地时间（默认 08:30）
- `ALERT_ENABLED`：是否启用快讯检查（默认开启）
- `ALERT_INTERVAL_MINUTES`：快讯检查间隔，默认 60 分钟（可设 30–60）
- `ALERT_QUIET_START` / `ALERT_QUIET_END`：快讯静默时段，默认 23:00–07:00
- `LOOKBACK_HOURS`：首次运行/尚无水位线时的初始回看窗口（默认 48 小时）；正常日报使用 `state.last_success_ts` 起算的滚动水位线
- `ENABLE_OFFICIAL` / `ENABLE_TENCENT`：抓官方 / 抓腾讯研究院对照
- `MODEL_GROUP`：整理用模型组，留空使用 NA 当前模型组
- `MAX_OFFICIAL_ENTRIES`、`MAX_TENCENT_CHARS`、`MAX_REPORT_CHARS`、`PUSH_CHUNK_CHARS`：长度限制
- `FETCH_TIMEOUT`：网络请求超时
- `WEEKLY_ENABLED`：是否启用周报（默认开启）
- `WEEKLY_WEEKDAY` / `WEEKLY_HOUR` / `WEEKLY_MINUTE`：周报触发星期/时间（1=周一...7=周日，默认周一 09:00）
- `WEEKLY_AUTO_PUSH`：周报生成后是否自动推送（使用同一个 `PUSH_CHAT_KEYS`）
- `SUBSCRIBE_ADMIN_ONLY`：群订阅命令是否仅限高级/超级用户（默认开启）

## 已知限制

- 微信公众平台没有稳定的官方 RSS；自动流程不直接爬公众号列表，而是抓厂家官网/RSS/官方更新日志，腾讯研究院用当天文章的公开镜像。
- 官方来源只覆盖已列出的源；没有自动发现任意新厂家页面。
- 模型整理有不确定性；报告会将“官方一手/交叉确认/仅腾讯/未证实”分开显示，重要结论请点官方链接确认。
- 日报时间按运行机器的本地时间；当前 NA 主机是 Asia/Shanghai。
