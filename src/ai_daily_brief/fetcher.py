"""从 aihot.news 官方 /api/v1 只读接口与公开综合新闻 RSS 拉取候选池并去重合并。"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

import httpx

logger = logging.getLogger(__name__)

AIHOT_BASE_URL = "https://aihot.news"
DEFAULT_HEADERS = {
    "Accept-Encoding": "gzip",
    "Accept": "application/json",
    "User-Agent": "aihot-api/2.0.0",
}
RSS_HEADERS = {
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "User-Agent": "Mozilla/5.0 (compatible; ai-daily-brief/1.0)",
}

# 免费免鉴权的中文综合新闻 RSS（补充全行业风口、科技趋势、宏观经济、重磅政策与全网震撼大事）
GOOGLE_NEWS_RSS_FEEDS: list[tuple[str, str, int]] = [
    (
        "综合财经",
        "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
        10,
    ),
    (
        "科技与产业动态",
        "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
        10,
    ),
    (
        "新赛道与就业趋势",
        "https://news.google.com/rss/search?q="
        + quote("AI应用 OR 具身智能 OR 融资 OR 大厂招聘 OR 新赛道 OR 商业化 when:1d")
        + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
        8,
    ),
    (
        "政策与全网大事",
        "https://news.google.com/rss/search?q="
        + quote("特朗普 OR 马斯克 OR 国务院 OR 央行 OR 重磅政策 when:1d")
        + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
        10,
    ),
    (
        "全网头条",
        "https://news.google.com/rss?hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
        6,
    ),
]

_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAM_NAMES = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "s",
    "source",
    "spm",
    "t",
}


@dataclass
class CandidateItem:
    """统一候选情报数据结构。"""

    title: str
    summary: str = ""
    reason: str = ""
    source_name: str = ""
    original_url: str = ""
    aihot_url: str = ""
    published_at: str = ""
    category: str = ""
    score: float | None = None
    origins: list[str] = field(default_factory=list)
    is_x_post: bool = False
    is_macro_news: bool = False
    hot_rank: int | None = None
    source_count: int | None = None
    signal_count: int | None = None
    participant_count: int | None = None
    source_names: list[str] = field(default_factory=list)

    @property
    def preferred_url(self) -> str:
        """优先返回可直接阅读的原文链接，缺失时回退到 AIHOT 链接。"""
        return self.original_url or self.aihot_url


@dataclass
class CandidatePool:
    """去重合并后的候选池。"""

    daily_date: str = ""
    daily_lead: str = ""
    items: list[CandidateItem] = field(default_factory=list)
    raw_counts: dict[str, int] = field(default_factory=dict)
    fetch_warnings: list[str] = field(default_factory=list)

    @property
    def hot_topics_count(self) -> int:
        return sum(1 for item in self.items if item.hot_rank is not None)

    @property
    def x_posts_count(self) -> int:
        return sum(1 for item in self.items if item.is_x_post)

    @property
    def macro_news_count(self) -> int:
        return sum(1 for item in self.items if item.is_macro_news)


def normalize_url(url: str) -> str:
    """归一化 URL 以便去重（统一小写域名、去除追踪参数与末尾斜杠）。"""
    cleaned = url.strip()
    if not cleaned:
        return ""
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return cleaned.lower()

    if not parsed.scheme or not parsed.netloc:
        return cleaned.lower().rstrip("/")

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES)
        and k.lower() not in _TRACKING_PARAM_NAMES
    ]
    filtered_query.sort()
    query = urlencode(filtered_query)

    return urlunparse((scheme, netloc, path, "", query, ""))


def normalize_title(title: str) -> str:
    """归一化标题（去空白与标点、转小写），用于跨源标题去重。"""
    lowered = title.strip().lower()
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", lowered)


def _title_bigrams(norm_title: str) -> set[str]:
    """提取归一化标题的字符 2-gram 集合，用于识别不同媒体换词报道的同一事件。"""
    if len(norm_title) < 2:
        return {norm_title} if norm_title else set()
    return {norm_title[i : i + 2] for i in range(len(norm_title) - 1)}


def title_similarity(norm_a: str, norm_b: str) -> float:
    """计算两条归一化标题的 2-gram Jaccard 相似度（0~1）。"""
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0
    # 若短标题完全包含在长标题内且长度足够，视为高度重复
    shorter, longer = (norm_a, norm_b) if len(norm_a) <= len(norm_b) else (norm_b, norm_a)
    if len(shorter) >= 8 and shorter in longer:
        return 1.0
    bg_a = _title_bigrams(norm_a)
    bg_b = _title_bigrams(norm_b)
    if not bg_a or not bg_b:
        return 0.0
    return len(bg_a & bg_b) / len(bg_a | bg_b)


def is_x_source(original_url: str, source_name: str) -> bool:
    """判断一条动态是否来自 X（原 Twitter）。"""
    if original_url:
        try:
            host = urlparse(original_url.strip()).netloc.lower()
            if (
                host in {"x.com", "twitter.com", "mobile.twitter.com"}
                or host.endswith(".x.com")
                or host.endswith(".twitter.com")
            ):
                return True
        except ValueError:
            pass

    src = source_name.strip()
    if not src:
        return False
    src_lower = src.lower()
    if src.startswith("@") or "twitter" in src_lower or "x.com" in src_lower:
        return True
    return bool(re.search(r"(^|[\s/（(])x([\s/）)]|$)", src_lower))


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _truncate_text(text: str, max_chars: int = 280) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _parse_retry_after(header_val: str | None, default_wait: float) -> float:
    if not header_val:
        return default_wait
    try:
        seconds = float(header_val.strip())
        return max(0.5, min(seconds, 10.0))
    except ValueError:
        return default_wait


def _get_json_with_retry(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    max_retries: int = 2,
) -> dict[str, Any]:
    """带 429 / 5xx / 超时重试的只读 GET JSON 请求。"""
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(url, params=params, headers=DEFAULT_HEADERS)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            if attempt >= max_retries:
                raise RuntimeError(f"请求 {url} 网络超时或连接失败：{exc}") from exc
            wait_seconds = 1.5 * (attempt + 1)
            logger.warning("请求 %s 异常，%.1f 秒后重试：%s", url, wait_seconds, exc)
            time.sleep(wait_seconds)
            continue

        if resp.status_code == 429 and attempt < max_retries:
            wait_seconds = _parse_retry_after(resp.headers.get("Retry-After"), 2.0 * (attempt + 1))
            logger.warning("请求 %s 触发限流 429，等待 %.1f 秒后重试。", url, wait_seconds)
            time.sleep(wait_seconds)
            continue

        if resp.status_code >= 500 and attempt < max_retries:
            wait_seconds = 1.5 * (attempt + 1)
            logger.warning("请求 %s 返回 HTTP %d，%.1f 秒后重试。", url, resp.status_code, wait_seconds)
            time.sleep(wait_seconds)
            continue

        if resp.status_code >= 400:
            raise RuntimeError(
                f"请求 {url} 失败，HTTP {resp.status_code}：{resp.text[:200]}"
            )

        try:
            return resp.json()
        except ValueError as exc:
            raise RuntimeError(f"请求 {url} 返回非 JSON 内容：{resp.text[:200]}") from exc

    raise RuntimeError(f"请求 {url} 重试后仍失败。")


def parse_rss_xml(
    xml_bytes: bytes,
    *,
    origin: str,
    limit: int = 10,
) -> list[CandidateItem]:
    """解析标准 RSS XML（如 Google News 中文 RSS）为候选条目。"""
    root = ET.fromstring(xml_bytes)
    parsed: list[CandidateItem] = []

    for node in root.findall(".//item")[:limit]:
        raw_title = _clean_text(node.findtext("title"))
        link = _clean_text(node.findtext("link"))
        pub_date = _clean_text(node.findtext("pubDate"))
        source_el = node.find("source")
        source_name = _clean_text(source_el.text if source_el is not None else "")

        # Google News 标题通常末尾自带 " - 媒体名"，拆出来避免标题冗长
        title = raw_title
        if " - " in raw_title:
            head, tail = raw_title.rsplit(" - ", 1)
            if head.strip():
                title = head.strip()
                if not source_name:
                    source_name = tail.strip()

        if not title or not link:
            continue

        parsed.append(
            CandidateItem(
                title=title,
                source_name=source_name,
                original_url=link,
                published_at=pub_date,
                origins=[origin],
                is_x_post=is_x_source(link, source_name),
                is_macro_news=True,
            )
        )
    return parsed


def _fetch_rss_feed(
    client: httpx.Client,
    url: str,
    *,
    origin: str,
    limit: int = 10,
) -> list[CandidateItem]:
    """拉取单个公开 RSS 源（单次重试，失败由上层降级忽略）。"""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            resp = client.get(url, headers=RSS_HEADERS, follow_redirects=True)
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}")
            return parse_rss_xml(resp.content, origin=origin, limit=limit)
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(1.0)
    raise RuntimeError(f"RSS 源 [{origin}] 拉取失败：{last_exc}")


def _parse_daily_report(payload: dict[str, Any]) -> tuple[str, str, list[CandidateItem]]:
    """解析 /api/v1/dailies/latest 响应。"""
    report = payload.get("report") or {}
    daily_date = _clean_text(report.get("date"))
    lead_obj = report.get("lead") or {}
    lead_title = _clean_text(lead_obj.get("title"))
    lead_para = _clean_text(lead_obj.get("leadParagraph"))
    daily_lead = " — ".join(part for part in (lead_title, lead_para) if part)

    items: list[CandidateItem] = []

    for h in report.get("highlights") or []:
        items.append(_build_daily_item(h, origin="AIHOT 日报·今日看点"))

    for section in report.get("sections") or []:
        label = _clean_text(section.get("label"))
        origin = f"AIHOT 日报·{label}" if label else "AIHOT 日报"
        for entry in section.get("items") or []:
            items.append(_build_daily_item(entry, origin=origin))

    for flash in report.get("flashes") or []:
        items.append(_build_daily_item(flash, origin="AIHOT 日报·快讯"))

    return daily_date, daily_lead, [it for it in items if it.title]


def _build_daily_item(raw: dict[str, Any], *, origin: str) -> CandidateItem:
    links = raw.get("links") or {}
    source = raw.get("source") or {}
    original_url = _clean_text(links.get("original"))
    aihot_url = _clean_text(links.get("aihot"))
    source_name = _clean_text(source.get("name"))
    return CandidateItem(
        title=_clean_text(raw.get("title")),
        summary=_clean_text(raw.get("summary")),
        source_name=source_name,
        original_url=original_url,
        aihot_url=aihot_url,
        published_at=_clean_text(raw.get("publishedAt")),
        origins=[origin],
        is_x_post=is_x_source(original_url, source_name),
    )


def _parse_items_list(payload: dict[str, Any], *, origin: str) -> list[CandidateItem]:
    """解析 /api/v1/items 响应列表。"""
    parsed: list[CandidateItem] = []
    for raw in payload.get("items") or []:
        title = _clean_text(raw.get("title"))
        if not title:
            continue
        links = raw.get("links") or {}
        source = raw.get("source") or {}
        original_url = _clean_text(links.get("original"))
        aihot_url = _clean_text(links.get("aihot"))
        source_name = _clean_text(source.get("name"))
        score_val = raw.get("score")
        parsed.append(
            CandidateItem(
                title=title,
                summary=_clean_text(raw.get("summary")),
                reason=_clean_text(raw.get("reason")),
                source_name=source_name,
                original_url=original_url,
                aihot_url=aihot_url,
                published_at=_clean_text(raw.get("publishedAt") or raw.get("discoveredAt")),
                category=_clean_text(raw.get("category")),
                score=float(score_val) if isinstance(score_val, (int, float)) else None,
                origins=[origin],
                is_x_post=is_x_source(original_url, source_name),
            )
        )
    return parsed


def _parse_hot_topics(payload: dict[str, Any]) -> list[CandidateItem]:
    """解析 /api/v1/hot-topics 响应列表。"""
    parsed: list[CandidateItem] = []
    for raw in payload.get("items") or []:
        title = _clean_text(raw.get("title"))
        if not title:
            continue
        links = raw.get("links") or {}
        source = raw.get("source") or {}
        original_url = _clean_text(links.get("original"))
        aihot_url = _clean_text(links.get("aihot"))
        source_name = _clean_text(source.get("name"))
        rank = raw.get("rank")
        rank_int = int(rank) if isinstance(rank, int) else None
        origin = f"圈内热榜 #{rank_int}" if rank_int is not None else "圈内热榜"
        source_names = [_clean_text(s) for s in (raw.get("sourceNames") or []) if _clean_text(s)]

        parsed.append(
            CandidateItem(
                title=title,
                source_name=source_name,
                original_url=original_url,
                aihot_url=aihot_url,
                published_at=_clean_text(raw.get("latestAt")),
                origins=[origin],
                is_x_post=is_x_source(original_url, source_name)
                or any(is_x_source("", s) for s in source_names),
                hot_rank=rank_int,
                source_count=raw.get("sourceCount")
                if isinstance(raw.get("sourceCount"), int)
                else None,
                signal_count=raw.get("signalCount")
                if isinstance(raw.get("signalCount"), int)
                else None,
                participant_count=raw.get("participantCount")
                if isinstance(raw.get("participantCount"), int)
                else None,
                source_names=source_names,
            )
        )
    return parsed


def deduplicate_and_merge(
    items: list[CandidateItem],
    *,
    fuzzy_title_threshold: float = 0.55,
) -> list[CandidateItem]:
    """按归一化 URL、精确标题与字符 2-gram 模糊相似度去重，并合并跨源元信息。"""
    merged: list[CandidateItem] = []
    merged_norm_titles: list[str] = []
    url_index: dict[str, int] = {}
    title_index: dict[str, int] = {}

    for item in items:
        if not item.title:
            continue

        norm_orig = normalize_url(item.original_url)
        norm_aihot = normalize_url(item.aihot_url)
        norm_t = normalize_title(item.title)

        matched_idx: int | None = None
        for key in (norm_orig, norm_aihot):
            if key and key in url_index:
                matched_idx = url_index[key]
                break
        if matched_idx is None and norm_t and norm_t in title_index:
            matched_idx = title_index[norm_t]
        if matched_idx is None and len(norm_t) >= 6:
            for idx, existing_norm_t in enumerate(merged_norm_titles):
                if title_similarity(norm_t, existing_norm_t) >= fuzzy_title_threshold:
                    matched_idx = idx
                    break

        if matched_idx is None:
            new_idx = len(merged)
            merged.append(item)
            merged_norm_titles.append(norm_t)
            if norm_orig:
                url_index[norm_orig] = new_idx
            if norm_aihot:
                url_index[norm_aihot] = new_idx
            if norm_t:
                title_index[norm_t] = new_idx
            continue

        existing = merged[matched_idx]
        for origin in item.origins:
            if origin and origin not in existing.origins:
                existing.origins.append(origin)
        if len(item.summary) > len(existing.summary):
            existing.summary = item.summary
        if len(item.reason) > len(existing.reason):
            existing.reason = item.reason
        if not existing.source_name and item.source_name:
            existing.source_name = item.source_name
        if not existing.original_url and item.original_url:
            existing.original_url = item.original_url
            if norm_orig:
                url_index[norm_orig] = matched_idx
        if not existing.aihot_url and item.aihot_url:
            existing.aihot_url = item.aihot_url
            if norm_aihot:
                url_index[norm_aihot] = matched_idx
        if not existing.published_at and item.published_at:
            existing.published_at = item.published_at
        if not existing.category and item.category:
            existing.category = item.category
        if item.score is not None and (existing.score is None or item.score > existing.score):
            existing.score = item.score
        existing.is_x_post = existing.is_x_post or item.is_x_post
        existing.is_macro_news = existing.is_macro_news or item.is_macro_news
        if item.hot_rank is not None and (
            existing.hot_rank is None or item.hot_rank < existing.hot_rank
        ):
            existing.hot_rank = item.hot_rank
        for attr in ("source_count", "signal_count", "participant_count"):
            incoming_val = getattr(item, attr)
            cur_val = getattr(existing, attr)
            if incoming_val is not None and (cur_val is None or incoming_val > cur_val):
                setattr(existing, attr, incoming_val)
        for src in item.source_names:
            if src and src not in existing.source_names:
                existing.source_names.append(src)

    return merged


def fetch_candidate_pool(
    *,
    timeout: float = 20.0,
    include_macro_rss: bool = True,
    client: httpx.Client | None = None,
) -> CandidatePool:
    """从 aihot.news 官方 /api/v1 接口及公开综合新闻 RSS 拉取今日候选并去重合并。"""
    owns_client = client is None
    http_client = client or httpx.Client(timeout=timeout)
    warnings: list[str] = []
    raw_counts: dict[str, int] = {}
    all_raw_items: list[CandidateItem] = []
    daily_date = ""
    daily_lead = ""
    success_sources = 0

    try:
        # 1. AIHOT 今日热点 Top 10（AI 圈全网多源热议）
        try:
            hot_json = _get_json_with_retry(
                http_client,
                f"{AIHOT_BASE_URL}/api/v1/hot-topics",
                params={"lang": "zh"},
            )
            hot_items = _parse_hot_topics(hot_json)
            raw_counts["hot_topics"] = len(hot_items)
            all_raw_items.extend(hot_items)
            success_sources += 1
        except Exception as exc:
            msg = f"拉取热点 Top 10 (/api/v1/hot-topics) 失败：{exc}"
            logger.warning(msg)
            warnings.append(msg)

        # 2. AIHOT 最新 AI 日报
        try:
            daily_json = _get_json_with_retry(
                http_client,
                f"{AIHOT_BASE_URL}/api/v1/dailies/latest",
                params={"lang": "zh"},
            )
            daily_date, daily_lead, daily_items = _parse_daily_report(daily_json)
            raw_counts["daily"] = len(daily_items)
            all_raw_items.extend(daily_items)
            success_sources += 1
        except Exception as exc:
            msg = f"拉取最新日报 (/api/v1/dailies/latest) 失败：{exc}"
            logger.warning(msg)
            warnings.append(msg)

        # 3. AIHOT 过去 24 小时编辑精选
        try:
            selected_json = _get_json_with_retry(
                http_client,
                f"{AIHOT_BASE_URL}/api/v1/items",
                params={"mode": "selected", "window": "24h", "limit": 50, "lang": "zh"},
            )
            selected_items = _parse_items_list(selected_json, origin="24h 精选")
            raw_counts["selected_24h"] = len(selected_items)
            all_raw_items.extend(selected_items)
            success_sources += 1
        except Exception as exc:
            msg = f"拉取 24h 精选 (/api/v1/items?mode=selected) 失败：{exc}"
            logger.warning(msg)
            warnings.append(msg)

        # 4. AIHOT 过去 24 小时全量动态中的高热 X（Twitter）原帖补充
        try:
            all_24h_json = _get_json_with_retry(
                http_client,
                f"{AIHOT_BASE_URL}/api/v1/items",
                params={"mode": "all", "window": "24h", "limit": 50, "lang": "zh"},
            )
            all_24h_items = _parse_items_list(all_24h_json, origin="24h X动态")
            x_candidates = [it for it in all_24h_items if it.is_x_post]
            x_candidates.sort(key=lambda x: x.score or 0.0, reverse=True)
            x_top = x_candidates[:15]
            raw_counts["x_24h"] = len(x_top)
            all_raw_items.extend(x_top)
            success_sources += 1
        except Exception as exc:
            msg = f"拉取 24h X 动态 (/api/v1/items?mode=all) 失败：{exc}"
            logger.warning(msg)
            warnings.append(msg)

        # 5. 公开综合新闻 RSS（行业风口、宏观经济、重要政策与全网震撼大事）
        rss_total = 0
        if include_macro_rss:
            for label, rss_url, limit in GOOGLE_NEWS_RSS_FEEDS:
                try:
                    rss_items = _fetch_rss_feed(
                        http_client,
                        rss_url,
                        origin=f"综合新闻·{label}",
                        limit=limit,
                    )
                    rss_total += len(rss_items)
                    all_raw_items.extend(rss_items)
                    success_sources += 1
                except Exception as exc:
                    msg = f"拉取综合新闻 RSS ({label}) 失败：{exc}"
                    logger.warning(msg)
                    warnings.append(msg)
        raw_counts["macro_rss"] = rss_total
    finally:
        if owns_client:
            http_client.close()

    if success_sources == 0:
        raise RuntimeError("所有数据源均拉取失败：" + "；".join(warnings))

    merged_items = deduplicate_and_merge(all_raw_items)
    raw_counts["merged_total"] = len(merged_items)

    return CandidatePool(
        daily_date=daily_date,
        daily_lead=daily_lead,
        items=merged_items,
        raw_counts=raw_counts,
        fetch_warnings=warnings,
    )


def _format_single_item(idx: int, item: CandidateItem) -> str:
    tags = list(item.origins)
    if item.is_x_post and "X来源" not in tags:
        tags.insert(0, "X来源")
    if item.category:
        tags.append(f"分类:{item.category}")
    tag_str = " / ".join(tags)

    lines = [f"{idx}. **{item.title}** `[{tag_str}]`"]
    meta_parts: list[str] = []
    if item.source_name:
        meta_parts.append(f"来源: {item.source_name}")
    if item.score is not None:
        meta_parts.append(f"评分: {item.score:g}")
    if item.hot_rank is not None:
        heat_desc = f"热榜第{item.hot_rank}名"
        if item.source_count is not None or item.signal_count is not None:
            heat_desc += f"（{item.source_count or 0}信源 / {item.signal_count or 0}信号）"
        meta_parts.append(heat_desc)
    if meta_parts:
        lines.append(f"   - 元信息：{' | '.join(meta_parts)}")

    if item.original_url:
        lines.append(f"   - 原文链接：{item.original_url}")
    if item.aihot_url and item.aihot_url != item.original_url:
        lines.append(f"   - AIHOT 链接：{item.aihot_url}")
    if item.reason:
        lines.append(f"   - 编辑推荐理由：{_truncate_text(item.reason, 200)}")
    if item.summary:
        lines.append(f"   - 摘要：{_truncate_text(item.summary, 240)}")
    if item.source_names:
        lines.append(f"   - 参与信源：{', '.join(item.source_names[:6])}")

    return "\n".join(lines)


def format_candidate_pool_for_llm(
    pool: CandidatePool,
    *,
    max_ai_items: int = 45,
    max_macro_items: int = 32,
) -> str:
    """将去重后的候选池分组格式化为紧凑的 Markdown 供大模型筛选。"""
    if not pool.items:
        return ""

    hot_items = sorted(
        [it for it in pool.items if it.hot_rank is not None],
        key=lambda x: x.hot_rank or 999,
    )
    used_ids = {id(it) for it in hot_items}

    core_items = [
        it
        for it in pool.items
        if id(it) not in used_ids
        and any(o.startswith("AIHOT 日报") or o == "24h 精选" for o in it.origins)
    ]
    core_items.sort(
        key=lambda x: (
            0 if any(o.startswith("AIHOT 日报") for o in x.origins) else 1,
            -(x.score or 0.0),
        )
    )
    used_ids.update(id(it) for it in core_items)

    x_extra_items = [
        it
        for it in pool.items
        if id(it) not in used_ids and it.is_x_post and not it.is_macro_news
    ]
    x_extra_items.sort(key=lambda x: x.score or 0.0, reverse=True)
    used_ids.update(id(it) for it in x_extra_items)

    macro_items = [
        it for it in pool.items if id(it) not in used_ids and it.is_macro_news
    ]

    parts: list[str] = []
    if pool.daily_lead:
        date_hint = f"（{pool.daily_date}）" if pool.daily_date else ""
        parts.append(f"### 今日 AI 日报导语{date_hint}\n{pool.daily_lead}")

    remaining_ai = max_ai_items
    idx = 1

    if hot_items and remaining_ai > 0:
        selected_hot = hot_items[:remaining_ai]
        remaining_ai -= len(selected_hot)
        block = ["### 一、今日 AI 圈全网多源热点 Top 10"]
        for it in selected_hot:
            block.append(_format_single_item(idx, it))
            idx += 1
        parts.append("\n".join(block))

    if core_items and remaining_ai > 0:
        selected_core = core_items[:remaining_ai]
        remaining_ai -= len(selected_core)
        block = ["### 二、AIHOT 今日日报与 24 小时精选"]
        for it in selected_core:
            block.append(_format_single_item(idx, it))
            idx += 1
        parts.append("\n".join(block))

    if x_extra_items and remaining_ai > 0:
        selected_x = x_extra_items[:remaining_ai]
        block = ["### 三、X（Twitter）高热原帖补充"]
        for it in selected_x:
            block.append(_format_single_item(idx, it))
            idx += 1
        parts.append("\n".join(block))

    if macro_items and max_macro_items > 0:
        selected_macro = macro_items[:max_macro_items]
        block = ["### 四、行业风口、宏观经济、重磅政策与全网震撼大事（综合新闻 RSS）"]
        for it in selected_macro:
            block.append(_format_single_item(idx, it))
            idx += 1
        parts.append("\n".join(block))

    return "\n\n".join(parts)
