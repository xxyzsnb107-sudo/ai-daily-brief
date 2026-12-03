"""命令行主入口：串联数据拉取、去重合并、大模型精简与微信推送。"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ai_daily_brief.config import load_settings
from ai_daily_brief.fetcher import fetch_candidate_pool, format_candidate_pool_for_llm
from ai_daily_brief.notifier import create_notifier
from ai_daily_brief.summarizer import summarize_brief

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _today_shanghai() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


def build_push_title(report_date: str, brief_markdown: str) -> str:
    """根据筛选结果生成清晰的微信推送标题。"""
    if brief_markdown.strip() == "今日无必看动态":
        return f"AI 每日精简情报｜{report_date}（今日无必看动态）"
    return f"AI 每日精简情报｜{report_date}"


def run_pipeline(
    *,
    fetch_only: bool = False,
    dry_run: bool = False,
    output_path: str | None = None,
) -> int:
    """执行完整每日情报流程。"""
    logger = logging.getLogger(__name__)
    report_date = _today_shanghai()

    settings = load_settings(
        require_llm=not fetch_only,
        require_notifier=not fetch_only and not dry_run,
    )

    logger.info("开始从 aihot.news 拉取今日数据（日期：%s）...", report_date)
    pool = fetch_candidate_pool(timeout=settings.aihot_timeout_seconds)
    logger.info(
        "拉取与去重完成：热榜=%d，日报=%d，24h精选=%d，24h_X补充=%d，综合新闻RSS=%d -> 去重后候选共 %d 条（其中热点 %d 条，X来源 %d 条，综合风口/政策 %d 条）。",
        pool.raw_counts.get("hot_topics", 0),
        pool.raw_counts.get("daily", 0),
        pool.raw_counts.get("selected_24h", 0),
        pool.raw_counts.get("x_24h", 0),
        pool.raw_counts.get("macro_rss", 0),
        len(pool.items),
        pool.hot_topics_count,
        pool.x_posts_count,
        pool.macro_news_count,
    )
    if pool.fetch_warnings:
        logger.warning("部分接口存在降级警告：%s", "；".join(pool.fetch_warnings))

    candidate_markdown = format_candidate_pool_for_llm(pool)

    if fetch_only:
        print("=== 候选池拉取预览（--fetch-only）===")
        print(f"日报日期: {pool.daily_date or report_date}")
        print(f"去重后总条目: {len(pool.items)}（热点: {pool.hot_topics_count}，含 X 来源: {pool.x_posts_count}）\n")
        print(candidate_markdown[:3000])
        if len(candidate_markdown) > 3000:
            print(f"\n...（已截断预览，完整候选池共 {len(candidate_markdown)} 字符）")
        return 0

    if not candidate_markdown.strip():
        logger.warning("候选池为空，跳过大模型调用，直接执行空结果兜底。")
        brief_markdown = "今日无必看动态"
    else:
        logger.info("正在调用大模型（model=%s）执行激进降噪与重排...", settings.llm_model)
        brief_markdown = summarize_brief(
            candidate_markdown,
            report_date=report_date,
            settings=settings,
        )

    if output_path:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(brief_markdown + "\n", encoding="utf-8")
        logger.info("已将生成结果保存到：%s", target)

    if dry_run:
        print("=== 生成结果预览（--dry-run，未推送微信）===")
        print(brief_markdown)
        return 0

    push_title = build_push_title(report_date, brief_markdown)
    logger.info("正在通过渠道 [%s] 推送消息...", settings.notify_channel)
    notifier = create_notifier(settings)
    notifier.send(title=push_title, content=brief_markdown)
    logger.info("全流程执行成功！")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="个人定制版 AI 每日精简情报生成器与微信推送工具"
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--fetch-only",
        action="store_true",
        help="仅测试拉取 aihot.news 官方接口并预览去重后的候选池，不调用大模型也不推送",
    )
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="拉取数据并调用大模型生成今日情报，但仅在终端打印，不推送到微信",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="可选：将生成的 Markdown 情报保存到指定文件路径",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    _configure_logging()
    args = parse_args(argv)
    try:
        exit_code = run_pipeline(
            fetch_only=args.fetch_only,
            dry_run=args.dry_run,
            output_path=args.output,
        )
    except Exception as exc:
        logging.getLogger(__name__).error("运行失败：%s", exc)
        sys.exit(1)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
