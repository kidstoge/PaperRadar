from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .util import (
    canonicalize_url,
    clean_text,
    html_to_text,
    normalize_arxiv_id,
    truncate,
    unwrap_redirect,
)

# ---------------------------------------------------------------------------
# 顶会识别
# ---------------------------------------------------------------------------

VENUE_ALIASES: list[tuple[str, list[str]]] = [
    ("NeurIPS", ["NeurIPS", "NeurIPS", "NIPS", "神经信息处理系统大会"]),
    ("ICML", ["ICML", "国际机器学习大会"]),
    ("ICLR", ["ICLR", "国际学习表征会议"]),
    ("CVPR", ["CVPR", "计算机视觉与模式识别会议"]),
    ("ICCV", ["ICCV", "国际计算机视觉大会"]),
    ("ECCV", ["ECCV", "欧洲计算机视觉会议"]),
    ("AAAI", ["AAAI"]),
    ("IJCAI", ["IJCAI"]),
    ("ACL", ["ACL"]),
    ("EMNLP", ["EMNLP"]),
    ("NAACL", ["NAACL"]),
    ("COLING", ["COLING"]),
    ("SIGIR", ["SIGIR"]),
    ("KDD", ["KDD"]),
    ("WWW", ["WWW", "TheWebConf"]),
    ("WSDM", ["WSDM"]),
    ("ICRA", ["ICRA"]),
    ("IROS", ["IROS"]),
    ("CoRL", ["CoRL"]),
    ("MICCAI", ["MICCAI"]),
    ("SIGGRAPH Asia", ["SIGGRAPH Asia"]),
    ("SIGGRAPH", ["SIGGRAPH"]),
    ("ICASSP", ["ICASSP"]),
    ("Interspeech", ["Interspeech"]),
    ("MLSys", ["MLSys"]),
    ("OSDI", ["OSDI"]),
    ("SOSP", ["SOSP"]),
    ("NSDI", ["NSDI"]),
    ("SIGCOMM", ["SIGCOMM"]),
    ("ASPLOS", ["ASPLOS"]),
    ("ISCA", ["ISCA"]),
    ("MICRO", ["MICRO"]),
    ("HPCA", ["HPCA"]),
    ("DAC", ["DAC"]),
    ("ICCAD", ["ICCAD"]),
    ("DATE", ["DATE"]),
    ("ISSCC", ["ISSCC"]),
    ("FPL", ["FPL"]),
    ("FCCM", ["FCCM"]),
    ("RTSS", ["RTSS"]),
    ("EMSOFT", ["EMSOFT"]),
    ("ICSE", ["ICSE"]),
    ("FSE", ["FSE"]),
    ("ASE", ["ASE"]),
    ("CHI", ["CHI"]),
    ("UIST", ["UIST"]),
    ("ICLR", ["ICLR"]),
]

# 像 FPGA、RSS 这种词太常见，必须带年份或明确的会议语境才算顶会。
VENUE_REQUIRES_YEAR = {"FPGA", "RSS", "WWW", "DATE", "MICRO", "CHI"}
VENUE_CONTEXT_RE = re.compile(
    r"(顶会|会议|conference|symposium|accepted|accepted at|oral|spotlight|best paper|最佳论文)",
    re.I,
)


def detect_top_venue(text: str) -> str:
    if not text:
        return ""
    text = text[:16000]
    for canonical, aliases in VENUE_ALIASES:
        for alias in aliases:
            if alias.isascii():
                pattern = rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])"
            else:
                pattern = re.escape(alias)
            for match in re.finditer(pattern, text, flags=re.I):
                window_start = max(0, match.start() - 16)
                window_end = min(len(text), match.end() + 24)
                window = text[window_start:window_end]
                context_before = text[max(0, match.start() - 60):match.end()]
                year_match = re.search(r"(20\d{2}|'?\d{2})", window)
                has_context = bool(VENUE_CONTEXT_RE.search(context_before))
                if canonical in VENUE_REQUIRES_YEAR and not year_match:
                    continue
                if has_context or year_match or canonical not in VENUE_REQUIRES_YEAR:
                    display = canonical
                    if year_match:
                        year = year_match.group(1)
                        if len(year) <= 3 and not year.startswith("20"):
                            year = "20" + year.lstrip("'")
                        display = f"{canonical} {year}"
                    return display
    return ""


# ---------------------------------------------------------------------------
# 链接提取
# ---------------------------------------------------------------------------

IGNORED_HOSTS = {
    "mp.weixin.qq.com", "weixin.qq.com", "weixin.qq.com", "res.wx.qq.com",
    "mmbiz.qpic.cn", "mmbiz.qlogo.cn", "wx.qlogo.cn", "qpic.cn",
    "github.com.cn", "wechat.com", "weibo.com", "weibo.cn", "twitter.com",
    "x.com", "facebook.com", "instagram.com", "youtube.com", "youtu.be",
    "bilibili.com", "b23.tv", "douyin.com", "xiaohongshu.com",
    "linkedin.com", "zhihu.com", "jianshu.com", "toutiao.com",
    "csdn.net", "cnblogs.com", "segmentfault.com", "juejin.cn",
    "producthunt.com", "apps.apple.com", "play.google.com",
    "gitee.com", "huggingface.co",  # HuggingFace 单独处理
}

# 这些 host 只用于判断是否为可追踪项目；某些链接仍保留为项目主页
IGNORED_PATH_PARTS = {
    "login", "signup", "settings", "notifications", "explore", "search",
    "features", "topics", "trending", "marketplace", "orgs", "enterprise",
    "pricing", "security", "collections", "events", "readme", "about",
}
GITHUB_RESERVED_OWNERS = {
    "features", "topics", "trending", "marketplace", "orgs", "login", "signup",
    "settings", "explore", "sponsors", "collections", "events", "readme",
    "about", "pricing", "security", "enterprise", "contact", "site",
}
IGNORED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".heic", ".mp4", ".mov", ".avi", ".mkv", ".mp3", ".wav", ".m4a",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".exe", ".apk", ".dmg",
}
IMAGE_HOSTS = {
    "mmbiz.qpic.cn", "mmbiz.qlogo.cn", "wx.qlogo.cn", "qpic.cn",
    "res.wx.qq.com",
}
BARE_URL_RE = re.compile(r"https?://[^\s<>\"'，。；、）】]+", re.I)
ARXIV_TEXT_RE = re.compile(r"arXiv\s*[:：]?\s*(\d{4}\.\d{4,5})(v\d+)?", re.I)
TRAILING_URL_CHARS = ".,;:!?，。；：！？）】》」』\"'<>"


def _host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _host_matches(host: str, domains: set[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def _strip_trailing_url_chars(url: str) -> str:
    return url.rstrip(TRAILING_URL_CHARS)


def _parse_github(url: str) -> tuple[str, str] | None:
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    if (parsed.hostname or "").lower() not in {"github.com", "www.github.com"}:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    if owner.lower() in GITHUB_RESERVED_OWNERS:
        return None
    if repo.lower() in IGNORED_PATH_PARTS:
        return None
    repo = re.sub(r"\.git$", "", repo)
    if not owner or not repo:
        return None
    return owner, repo


def classify_url(url: str, anchor: str = "") -> dict[str, Any] | None:
    raw_url = unwrap_redirect(url.strip())
    # 部分公众号编辑器会把中文右括号和随后的说明一起写进 href。
    before, separator, _ = raw_url.partition("）")
    canon = canonicalize_url(before if separator and "（" not in before else raw_url)
    if not canon:
        return None
    parsed = urlparse(canon)
    host = (parsed.hostname or "").lower()
    path_lower = (parsed.path or "").lower()
    if host in IMAGE_HOSTS:
        return None
    ext = "." + path_lower.rsplit(".", 1)[-1] if "." in path_lower.rsplit("/", 1)[-1] else ""
    if ext in IGNORED_EXTENSIONS:
        return None
    if _host_matches(host, IGNORED_HOSTS) and host not in {"arxiv.org", "export.arxiv.org"}:
        # 不能把 huggingface.co 的论文页丢掉；先交后续处理
        if not host.endswith("huggingface.co"):
            return None

    # arXiv
    if host in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
        m = re.search(r"/(?:abs|pdf|html)/([0-9]{4}\.[0-9]{4,5})(?:v\d+)?", path_lower)
        if not m:
            return None
        arxiv_id = normalize_arxiv_id(m.group(1))
        return {
            "kind": "arxiv",
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "raw_url": canon,
            "arxiv_id": arxiv_id,
            "anchor": clean_text(anchor)[:150],
            "priority": 0,
        }

    if host.endswith("huggingface.co"):
        m = re.search(r"/papers/([0-9]{4}\.[0-9]{4,5})", path_lower)
        if m:
            arxiv_id = normalize_arxiv_id(m.group(1))
            return {
                "kind": "arxiv",
                "url": f"https://arxiv.org/abs/{arxiv_id}",
                "raw_url": canon,
                "arxiv_id": arxiv_id,
                "anchor": clean_text(anchor)[:150],
                "priority": 0,
            }
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in {"spaces", "datasets", "models"}:
            return {
                "kind": "project",
                "url": canon,
                "anchor": clean_text(anchor)[:150],
                "priority": 4,
            }
        return None

    # GitHub repo
    gh = _parse_github(canon)
    if gh:
        owner, repo = gh
        repo_url = f"https://github.com/{owner}/{repo}"
        return {
            "kind": "repo",
            "url": repo_url,
            "raw_url": canon,
            "anchor": clean_text(anchor)[:150],
            "repo": f"{owner}/{repo}",
            "priority": 1,
        }
    if host in {"github.com", "www.github.com"}:
        # GitHub 的 features/topics/sponsors 等页面不是仓库，不要当项目主页收录
        return None

    # OpenReview / DOI / 其他论文索引页
    if host.endswith("openreview.net") and "/forum" in path_lower:
        return {
            "kind": "paper",
            "url": canon,
            "anchor": clean_text(anchor)[:150],
            "priority": 2,
            "source": "openreview",
        }
    if host.endswith("paperswithcode.com") or host.endswith("semanticscholar.org"):
        if "/paper" in path_lower:
            return {
                "kind": "paper",
                "url": canon,
                "anchor": clean_text(anchor)[:150],
                "priority": 2,
                "source": "paper-index",
            }
    if host in {"doi.org", "dx.doi.org"}:
        return {
            "kind": "paper",
            "url": canon,
            "anchor": clean_text(anchor)[:150],
            "priority": 2,
            "source": "doi",
        }

    # PDF
    if path_lower.endswith(".pdf") or "pdf" in anchor.lower() and host.endswith(("openaccess.thecvf.com", "ojs.aaai.org", "proceedings.neurips.cc")):
        return {
            "kind": "pdf",
            "url": canon,
            "anchor": clean_text(anchor)[:150],
            "priority": 2,
        }

    # 被忽略的站点（微信、社交媒体、视频等）
    if _host_matches(host, IGNORED_HOSTS):
        return None
    if any(part in path_lower for part in ("/tag/", "/category/", "/author/", "/search")):
        return None

    # 其它项目主页/技术博客
    return {
        "kind": "project",
        "url": canon,
        "anchor": clean_text(anchor)[:150],
        "priority": 4,
    }


def extract_candidates(html: str | None, text: str = "", max_projects: int = 4) -> list[dict[str, Any]]:
    """从文章 HTML 和纯文本中抽取候选论文/项目链接。"""
    found: dict[tuple[str, str], dict[str, Any]] = {}

    def add(candidate: dict[str, Any] | None) -> None:
        if not candidate:
            return
        key = (candidate["kind"], candidate["url"])
        existing = found.get(key)
        if existing:
            if candidate.get("anchor") and len(candidate["anchor"]) > len(existing.get("anchor", "")):
                existing["anchor"] = candidate["anchor"]
            return
        found[key] = candidate

    if html:
        soup = BeautifulSoup(html, "lxml")
        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            # 处理相对链接
            if href.startswith("//"):
                href = "https:" + href
            if href.startswith("/"):
                continue
            anchor = clean_text(a.get_text(" "))[:150]
            add(classify_url(href, anchor))

    if text:
        for match in BARE_URL_RE.finditer(text):
            url = _strip_trailing_url_chars(match.group(0))
            add(classify_url(url))
        for match in ARXIV_TEXT_RE.finditer(text):
            arxiv_id = normalize_arxiv_id(match.group(1))
            add(
                {
                    "kind": "arxiv",
                    "url": f"https://arxiv.org/abs/{arxiv_id}",
                    "raw_url": "",
                    "arxiv_id": arxiv_id,
                    "anchor": "",
                    "priority": 0,
                }
            )

    candidates = sorted(
        found.values(),
        key=lambda c: (int(c.get("priority", 9)), c.get("url", "")),
    )
    # 项目主页类链接易泛滥，单独限制数量
    result: list[dict[str, Any]] = []
    project_count = 0
    for cand in candidates:
        if cand["kind"] == "project":
            if project_count >= max_projects:
                continue
            project_count += 1
        result.append(cand)
    return result


def candidate_priority(candidate: dict[str, Any]) -> int:
    return int(candidate.get("priority", 9))


# ---------------------------------------------------------------------------
# 相关性与评分
# ---------------------------------------------------------------------------

PAPER_REPO_RE = re.compile(
    r"(论文|开源|代码|项目|仓库|GitHub|arXiv|arxiv|顶会|SOTA|最佳论文|oral|spotlight|"
    r"提出|发布|模型|框架|数据集|训练|推理|算法|架构|芯片|FPGA|雷达|CUDA|kernel|系统|"
    r"paper|code|open[- ]source|dataset|benchmark|model|framework)",
    re.I,
)
EXPLICIT_TITLE_RE = re.compile(
    r"(论文|开源|GitHub|arXiv|代码仓库|代码|数据集|open[- ]source|dataset)",
    re.I,
)
RESEARCH_INTENT_RE = re.compile(
    r"(论文|研究|提出|模型|方法|实验|数据集|算法|框架|SOTA|开源|代码|"
    r"benchmark|paper|code|dataset|model|framework|method|experiment)",
    re.I,
)
# 只用标题中的明确邀约判断推广。教程、赛事解读和大会论文也有阅读价值。
PROMOTION_RE = re.compile(
    r"直播预告|直播预约|报名|抢票|门票|赠书|赠新书|赠票|抽奖|招募|招聘|"
    r"限时免费|限时优惠|优惠券|领红包|开课了|组队学习|开营|招生|"
    r"嘉宾.{0,6}(?:揭晓|公布)|议程发布|活动推荐|明日启幕|漫展又来了|聚会来了|参会指南|"
    r"读书会.{0,8}(?:第.{1,4}期|特别活动)|暑期学校|赛事预告|大赛.{0,8}赛道",
    re.I,
)
READING_TOPIC_RE = re.compile(
    r"教程|指南|攻略|实战|实践|入门|详解|解析|综述|评测|测评|复盘|访谈|"
    r"架构|芯片|嵌入式|单片机|硬件|电路|算法|机器人|智能体|插件|"
    r"FPGA|MCU|SoC|DDR|SLAM|JTAG|Agent|tutorial|benchmark",
    re.I,
)


def analyze_relevance(
    account: Any,
    title: str,
    summary: str,
    text: str,
    candidates: list[dict[str, Any]],
    extra_text: str = "",
) -> dict[str, Any]:
    kinds = {c["kind"] for c in candidates}
    paper_candidates = [c for c in candidates if c["kind"] in {"arxiv", "paper"}]
    repo_candidates = [c for c in candidates if c["kind"] == "repo"]
    project_candidates = [c for c in candidates if c["kind"] == "project"]
    pdf_candidates = [c for c in candidates if c["kind"] == "pdf"]
    has_paper = bool(paper_candidates)
    has_repo = bool(repo_candidates)
    has_pdf = bool(pdf_candidates)
    combined_short = f"{title}\n{summary}"
    # 顶会名只从标题和摘要判断；正文里的引用、参考文献、活动嘉宾介绍很容易误报
    venue = detect_top_venue(combined_short)
    ad_like = bool(PROMOTION_RE.search(title))
    research_intent = bool(RESEARCH_INTENT_RE.search(f"{title}\n{summary}\n{text[:800]}"))
    combined = f"{title}\n{summary}\n{text[:5000]}\n{extra_text[:1000]}"
    title_signals = len(PAPER_REPO_RE.findall(combined_short))
    body_signals = len(PAPER_REPO_RE.findall(combined[:8000]))
    explicit_title = bool(EXPLICIT_TITLE_RE.search(title))

    qualifies = False
    score = 0.0
    reasons: list[str] = []
    if ad_like:
        qualifies = False
        score = 0.0
        reasons.append("活动邀约或推广")
    elif has_paper or has_repo or has_pdf:
        qualifies = True
        base = 4.0 + (2.0 if has_paper else 0.0) + (2.0 if has_repo else 0.0) + (0.8 if has_pdf else 0.0)
        score = base + min(len(project_candidates), 2) * 0.3 + min(title_signals, 4) * 0.3
        if has_paper:
            reasons.append("论文链接")
        if has_repo:
            reasons.append("开源项目链接")
        if has_pdf and not has_paper:
            reasons.append("PDF 链接")
    elif venue and research_intent:
        qualifies = True
        score = 4.4 + min(title_signals, 3) * 0.5
        reasons.append("顶会线索")
    elif explicit_title:
        qualifies = True
        score = 2.1 + min(title_signals, 3) * 0.4
        reasons.append("标题含论文/开源信号")
    elif READING_TOPIC_RE.search(title) or len(text.strip()) >= 120 or len(summary.strip()) >= 40:
        # 订阅源本身已由读者挑选。没有资源链接的技术解读、新闻、长文也可阅读。
        qualifies = True
        score = 2.0 + min(title_signals, 3) * 0.2
        reasons.append("拓展阅读")

    if qualifies:
        score += float(getattr(account, "weight", 1.0) or 1.0)
        if venue:
            score += 1.3
            reasons.append(venue)
        if len(text) > 1200:
            score += 0.2
    else:
        score = min(1.0, title_signals * 0.15 + body_signals * 0.03)

    tags: list[str] = []
    if has_paper:
        tags.append("论文")
    if has_repo:
        tags.append("开源")
    if has_pdf and not (has_paper or has_repo):
        tags.append("PDF")
    if venue:
        tags.append(venue)
    for tag in getattr(account, "tags", []) or []:
        if tag in {"开源", "论文", "代码"}:
            continue
        if tag and tag not in tags and len(tags) < 6:
            tags.append(str(tag))

    return {
        "qualifies": qualifies,
        "score": round(score, 2),
        "top_venue": venue,
        "tags": tags,
        "has_paper": has_paper,
        "has_repo": has_repo,
        "has_pdf": has_pdf,
        "reasons": reasons,
        "candidates": candidates,
        "candidate_kinds": sorted(kinds),
    }


# ---------------------------------------------------------------------------
# 摘要
# ---------------------------------------------------------------------------

AD_MARKERS = re.compile(
    r"(关注(我们|公众号)|扫码|长按识别|星标|交流群|二维码|课程|报名|直播|视频号|知识星球|"
    r"往期推荐|推荐阅读|点击(阅读|关注|蓝字)|版权|侵权|商务合作|广告|优惠|购买|粉丝|"
    r"转载(自|来源)|投稿|抽奖|红包|讲座|训练营|学习资料|免费领取)"
)
CONTENT_MARKERS = re.compile(
    r"(提出|方法|模型|框架|论文|开源|代码|实验|结果|提升|性能|数据集|训练|推理|算法|机制|"
    r"系统|架构|部署|效率|精度|设计|硬件|芯片|雷达|FPGA|学习|生成|优化|对比|SOTA|"
    r"功能|基准|方向|综述|"
    r"propose|present|method|model|framework|experiment|result|dataset|benchmark|"
    r"accuracy|performance|open[- ]source|code|training|inference)",
    re.I,
)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])\s*|\n+")
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|％|倍|×|x|ms|fps|FPS|GB|TB|B|M|K)", re.I)


def _normalize_for_overlap(text: str) -> str:
    return re.sub(r"[\s，。；、,.;:：!?！？]+", "", text or "")


def _bigram_similarity(a: str, b: str) -> float:
    a = _normalize_for_overlap(a)
    b = _normalize_for_overlap(b)
    if len(a) < 4 or len(b) < 4:
        return 0.0
    ga = {a[i:i + 2] for i in range(len(a) - 1)}
    gb = {b[i:i + 2] for i in range(len(b) - 1)}
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def _is_near_duplicate(a: str, b: str) -> bool:
    a_norm = _normalize_for_overlap(a)
    b_norm = _normalize_for_overlap(b)
    if not a_norm or not b_norm:
        return False
    if a_norm in b_norm or b_norm in a_norm:
        return True
    ga = {a_norm[i:i + 2] for i in range(len(a_norm) - 1)}
    gb = {b_norm[i:i + 2] for i in range(len(b_norm) - 1)}
    if not ga or not gb:
        return False
    return len(ga & gb) / min(len(ga), len(gb)) > 0.6


def clean_body_text(text: str) -> str:
    if not text:
        return ""
    lines = []
    for line in text.splitlines():
        line = clean_text(line)
        if not line:
            continue
        if len(line) <= 2:
            continue
        if AD_MARKERS.search(line) and len(line) < 60 and not CONTENT_MARKERS.search(line):
            continue
        lines.append(line)
    return "\n".join(lines)


def extract_sentences(text: str) -> list[str]:
    text = clean_body_text(text)
    sentences: list[str] = []
    for part in SENTENCE_SPLIT_RE.split(text):
        part = clean_text(part)
        if len(part) < 12 or len(part) > 280:
            continue
        sentences.append(part)
    return sentences


def summarize_article(
    title: str,
    feed_summary: str,
    text: str,
    *,
    max_chars: int = 260,
) -> str:
    """基于标题摘要和正文的抽取式摘要，不依赖外部模型。"""
    title = clean_text(title)
    feed_summary = clean_text(feed_summary or "")
    if AD_MARKERS.search(feed_summary) and len(feed_summary) < 60:
        feed_summary = ""
    parts: list[str] = []
    if 12 <= len(feed_summary) <= 170:
        parts.append(feed_summary)

    feed_summary_is_enough = bool(parts and len(feed_summary) >= 32 and CONTENT_MARKERS.search(feed_summary))
    sentences = [] if feed_summary_is_enough else extract_sentences(text)
    if sentences:
        scored: list[tuple[float, int, str]] = []
        max_position = max(8, min(len(sentences), 30))
        for idx, sentence in enumerate(sentences[:max_position]):
            if len(sentence) < 18:
                continue
            if any(_is_near_duplicate(sentence, p) for p in parts):
                continue
            score = 0.0
            score += min(4, len(CONTENT_MARKERS.findall(sentence))) * 1.15
            score += min(3, len(NUMBER_RE.findall(sentence))) * 0.7
            score += max(0.0, 2.2 - idx * 0.18)
            if 35 <= len(sentence) <= 130:
                score += 0.7
            if len(sentence) > 180:
                score -= 0.8
            if AD_MARKERS.search(sentence):
                score -= 2.0
            if sentence.startswith(("论文", "项目", "代码", "开源", "论文链接", "GitHub")):
                score += 0.8
            if re.match(r"^[\w\s\-./:#]+$", sentence) and len(sentence) < 50:
                # URL、英文标题、作者列表通常信息密度低
                score -= 1.5
            scored.append((score, idx, sentence))

        scored.sort(key=lambda x: x[0], reverse=True)
        selected: list[tuple[int, str]] = []
        used = len(" ".join(parts))
        for score, idx, sentence in scored:
            if score <= 0.4:
                break
            if len(selected) >= 2:
                break
            if used + len(sentence) > max_chars - 10:
                continue
            selected.append((idx, sentence))
            used += len(sentence)
        selected.sort()
        max_extra = 1 if parts else 2
        for _, sentence in selected[:max_extra]:
            if any(_is_near_duplicate(sentence, p) for p in parts):
                continue
            parts.append(sentence)

    if not parts:
        if sentences:
            parts.append(sentences[0])
        elif feed_summary:
            parts.append(feed_summary)
        else:
            parts.append(f"来自《{title}》的文章。")

    summary = " ".join(parts).strip()
    summary = re.sub(r"\s+", " ", summary)
    return truncate(summary, max_chars)


def summarize_abstract(abstract: str, max_chars: int = 300) -> str:
    abstract = clean_text(abstract)
    if not abstract:
        return ""
    sentences = []
    for sentence in re.split(r"(?<=[.!?])\s+", abstract):
        sentence = sentence.strip()
        if len(sentence) > 15:
            sentences.append(sentence)
        if len(" ".join(sentences)) >= max_chars - 40:
            break
    return truncate(" ".join(sentences) or abstract, max_chars)


def summarize_repo(description: str, readme_text: str, topics: list[str] | None = None, max_chars: int = 240) -> str:
    description = clean_text(description or "")
    parts: list[str] = []
    if description and description.lower() not in {"none", "null"}:
        parts.append(description)
    if topics:
        topic_text = " / ".join(t for t in topics[:5] if t)
        if topic_text and len(" ".join(parts)) < max_chars * 0.6:
            parts.append(f"主题: {topic_text}")
    if readme_text:
        # README 取前几个有意义的非标题段落
        blocks = re.split(r"\n\s*\n", clean_text(readme_text))
        for block in blocks:
            block = re.sub(r"^#+\s*", "", block).strip()
            block = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", block)
            block = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", block)
            if len(block) < 35 or len(block) > 450:
                continue
            if block.lower().startswith(("http", "badge", "<", "```")):
                continue
            if any(x in block for x in ("<!--", "license", "contributing", "installation")):
                continue
            parts.append(block)
            break
    return truncate(" ".join(parts) if parts else "开源项目", max_chars)
