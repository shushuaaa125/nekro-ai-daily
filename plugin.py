"""AI 前沿速递 - 插件定义与配置。"""

from __future__ import annotations

from typing import Literal

from nekro_agent.api.plugin import ConfigBase, NekroPlugin
from pydantic import Field

plugin = NekroPlugin(
    name="AI 前沿速递",
    module_name="ai_daily",
    description=(
        "每日抓取 AI 厂商官方新模型/技术动态，对照腾讯研究院 AI 速递，"
        "输出带来源与置信度的中文日报。"
    ),
    version="1.2.1",
    author="shushu",
    url="",
    webui_path="/panel",
)


@plugin.mount_config()
class AIDailyConfig(ConfigBase):
    """AI 前沿速递配置。"""

    ENABLED: bool = Field(
        default=True,
        title="启用日报",
        description="关闭后不自动生成，但已有历史仍可查看。",
    )
    AUTO_GENERATE: bool = Field(
        default=True,
        title="自动生成日报",
        description="到点后自动抓取并生成；失败会按冷却时间重试。",
    )
    AUTO_PUSH: bool = Field(
        default=True,
        title="生成后推送到会话",
        description="自动生成成功后，按推送形式发送到固定目标和日报订阅会话，不记录到 AI 上下文。",
    )
    PUSH_STYLE: Literal["card", "text", "both"] = Field(
        default="card",
        title="推送形式",
        description="card=卡片图片日报（推荐）；text=原来的纯文字日报；both=卡片 + 文字。",
    )
    PUSH_CHAT_KEYS: str = Field(
        default="",
        title="推送会话",
        description="固定接收会话的 chat_key，多个目标用逗号分隔。另可用“订阅<群号>AI前沿日报”或“订阅<群号>AI前沿周报”分别订阅。",
    )
    SUBSCRIBE_ADMIN_ONLY: bool = Field(
        default=True,
        title="群订阅仅限高级用户",
        description="开启时只有高级用户/超级用户可以执行订阅、退订；关闭后群内所有用户都可以。",
    )
    PUSH_HOUR: int = Field(
        default=8,
        title="日报时间（时）",
        description="Asia/Shanghai 本地时间，0-23。",
        ge=0,
        le=23,
    )
    PUSH_MINUTE: int = Field(
        default=30,
        title="日报时间（分）",
        description="0-59。",
        ge=0,
        le=59,
    )
    ALERT_ENABLED: bool = Field(
        default=True,
        title="启用突发快讯检查",
        description="独立扫描官方来源，筛选模型发布、能力更新、价格调整等重要事件；不影响日报进度，不调用 Tavily。",
    )
    ALERT_INTERVAL_MINUTES: int = Field(
        default=10,
        title="快讯检查间隔（分钟）",
        description="两轮官方来源检查的目标间隔（5–360 分钟）。有待判断的候选时才调用模型，未送达的报告独立重试。",
        ge=5,
        le=360,
    )
    ALERT_QUIET_START: int = Field(
        default=23,
        title="快讯静默开始（时）",
        description="按北京时间设置开始小时，支持跨午夜。静默期间继续扫描快讯，但不推送。",
        ge=0,
        le=23,
    )
    ALERT_QUIET_END: int = Field(
        default=7,
        title="快讯静默结束（时）",
        description="按北京时间设置结束小时；静默结束后恢复快讯投递，不调整日报时间。",
        ge=0,
        le=23,
    )
    LOOKBACK_HOURS: int = Field(
        default=48,
        title="官方来源回看小时数",
        description="无采集进度时的回看范围。后续日报从上次成功采集起点向前重叠 6 小时并去重；快讯按来源分别记录进度。",
        ge=6,
        le=168,
    )
    MAX_OFFICIAL_ENTRIES: int = Field(
        default=32,
        title="最多交给模型的官方条目",
        description="按来源与时间截取；太多会拖慢模型与增加错误。",
        ge=4,
        le=80,
    )
    ENABLE_OFFICIAL: bool = Field(default=True, title="抓取官方来源", description="日报从厂商官网、官方订阅和更新日志采集一手信息。官方来源优先，腾讯研究院仅作二手参考。")
    TAVILY_API_KEY: str = Field(
        default="",
        title="Tavily API Key（可选）",
        description="仅日报按需检索厂商原文，留空关闭；基础搜索每日最多 8 次、每月最多 300 次。",
        repr=False,
        json_schema_extra={"is_secret": True},
    )
    ENABLE_TENCENT: bool = Field(
        default=True,
        title="对照腾讯研究院 AI 速递",
        description="检索公开镜像，用于补漏和对照，不提高官方来源等级。已使用的期号不再单列二手或未证实内容。",
    )
    TENCENT_QUERY: str = Field(
        default="腾讯研究院AI速递",
        title="腾讯研究院文章检索词",
        description="按“检索词 + YYYYMMDD”搜索，优先当日文章，再按回看天数查找旧期。",
    )
    TENCENT_AUTHOR_URL: str = Field(
        default="https://www.x-techcon.com/author/322.html",
        title="腾讯研究院速递作者页（Bing 兜底）",
        description="Bing 搜不到或只搜到旧日期时，从这个公开作者页找最新的腾讯研究院AI速递；留空可关闭兜底。",
    )
    MAX_TENCENT_CHARS: int = Field(
        default=14000,
        title="腾讯研究院正文最大字符数",
        description="截断后交给模型；超长正文只取前部。",
        ge=2000,
        le=30000,
    )
    TENCENT_LOOKBACK_DAYS: int = Field(
        default=2,
        title="腾讯研究院速递回看天数",
        description="查找当日文章时允许向前回看的天数（0–3）。设为 0 时仅查当天。",
        ge=0,
        le=3,
    )
    MODEL_GROUP: str = Field(
        default="",
        title="整理用模型组",
        description="留空使用 NA 当前模型组；也可以填 NA 里配置的模型组名。",
    )
    REVIEW_MODEL_GROUP: str = Field(
        default="",
        title="贴章审核模型组",
        description="启用事件印章后，用于独立复核的 NA 模型组名称。留空跳过额外复核。",
    )
    REVIEW_ATTEMPTS: int = Field(
        default=3,
        ge=1,
        le=5,
        title="贴章审核次数",
        description="同一批条目独立复核几次，再按证据合并；一次可能漏贴，多次可降低波动。",
    )
    EVENT_STAMPS_ENABLED: bool = Field(
        default=False,
        title="启用事件印章",
        description="关闭时不显示事件章，也不调用审核模型；日报、周报、快讯文字和卡片仍正常生成。",
    )
    LLM_MAX_TOKENS: int = Field(
        default=3200,
        title="模型输出上限",
        description="用于结构化 JSON 整理。",
        ge=800,
        le=8000,
    )
    FETCH_TIMEOUT: int = Field(
        default=20,
        title="网络请求超时（秒）",
        description="常规新闻来源的单次请求超时（5–60 秒），不含重试等待时间。Tavily 溯源有独立超时。",
        ge=5,
        le=60,
    )
    MAX_REPORT_CHARS: int = Field(
        default=5200,
        title="日报正文最大字符数",
        description="超过后截断，避免一条消息过长。",
        ge=1200,
        le=12000,
    )
    PUSH_CHUNK_CHARS: int = Field(
        default=1400,
        title="单条推送最大字符数",
        description="长日报会按段落拆成多条发送。",
        ge=500,
        le=3000,
    )
    WEEKLY_ENABLED: bool = Field(
        default=True,
        title="启用周报",
        description="按下方星期和时间自动汇总上一个完整自然周（周一至周日）的重点与趋势。",
    )
    WEEKLY_WEEKDAY: int = Field(
        default=1,
        title="周报星期",
        description="1=周一 ... 7=周日；默认周一 09:00，汇总前一周（周一至周日）。",
        ge=1,
        le=7,
    )
    WEEKLY_HOUR: int = Field(default=9, title="周报时间（时）", description="按北京时间设置周报自动生成的小时（0–23）。", ge=0, le=23)
    WEEKLY_MINUTE: int = Field(default=0, title="周报时间（分）", description="按北京时间设置周报自动生成的分钟（0–59）。", ge=0, le=59)
    WEEKLY_AUTO_PUSH: bool = Field(
        default=True,
        title="周报生成后推送",
        description="按推送形式发送到固定目标和周报订阅会话。仅订阅日报的会话不会因此订阅周报。",
    )


config: AIDailyConfig = plugin.get_config(AIDailyConfig)


def get_config() -> AIDailyConfig:
    return config
