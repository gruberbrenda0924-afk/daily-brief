#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Daily reading and short-video discovery pipeline. Standard-library only."""
import argparse
import datetime as dt
import gzip
import hashlib
import html
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIGEST_DIR, STATE_DIR = ROOT / "digests", ROOT / "state"
SEEN_FILE, TRANS_FILE = STATE_DIR / "seen.json", STATE_DIR / "translations.json"
UA = "Mozilla/5.0 (compatible; DailyBrief/2.0; +https://github.com/)"
MAX_BODY_CHARS = 18000

class ArticleParser(HTMLParser):
    """Conservative article-text extractor; deliberately records uncertainty."""
    SKIP = {"script", "style", "nav", "footer", "header", "aside", "noscript", "svg", "form"}
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.in_article = False
        self.container_depth = 0
        self.capture = False
        self.capture_in_container = False
        self.buf = []
        self.paragraphs = []
        self.container_paragraphs = []
        self.meta = {}
        self.title_parts = []
        self.in_title = False
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key in {"og:title", "og:description", "description", "twitter:description"}:
                self.meta[key] = a.get("content", "")
        if tag in self.SKIP:
            self.skip += 1
        if tag in {"article", "main"}:
            self.container_depth += 1
            self.in_article = True
        if tag == "title":
            self.in_title = True
        if tag in {"p", "h1", "h2", "h3", "blockquote", "li"} and not self.skip:
            self.capture = True
            self.capture_in_container = self.container_depth > 0
            self.buf = []
    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self.in_title = False
        if tag in {"p", "h1", "h2", "h3", "blockquote", "li"} and self.capture:
            value = clean_text(" ".join(self.buf))
            if len(value) >= 45:
                self.paragraphs.append(value)
                if self.capture_in_container:
                    self.container_paragraphs.append(value)
            self.capture = False
            self.capture_in_container = False
            self.buf = []
        if tag in {"article", "main"} and self.container_depth:
            self.container_depth -= 1
            self.in_article = self.container_depth > 0
    def handle_data(self, data):
        if self.skip:
            return
        if self.capture:
            self.buf.append(data)
        if self.in_title:
            self.title_parts.append(data)

def clean_text(value):
    value = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", value).strip()

def fetch(url, timeout=20, limit=2_000_000):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/rss+xml,application/atom+xml,application/xml,*/*",
        "Accept-Language": "en-US,en;q=0.8"
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raw = raw[:limit]
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return raw, response.headers.get_content_type()

def parse_date(value):
    if not value:
        return None
    try:
        return parsedate_to_datetime(value.strip()).astimezone(dt.timezone.utc)
    except Exception:
        try:
            parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
        except Exception:
            return None

def local(tag):
    return tag.rsplit("}", 1)[-1].lower()

def parse_feed(raw, base_url=""):
    root = ET.fromstring(raw.decode("utf-8", "ignore").lstrip("\ufeff"))
    items = []
    for element in root.iter():
        if local(element.tag) not in {"item", "entry"}:
            continue
        item = {"title": "", "link": "", "date": None, "summary": ""}
        for child in element:
            name = local(child.tag)
            value = clean_text(" ".join(child.itertext()))
            if name == "title":
                item["title"] = value
            elif name == "link":
                href = child.get("href") or value
                href = urllib.parse.urljoin(base_url, href.strip()) if href else ""
                if href.startswith("http") and not item["link"]:
                    item["link"] = href
            elif name in {"pubdate", "published", "updated", "date", "created"} and item["date"] is None:
                item["date"] = parse_date(value)
            elif name in {"description", "summary", "content", "encoded"} and not item["summary"]:
                item["summary"] = value[:2400]
        if item["title"] and item["link"]:
            items.append(item)
    return items

def load_config():
    feeds = json.loads((ROOT / "feeds.json").read_text("utf-8"))
    topics = json.loads((ROOT / "topics.json").read_text("utf-8"))
    return feeds, topics["topics"], topics.get("exclusion_signals", {})

def is_metadata_title(title):
    low = (title or "").strip().lower()
    signals = json.loads((ROOT / "topics.json").read_text("utf-8")).get("exclusion_signals", {})
    return any(low.startswith(x.lower()) for x in signals.get("metadata_titles", []))

def is_obvious_list_title(title):
    low = (title or "").lower()
    signals = json.loads((ROOT / "topics.json").read_text("utf-8")).get("exclusion_signals", {})
    return any(x.lower() in low for x in signals.get("obvious_list_titles", []))

def count_hits(text, words):
    low = (text or "").lower()
    return sum(1 for word in words if word.lower() in low)

def is_editorially_excluded(item, exclusion_signals=None):
    exclusion_signals = exclusion_signals or {}
    title = (item.get("title") or "").lower()
    summary = (item.get("summary") or "").lower()
    for term in exclusion_signals.get("editorial_title_exclusions", []):
        if term.lower() in title:
            return True
    combined = title + " " + summary
    return any(term.lower() in combined for term in exclusion_signals.get("roundup_signals", []))

def classify_article(item, topics, exclusion_signals=None):
    title = item.get("title", "")
    if exclusion_signals is None:
        try:
            exclusion_signals = json.loads((ROOT / "topics.json").read_text("utf-8")).get("exclusion_signals", {})
        except Exception:
            exclusion_signals = {}
    if is_editorially_excluded(item, exclusion_signals):
        return {"primary": None, "topics": [], "reason": "editorial_exclusion"}
    if is_metadata_title(title) or is_obvious_list_title(title):
        return {"primary": None, "topics": [], "reason": "metadata_or_list"}
    text = " ".join([title, item.get("summary", ""), item.get("content", "")])
    ranked = []
    for topic in topics:
        high_terms = topic.get("high", [])
        matched_high = [term for term in high_terms if term.lower() in text.lower()]
        high = len(matched_high)
        weak = count_hits(text, topic.get("weak", []))
        # A specific multi-word phrase can establish a theme. Generic one-word
        # matches need a second independent high signal; weak terms never qualify alone.
        specific_phrase = any(" " in term.strip() for term in matched_high)
        strong_singletons = {"menopause", "poetry", "self-worth", "self-compassion", "grief", "loneliness"}
        qualifies = specific_phrase or len(matched_high) >= 2 or any(
            term.lower() in strong_singletons for term in matched_high
        )
        score = high * 4 + min(weak, 3) * 0.6
        if qualifies:
            ranked.append((score, high, topic["topic"]))
    ranked.sort(reverse=True)
    if not ranked:
        # Weak-only matches are useful as secondary hints, never enough to set a primary.
        return {"primary": None, "topics": [], "reason": "weak_signals_only"}
    selected = [x[2] for x in ranked if x[0] >= max(4, ranked[0][0] * 0.45)]
    primary = ranked[0][2]
    # A culture-first editorial piece stays in culture even if it mentions women.
    culture = "文化、阅读与思想评论"
    if culture in [x[2] for x in ranked] and re.search(
        r"\b(literary|literature|novel|poetry|adaptation|book review|cultural criticism|jane austen)\b",
        title.lower()
    ):
        primary = culture
        selected = [culture] + [x for x in selected if x != culture]
    return {"primary": primary, "topics": selected[:4], "reason": "high_signal"}

def extract_body(item):
    try:
        raw, _ = fetch(item["link"])
        text = raw.decode("utf-8", "replace")
        parser = ArticleParser()
        parser.feed(text)
        paragraphs = parser.container_paragraphs or parser.paragraphs
        body = "\n".join(paragraphs)
        desc = parser.meta.get("og:description") or parser.meta.get("description") or ""
        if len(body) >= 1400:
            status = "full"
        elif len(body) >= 350:
            status = "partial"
        elif desc:
            body = (desc + "\n" + body).strip()
            status = "partial" if len(body) >= 350 else "rss_only"
        else:
            status = "rss_only"
        item["content"] = body[:MAX_BODY_CHARS]
        item["fetch_status"] = status
        item["page_title"] = clean_text(" ".join(parser.title_parts)) or parser.meta.get("og:title", "")
    except Exception as exc:
        item["content"] = ""
        item["fetch_status"] = "failed"
        item["fetch_error"] = type(exc).__name__
    return item

def split_sentences(text):
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z“\"'])", text or "")
    return [p.strip() for p in parts if len(p.strip()) >= 70]

def derive_fields(item, topics):
    classification = classify_article(item, topics)
    item.update(classification)
    content = item.get("content") or ""
    sentences = split_sentences(content)
    # Extraction candidates are explicitly not verified claims.
    item["key_sentences"] = sentences[:5]
    item["thesis_candidates"] = sentences[:3]
    item["verified_thesis"] = None
    item["analysis_status"] = "not_llm_verified"
    return item

def score_item(item, source_weight=1.0, kind="媒体报道", now=None, max_age=30):
    now = now or dt.datetime.now(dt.timezone.utc)
    text = " ".join([item.get("title", ""), item.get("summary", ""), item.get("content", "")])
    age = None
    if item.get("date"):
        age = max(0.0, (now - item["date"]).total_seconds() / 86400)
        if age > max_age:
            return None
    core = count_hits(text, ["midlife", "middle age", "women", "woman", "caregiving", "menopause", "retirement", "aging parents", "career change", "career transition", "career loss", "career identity", "loneliness", "friendship", "self-worth", "self-compassion", "grief", "empty nest", "adult children", "later life"])
    emotion = count_hits(text, ["grief", "regret", "anxiety", "fear", "shame", "guilt", "loss", "belonging", "self-worth", "self-compassion", "loneliness", "isolation", "burnout", "identity crisis", "life satisfaction"])
    evidence = count_hits(text, ["study", "research", "survey", "data", "experiment", "analysis", "evidence", "found that"])
    argument = count_hits(text, ["because", "however", "therefore", "although", "in contrast", "suggests", "argues"])
    scene = count_hits(text, ["workplace", "caregiving", "aging parents", "adult children", "school pickup", "commute", "walking", "park", "train", "supermarket", "morning routine", "daily routine", "friendship", "conversation", "household"])
    source_score = {"学术研究": 8.0, "调查数据": 8.0, "媒体报道": 6.0, "个人观点": 5.0}.get(kind, 5.0)
    recency = 5.0 if age is None else max(0.0, 10.0 - age / max_age * 10)
    cognition = min(10.0, 2.0 + evidence * 0.8 + argument * 0.5 + (1.0 if len(item.get("content", "")) > 1200 else 0))
    audience = min(10.0, core * 1.2 + emotion * 0.6)
    video = min(10.0, argument * 0.8 + scene * 0.6 + emotion * 0.4 + (1.5 if len(item.get("content", "")) > 900 else 0))
    resonance = min(10.0, core * 1.2 + emotion * 0.8 + 1.0)
    spread = min(10.0, scene * 0.8 + argument * 0.5 + recency * 0.3)
    legacy = round(resonance * .4 + cognition * .35 + spread * .25, 2)
    item.update({
        "scores": {"legacy_three_dimension": legacy, "source_credibility": source_score,
                   "cognitive_value": round(cognition, 1), "audience_relevance": round(audience, 1),
                   "video_expression": round(video, 1)},
        "score": legacy, "age_days": None if age is None else round(age, 1),
        "source_weight": source_weight
    })
    return item

def is_video_candidate(item, exclusion_signals=None):
    exclusion_signals = exclusion_signals or {}
    text = " ".join([item.get("title", ""), item.get("summary", ""), item.get("content", "")]).lower()
    # Match exclusion phrases as whole words/phrases. Substring matching made
    # harmless words such as "toward" trigger the political keyword "war".
    for term in exclusion_signals.get("video_exclusions", []):
        pattern = r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])"
        if re.search(pattern, text):
            return False
    scores = item.get("scores", {})
    return bool(item.get("primary")) and (
        scores.get("audience_relevance", 0) >= exclusion_signals.get("video_min_audience_relevance", 4.0)
        and scores.get("video_expression", 0) >= exclusion_signals.get("video_min_expression", 3.0)
    )

def translate(text, cache):
    if not text:
        return ""
    key = hashlib.sha1(text.strip().lower().encode("utf-8")).hexdigest()[:20]
    if key in cache:
        return cache[key]
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t&q=" + urllib.parse.quote(text[:1200])
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8", "ignore"))
        result = "".join(part[0] for part in (data[0] or []) if part and part[0])
        if result and re.search(r"[\u4e00-\u9fff]", result):
            cache[key] = result
            return result
    except Exception:
        pass
    return ""

def select_diverse(items, limit, key, per_source=2):
    out, source_counts, used = [], {}, set()
    for item in items:
        link = item["link"]
        if link in used or source_counts.get(item["source"], 0) >= per_source:
            continue
        out.append(item)
        used.add(link)
        source_counts[item["source"]] = source_counts.get(item["source"], 0) + 1
        if len(out) >= limit:
            break
    return out

def render_md(today, reading, video, watch, report):
    """Render a low-burden video-topic briefing; do not create a reading backlog."""
    lines = [
        f"# 观自在の闲里拾趣 · 视频号选题情报 {today}", "",
        f"今日自动检查 {report['total']} 个信息源，成功 {report['ok']} 个；筛出 {len(video)} 条可进一步评估的选题。", "",
        "> 这份日报不是阅读清单。系统先替你抓取、初筛和提炼；你只需判断选题是否有兴趣。原文观点尚未经过大模型/人工核实，引用研究、数据或结论前必须核对原文。", "",
        "## 今日值得考虑的选题", ""
    ]
    if not video:
        lines += ["今天没有达到基本质量要求的选题，暂不推荐。宁可空缺，也不拿宏大新闻、泛知识或牵强关联凑数。", "",
                  "## 本次筛选情况", "",
                  f"- 阅读候选池：{len(reading)} 条（仅作系统内部筛选，不要求逐篇阅读）",
                  f"- 正文抓取尝试：{report['body_attempted']} 篇",
                  "- 视频候选：0 条；建议明天继续观察，不需要额外补读文章。", ""]
    for i, item in enumerate(video, 1):
        title = item.get("zh_title") or item["title"]
        date = item.get("date")
        date_label = date.date().isoformat() if date else "日期未提供"
        summary = item.get("zh_summary") or item.get("summary") or "RSS未提供摘要"
        sentences = item.get("key_sentences", [])[:2]
        topic_questions = {
            "人生与个人成长": "当一个人进入人生转折期，真正需要重新判断的是什么？",
            "女性成长与现实生活": "这个现象如何影响普通女性的日常选择与自我价值？",
            "社会现象与生活观察": "一个看似个人的生活现象，背后是否存在更大的社会变化？",
            "心理学哲学与认知": "这个心理机制如何解释我们熟悉的一种情绪或行为？",
            "生活方式与精神生活": "一种日常生活实践，为什么会影响人的精神状态？",
            "文化、阅读与思想评论": "这篇作品或文化现象，能帮助我们重新理解什么现实问题？"
        }
        lines += [
            f"### {i}. {title}", "",
            f"- 原文标题：{item['title']}",
            f"- 来源与时间：{item['source']}｜{date_label}｜正文状态：{item.get('fetch_status', 'rss_only')}",
            f"- 选题方向：{item.get('primary') or '待人工判断'}",
            f"- 内容提要：{summary}",
            f"- 原文线索：{'；'.join(sentences) if sentences else '正文关键句未能可靠提取，需打开原文核对。'}",
            f"- 视频切入问题：{topic_questions.get(item.get('primary'), '这篇文章提出了什么与普通人生活相关、值得讨论的问题？')}",
            "- 表达建议：从一个真实生活场景切入，解释一个观点；避免照搬文章或堆砌知识。",
            f"- 初筛参考：受众关联 {item['scores']['audience_relevance']} / 视频表达 {item['scores']['video_expression']} / 来源可信度 {item['scores']['source_credibility']}",
            "- 核实状态：程序提取线索，未完成事实与观点核实；不要将提要直接当作原文结论。",
            f"- 原文链接：{item['link']}", ""
        ]
    lines += ["## 你只需要做一件事", "",
              "看标题和视频切入问题，选出你真正有感触的一条即可。无需为了日报读完其他文章；选中后再让 ChatGPT 深读原文、核查观点，并整理成约30—60秒的个人口播稿。", "",
              "## 系统运行记录", "",
              f"- 信息源：{report['ok']}/{report['total']} 成功",
              f"- RSS候选命中：{report['hits']} 条",
              f"- 正文抓取尝试：{report['body_attempted']} 篇",
              f"- 内部阅读池：{len(reading)} 条（不作为用户阅读任务）", ""]
    for detail in report["detail"]:
        lines.append(f"- {detail['name']}：{detail['status']}；RSS {detail['fetched']} 篇")
    lines.append("")
    return "\n".join(lines)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--fetch-limit", type=int, default=30)
    parser.add_argument("--max-age", type=float, default=30)
    parser.add_argument("--no-seen", action="store_true")
    parser.add_argument("--no-translate", action="store_true")
    args = parser.parse_args()
    feeds, topics, _ = load_config()
    now = dt.datetime.now(dt.timezone.utc)
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()
    seen = {}
    if not args.no_seen and SEEN_FILE.exists():
        try: seen = json.loads(SEEN_FILE.read_text("utf-8"))
        except Exception: pass
    pool, watch, seen_links = [], [], set()
    report = {"total": len(feeds), "ok": 0, "hits": 0, "body_attempted": 0, "detail": []}
    for feed in feeds:
        name = feed.get("name", "Unknown")
        try:
            raw, _ = fetch(feed["url"])
            items = parse_feed(raw, feed.get("base") or feed["url"])
            status = "ok"
            report["ok"] += 1
        except Exception as exc:
            items, status = [], f"failed: {type(exc).__name__}"
        hit = 0
        for item in items:
            key = item["link"].split("?")[0]
            if key in seen_links or key in seen:
                continue
            seen_links.add(key)
            item.update({"source": name, "kind": feed.get("kind", "媒体报道"),
                         "source_weight": float(feed.get("weight", 1)), "pool": feed.get("pool", "daily")})
            classification = classify_article(item, topics)
            if classification["primary"] is None:
                continue
            if item.get("date") and (now - item["date"]).total_seconds() > args.max_age * 86400:
                continue
            item.update(classification)
            item["fetch_status"] = "rss_only"
            item["content"] = ""
            if item["pool"] == "watch":
                watch.append(item)
            else:
                pool.append(item)
            hit += 1
        report["hits"] += hit
        report["detail"].append({"name": name, "status": status, "fetched": len(items), "hit": hit})
        print(f"[{status}] {name}: {len(items)} RSS items, {hit} candidates")
    pool.sort(key=lambda x: (x.get("source_weight", 1), x.get("date") or dt.datetime.min.replace(tzinfo=dt.timezone.utc)), reverse=True)
    # First-pass candidates get body retrieval; failed retrieval never removes an article.
    for item in pool[:max(0, args.fetch_limit)]:
        extract_body(item)
        derive_fields(item, topics)
        report["body_attempted"] += 1
    for item in pool[max(0, args.fetch_limit):]:
        derive_fields(item, topics)
    scored = [score_item(item, item.get("source_weight", 1), item.get("kind", "媒体报道"), now, args.max_age)
              for item in pool]
    # Re-check after body extraction: article text may reveal a roundup or off-topic subject
    # that was not visible in the RSS title/summary.
    scored = [item for item in scored if item and item.get("primary")]
    reading_pool = sorted([x for x in scored if x], key=lambda x: (
        x["scores"]["cognitive_value"] * .55 + x["scores"]["source_credibility"] * .25 + x["source_weight"] * .2,
        x["age_days"] if x["age_days"] is not None else 999), reverse=True)
    reading = select_diverse(reading_pool, args.top, "reading")
    # Video list is a separate second-stage shortlist, not the same top-N pool.
    exclusion_signals = load_config()[2]
    video_pool = [x for x in reading_pool if is_video_candidate(x, exclusion_signals)]
    video_pool.sort(key=lambda x: x["scores"]["audience_relevance"] * .4
                    + x["scores"]["video_expression"] * .6, reverse=True)
    video = select_diverse(video_pool, min(3, len(video_pool)), "video", per_source=1)
    watch_out = []
    for item in watch:
        extract_body(item)
        derive_fields(item, topics)
        result = score_item(item, item.get("source_weight", 1), item.get("kind", "学术研究"), now, args.max_age)
        if result:
            watch_out.append(result)
    cache = {}
    if TRANS_FILE.exists():
        try: cache = json.loads(TRANS_FILE.read_text("utf-8"))
        except Exception: pass
    if not args.no_translate:
        for item in {x["link"]: x for x in reading + video}.values():
            item["zh_title"] = translate(item["title"], cache)
            item["zh_summary"] = translate(item.get("summary", "")[:700], cache)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    TRANS_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), "utf-8")
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"date": today, "generated": now.isoformat(), "report": report,
               "reading_candidates": reading, "video_candidates": video, "watch_candidates": watch_out,
               "schema_version": 2}
    (DIGEST_DIR / f"{today}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), "utf-8")
    (DIGEST_DIR / f"{today}.md").write_text(render_md(today, reading, video, watch_out, report), "utf-8")
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=45)).isoformat()
    for item in reading:
        seen[item["link"].split("?")[0]] = today
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    SEEN_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=2), "utf-8")
    files = sorted([p.stem for p in DIGEST_DIR.glob("*.md") if p.stem != "index"], reverse=True)
    (DIGEST_DIR / "index.md").write_text("# 选题日报归档\n\n" + "\n".join(f"- [{d}]({d}.md)" for d in files[:120]) + "\n", "utf-8")
    print(f"Done: {len(reading)} reading candidates; {len(video)} video candidates; {len(watch_out)} watch items.")
    return 0

if __name__ == "__main__":
    sys.exit(main())
