from __future__ import annotations

from types import SimpleNamespace

from radar.extract import (
    analyze_relevance,
    classify_url,
    detect_top_venue,
    extract_candidates,
    summarize_article,
)

ACCOUNT = SimpleNamespace(id="test", name="测试号", category="ai", weight=1.0, tags=["论文", "开源"])


def test_classify_arxiv_and_huggingface_paper():
    c1 = classify_url("https://arxiv.org/pdf/2611.41408v2.pdf")
    assert c1 and c1["kind"] == "arxiv" and c1["arxiv_id"] == "2611.41408"
    c2 = classify_url("https://huggingface.co/papers/2611.41408")
    assert c2 and c2["kind"] == "arxiv" and c2["arxiv_id"] == "2611.41408"
    c3 = classify_url("https://arxiv.org/abs/2612.17172?utm_source=x")
    assert c3 and c3["arxiv_id"] == "2612.17172"


def test_classify_github_paths_go_to_repo_root():
    c = classify_url("https://github.com/OpenMOSS/OpenETA/tree/main")
    assert c and c["kind"] == "repo" and c["repo"] == "OpenMOSS/OpenETA"
    assert c["url"] == "https://github.com/OpenMOSS/OpenETA"
    ignored = classify_url("https://github.com/features/copilot")
    assert ignored is None


def test_extract_candidates_ignores_wechat_and_keeps_links():
    html = """
    <p><a href="https://arxiv.org/abs/2611.41408">论文</a></p>
    <p><a href="https://github.com/Shadow-Weave/PMM/tree/main">代码</a></p>
    <p><a href="https://mp.weixin.qq.com/s/abc">原文</a></p>
    <p>项目页 https://shadow-weave.github.io/PMM</p>
    """
    candidates = extract_candidates(html, "项目页 https://shadow-weave.github.io/PMM")
    kinds = {c["kind"] for c in candidates}
    assert "arxiv" in kinds and "repo" in kinds
    assert not any("mp.weixin.qq.com" in c["url"] for c in candidates)


def test_venue_detection_requires_context_for_ambiguous_names():
    assert detect_top_venue("AAAI 2027 | 一篇论文解读").startswith("AAAI 2027")
    assert detect_top_venue("这次会议的主题是 WWW") == ""
    assert detect_top_venue("WWW 2026 | 顶会论文") == "WWW 2026"


def test_relevance_with_links():
    html = '<a href="https://arxiv.org/abs/2611.41408">论文</a><a href="https://github.com/a/b">code</a>'
    cands = extract_candidates(html, "")
    result = analyze_relevance(ACCOUNT, "一篇新论文", "摘要", "正文", cands)
    assert result["qualifies"]
    assert result["has_paper"] and result["has_repo"]


def test_video_video_model_is_not_blocked_as_event():
    html = '<a href="https://arxiv.org/abs/2612.05429">论文</a><a href="https://github.com/shengshu-ai/Vidu-S3">code</a>'
    cands = extract_candidates(html, "")
    result = analyze_relevance(ACCOUNT, "1080P实时交互！Vidu S3开源，刷新视频模型上限", "更自然的角色互动", "模型正文", cands)
    assert result["qualifies"]


def test_event_promo_is_excluded_even_with_repo_link():
    html = '<a href="https://github.com/example/course">课程仓库</a>'
    cands = extract_candidates(html, "")
    result = analyze_relevance(ACCOUNT, "首次How-Agentic开课了！组队学习来了", "本月开课", "课程内容", cands)
    assert not result["qualifies"]


def test_venue_inside_body_does_not_qualify_news():
    result = analyze_relevance(
        ACCOUNT,
        "OpenAI 震撼发布新模型",
        "这是新闻",
        "文中提到 WWW 2001 的一篇论文和 ICLR 2026，但没有给出链接。",
        [],
    )
    assert not result["qualifies"]


def test_research_item_with_venue_in_title_qualifies():
    result = analyze_relevance(ACCOUNT, "AAAI 2027 | SPIRE让模型读懂人类视线", "一张照片就能锁定视线落点", "论文提出了一种新方法，实验效果提升。", [])
    assert result["qualifies"]
    assert result["top_venue"].startswith("AAAI")


def test_summary_deduplicates_feed_and_body():
    summary = summarize_article(
        "标题",
        "从执行任务的机器人出发，梳理四项功能、19项代表性评测基准和四个未来方向。",
        "从执行任务的机器人出发，梳理四项功能、19项代表性评测基准和四个未来方向。这篇综述从执行任务的机器人出发，看它怎样调动整套系统。",
    )
    assert summary.count("从执行任务的机器人出发") == 1
    assert len(summary) < 240


def test_broader_reading_and_promotions():
    for title in ["SoC 时钟架构设计", "FPGA 入门教程", "AI Agent 实操指南", "访谈：机器人的未来"]:
        assert analyze_relevance(ACCOUNT, title, "关注直播预告", "", [])["qualifies"]
    assert analyze_relevance(ACCOUNT, "一篇长文", "", "正文" * 100, [])["qualifies"]
    assert analyze_relevance(ACCOUNT, "论文解读", "", "", [])["qualifies"]
    assert not analyze_relevance(ACCOUNT, "直播预告：ICLR论文分享", "", "正文" * 100, [])["qualifies"]
    assert classify_url("https://github.com/demo/demo）（代码")["repo"] == "demo/demo"
