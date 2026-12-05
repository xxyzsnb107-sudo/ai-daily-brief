"""离线单元测试：覆盖去重合并、X 源识别、格式化、LLM 调用、PushPlus 推送与主流程兜底。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from ai_daily_brief.config import Settings
from ai_daily_brief.fetcher import (
    CandidateItem,
    CandidatePool,
    deduplicate_and_merge,
    fetch_candidate_pool,
    format_candidate_pool_for_llm,
    is_x_source,
    normalize_url,
    parse_rss_xml,
)
from ai_daily_brief.main import build_push_title, run_pipeline
from ai_daily_brief.notifier import PushPlusNotifier
from ai_daily_brief.summarizer import build_chat_completions_url, summarize_brief


def test_normalize_url_strips_tracking_params_and_trailing_slash() -> None:
    u1 = "https://X.COM/karpathy/status/123456/?utm_source=aihot&s=20&t=abc/"
    u2 = "https://x.com/karpathy/status/123456/"
    assert normalize_url(u1) == normalize_url(u2)
    assert normalize_url(u1) == "https://x.com/karpathy/status/123456"


def test_is_x_source_identifies_x_and_ignores_unrelated() -> None:
    assert is_x_source("https://x.com/hwchase17/status/1", "Harrison Chase")
    assert is_x_source("https://twitter.com/ylecun/status/2", "Yann")
    assert is_x_source("https://example.com/post", "@karpathy")
    assert is_x_source("https://example.com/post", "X (Twitter)")
    assert not is_x_source("https://nextjs.org/blog/next-15", "Next.js Blog")
    assert not is_x_source("https://techcrunch.com/ai", "TechCrunch")


def test_deduplicate_and_merge_combines_url_and_title_duplicates() -> None:
    item_daily = CandidateItem(
        title="LangGraph 发布 1.0：支持原生状态持久化",
        summary="短摘要",
        source_name="LangChain Blog",
        original_url="https://blog.langchain.dev/langgraph-1-0/?utm_source=rss",
        aihot_url="https://aihot.news/items/1",
        origins=["AIHOT 日报·工程"],
    )
    item_selected = CandidateItem(
        title="LangGraph 发布 1.0：支持原生状态持久化",
        summary="更详细的工程摘要，说明 Checkpointer 与 HITL 能力升级。",
        reason="与 Agent 编排强相关",
        source_name="LangChain Blog",
        original_url="https://blog.langchain.dev/langgraph-1-0",
        score=92.0,
        origins=["24h 精选"],
    )
    item_hot_by_title = CandidateItem(
        title="LangGraph 发布 1.0 支持原生状态持久化！",
        original_url="",
        aihot_url="https://aihot.news/hot/1",
        origins=["圈内热榜 #2"],
        hot_rank=2,
        source_count=5,
        signal_count=12,
        is_x_post=True,
    )

    merged = deduplicate_and_merge([item_daily, item_selected, item_hot_by_title])
    assert len(merged) == 1
    one = merged[0]
    assert one.origins == ["AIHOT 日报·工程", "24h 精选", "圈内热榜 #2"]
    assert "Checkpointer" in one.summary
    assert one.reason == "与 Agent 编排强相关"
    assert one.score == 92.0
    assert one.hot_rank == 2
    assert one.source_count == 5
    assert one.is_x_post is True


def test_deduplicate_and_merge_merges_fuzzy_reworded_headlines() -> None:
    a = CandidateItem(
        title="摩根大通预计美国人形机器人2030年产量达40万台",
        original_url="https://news.google.com/rss/articles/a1",
        origins=["综合新闻·综合财经"],
        is_macro_news=True,
    )
    b = CandidateItem(
        title="摩根大通：美国人形机器人2030年产量将达40万台，市场近300亿美元",
        original_url="https://news.google.com/rss/articles/b2",
        origins=["综合新闻·新赛道与就业趋势"],
        is_macro_news=True,
    )
    c = CandidateItem(
        title="央行定调完善人工智能企业融资支持体系",
        original_url="https://news.google.com/rss/articles/c3",
        origins=["综合新闻·政策与全网大事"],
        is_macro_news=True,
    )
    merged = deduplicate_and_merge([a, b, c])
    assert len(merged) == 2
    assert merged[0].origins == ["综合新闻·综合财经", "综合新闻·新赛道与就业趋势"]


def test_format_candidate_pool_for_llm_groups_without_duplication() -> None:
    hot = CandidateItem(
        title="热点事件 A",
        original_url="https://x.com/a/status/1",
        origins=["圈内热榜 #1"],
        hot_rank=1,
        is_x_post=True,
    )
    core = CandidateItem(
        title="精选技术文章 B",
        summary="详细解释混合检索与 Rerank。",
        original_url="https://example.com/b",
        origins=["24h 精选"],
        score=88.0,
    )
    x_only = CandidateItem(
        title="X 热帖 C",
        summary="一线工程师实测 MCP 工具链。",
        original_url="https://x.com/c/status/3",
        origins=["24h X动态"],
        score=81.0,
        is_x_post=True,
    )
    pool = CandidatePool(
        daily_date="2026-12-03",
        daily_lead="今日聚焦 Agent 可靠性与长上下文评测。",
        items=[hot, core, x_only],
    )
    text = format_candidate_pool_for_llm(pool)
    assert "### 今日 AI 日报导语（2026-12-03）" in text
    assert "### 一、今日 AI 圈全网多源热点 Top 10" in text
    assert "### 二、AIHOT 今日日报与 24 小时精选" in text
    assert "### 三、X（Twitter）高热原帖补充" in text
    assert text.count("热点事件 A") == 1
    assert "X来源" in text


def test_parse_rss_xml_splits_source_and_marks_macro() -> None:
    xml_bytes = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>\xe5\xa4\xae\xe8\xa1\x8c\xe5\x8f\x91\xe5\xb8\x83AI\xe4\xbc\x81\xe4\xb8\x9a\xe8\x9e\x8d\xe8\xb5\x84\xe6\x94\xaf\xe6\x8c\x81\xe6\x94\xbf\xe7\xad\x96 - \xe8\xb4\xa2\xe8\x81\x94\xe7\xa4\xbe</title>
        <link>https://news.google.com/rss/articles/demo1</link>
        <pubDate>Thu, 03 Dec 2026 02:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""
    items = parse_rss_xml(xml_bytes, origin="综合新闻·政策与全网大事", limit=5)
    assert len(items) == 1
    assert items[0].title == "央行发布AI企业融资支持政策"
    assert items[0].source_name == "财联社"
    assert items[0].is_macro_news is True


def test_fetch_candidate_pool_parses_official_v1_endpoints() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "gzip" in request.headers.get("Accept-Encoding", "")
        path = request.url.path
        if path == "/api/v1/hot-topics":
            return httpx.Response(
                200,
                json={
                    "schemaVersion": 1,
                    "count": 1,
                    "items": [
                        {
                            "rank": 1,
                            "id": "ht1",
                            "title": "热门话题一",
                            "source": {"name": "X"},
                            "links": {
                                "aihot": "https://aihot.news/items/ht1",
                                "original": "https://x.com/demo/status/100",
                            },
                            "sourceCount": 4,
                            "signalCount": 9,
                            "sourceNames": ["x.com"],
                            "latestAt": "2026-12-03T00:10:00Z",
                        }
                    ],
                },
            )
        if path == "/api/v1/dailies/latest":
            return httpx.Response(
                200,
                json={
                    "schemaVersion": 1,
                    "report": {
                        "date": "2026-12-03",
                        "lead": {"title": "今日导语", "leadParagraph": "聚焦工程落地"},
                        "highlights": [],
                        "sections": [
                            {
                                "label": "工程实践",
                                "items": [
                                    {
                                        "title": "MCP 生产实践",
                                        "summary": "介绍了只读工具边界设计。",
                                        "source": {"name": "DevBlog"},
                                        "links": {
                                            "aihot": "https://aihot.news/items/d1",
                                            "original": "https://example.com/mcp",
                                        },
                                    }
                                ],
                            }
                        ],
                        "flashes": [],
                    },
                },
            )
        if path == "/api/v1/items" and request.url.params.get("mode") == "selected":
            return httpx.Response(
                200,
                json={
                    "schemaVersion": 1,
                    "query": {"mode": "selected"},
                    "items": [
                        {
                            "id": "s1",
                            "title": "MCP 生产实践",
                            "summary": "更完整的 MCP 只读工具边界与错误重试设计。",
                            "reason": "极佳的 MCP 工程指南",
                            "source": {"name": "DevBlog"},
                            "links": {
                                "aihot": "https://aihot.news/items/d1",
                                "original": "https://example.com/mcp",
                            },
                            "publishedAt": "2026-12-03T00:00:00Z",
                            "discoveredAt": "2026-12-03T00:01:00Z",
                            "category": "tip",
                            "score": 90,
                            "selected": True,
                        }
                    ],
                    "page": {},
                },
            )
        if path == "/api/v1/items" and request.url.params.get("mode") == "all":
            return httpx.Response(
                200,
                json={
                    "schemaVersion": 1,
                    "query": {"mode": "all"},
                    "items": [
                        {
                            "id": "x1",
                            "title": "Karpathy 谈上下文工程",
                            "summary": "强调不要盲目堆 RAG，控制上下文信噪比。",
                            "source": {"name": "@karpathy"},
                            "links": {
                                "aihot": "https://aihot.news/items/x1",
                                "original": "https://x.com/karpathy/status/999",
                            },
                            "publishedAt": "2026-12-03T00:05:00Z",
                            "discoveredAt": "2026-12-03T00:06:00Z",
                            "category": "opinion",
                            "score": 95,
                            "selected": False,
                        }
                    ],
                    "page": {},
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        pool = fetch_candidate_pool(client=client, include_macro_rss=False)

    assert pool.daily_date == "2026-12-03"
    assert len(pool.items) == 3
    assert pool.hot_topics_count == 1
    assert pool.x_posts_count == 2
    mcp_item = next(it for it in pool.items if it.title == "MCP 生产实践")
    assert mcp_item.origins == ["AIHOT 日报·工程实践", "24h 精选"]
    assert "错误重试" in mcp_item.summary


def test_build_chat_completions_url() -> None:
    assert build_chat_completions_url("https://api.deepseek.com/v1") == (
        "https://api.deepseek.com/v1/chat/completions"
    )
    assert build_chat_completions_url("https://api.openai.com/v1/") == (
        "https://api.openai.com/v1/chat/completions"
    )
    assert build_chat_completions_url("https://proxy.example.com/v1/chat/completions") == (
        "https://proxy.example.com/v1/chat/completions"
    )


def test_summarize_brief_retries_and_parses_response(tmp_path: Path) -> None:
    prompt_file = tmp_path / "profile_prompt.md"
    prompt_file.write_text("# Test System Prompt\n严格筛选", encoding="utf-8")

    settings = Settings(
        llm_base_url="https://mock-llm.example.com/v1",
        llm_api_key="sk-test",
        llm_model="test-model",
        profile_prompt_path=prompt_file,
    )

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "test-model"
        assert body["messages"][0]["role"] == "system"
        assert "严格筛选" in body["messages"][0]["content"]
        if calls == 1:
            return httpx.Response(503, text="temporary unavailable")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "# AI 每日精简情报｜2026-12-03\n\n## P0 必看\n..."
                        }
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = summarize_brief(
            "1. **测试候选**",
            report_date="2026-12-03",
            settings=settings,
            client=client,
        )

    assert calls == 2
    assert result.startswith("# AI 每日精简情报｜2026-12-03")


def test_pushplus_notifier_payload_and_error_handling() -> None:
    captured: list[dict] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 200, "msg": "请求成功", "data": "msg-1"})

    with httpx.Client(transport=httpx.MockTransport(ok_handler)) as client:
        notifier = PushPlusNotifier("token-123", topic="team-1", client=client)
        notifier.send("测试标题", "# Markdown 内容")

    assert len(captured) == 1
    assert captured[0] == {
        "token": "token-123",
        "title": "测试标题",
        "content": "# Markdown 内容",
        "template": "markdown",
        "channel": "wechat",
        "topic": "team-1",
    }

    def err_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 900, "msg": "用户token不存在"})

    with httpx.Client(transport=httpx.MockTransport(err_handler)) as client:
        notifier = PushPlusNotifier("bad-token", client=client)
        with pytest.raises(RuntimeError, match="用户token不存在"):
            notifier.send("标题", "内容")


def test_run_pipeline_empty_pool_skips_llm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prompt_file = tmp_path / "profile_prompt.md"
    prompt_file.write_text("system", encoding="utf-8")

    monkeypatch.setattr(
        "ai_daily_brief.main.load_settings",
        lambda **_: Settings(
            llm_base_url="https://api.example.com/v1",
            llm_api_key="sk-x",
            llm_model="m",
            profile_prompt_path=prompt_file,
        ),
    )
    monkeypatch.setattr(
        "ai_daily_brief.main.fetch_candidate_pool",
        lambda **_: CandidatePool(items=[]),
    )

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("空候选池不应调用大模型")

    monkeypatch.setattr("ai_daily_brief.main.summarize_brief", fail_if_called)

    out_file = tmp_path / "brief.md"
    code = run_pipeline(dry_run=True, output_path=str(out_file))
    assert code == 0
    captured = capsys.readouterr().out
    assert "今日无必看动态" in captured
    assert out_file.read_text(encoding="utf-8").strip() == "今日无必看动态"
    assert build_push_title("2026-12-03", "今日无必看动态") == (
        "AI 每日精简情报｜2026-12-03（今日无必看动态）"
    )


def test_run_pipeline_dry_run_end_to_end_with_mocks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prompt_file = tmp_path / "profile_prompt.md"
    prompt_file.write_text("system", encoding="utf-8")

    monkeypatch.setattr(
        "ai_daily_brief.main.load_settings",
        lambda **_: Settings(
            llm_base_url="https://api.example.com/v1",
            llm_api_key="sk-x",
            llm_model="m",
            profile_prompt_path=prompt_file,
        ),
    )
    monkeypatch.setattr(
        "ai_daily_brief.main.fetch_candidate_pool",
        lambda **_: CandidatePool(
            daily_date="2026-12-03",
            items=[
                CandidateItem(
                    title="LangGraph Agent 最佳实践",
                    summary="讨论了 Checkpointer 与护栏设计。",
                    original_url="https://example.com/lg",
                    origins=["24h 精选"],
                )
            ],
        ),
    )
    monkeypatch.setattr(
        "ai_daily_brief.main.summarize_brief",
        lambda *_args, **_kwargs: "# AI 每日精简情报｜2026-12-03\n\n## P0 必看\n1. LangGraph",
    )

    out_file = tmp_path / "out.md"
    code = run_pipeline(dry_run=True, output_path=str(out_file))
    assert code == 0
    captured = capsys.readouterr().out
    assert "LangGraph" in captured
    assert "LangGraph" in out_file.read_text(encoding="utf-8")
