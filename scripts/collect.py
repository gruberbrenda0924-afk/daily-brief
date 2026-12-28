#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''
每日选题采集器（只用标准库，GitHub Actions 上零依赖运行）

流程：拉取 feeds.json 里所有 RSS/Atom -> 去重 -> 按 topics.json 打分 -> 输出
   digests/YYYY-MM-DD.md   当天选题日报（人读）
   digests/YYYY-MM-DD.json 当天结构化数据（给下游用）
   state/seen.json         已出现过的链接，避免重复推荐

用法：
   python scripts/collect.py               生成今天的日报
   python scripts/collect.py --top 30      每天多推几条
   python scripts/collect.py --max-age 14  只保留最近 14 天
   python scripts/collect.py --no-seen     忽略历史去重（调试用）
'''

import argparse
import datetime as dt
import gzip
import html
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIGEST_DIR = ROOT / 'digests'
STATE_DIR = ROOT / 'state'
SEEN_FILE = STATE_DIR / 'seen.json'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/122 Safari/537.36')

HOOKS = re.compile(
    r'(why |how |secret|science of|truth about|case for|case against|'
    r'what we get wrong|nobody|the end of|is over|actually|really|myth|'
    r'better way|hard truth|what .* taught me|i tried|in defence of|in defense of)',
    re.I)

# 每个选题方向的短视频结构建议（改文案时直接照抄一个骨架）
ANGLES = {
    '人生选择与意义': '「一个具体的人生岔路口 → 我当时怎么想的 → 换个视角会怎样」',
    '工作与生活': '「先给一个极端场景 → 数据/研究打脸常识 → 一条今晚就能做的动作」',
    '个人成长': '「别急着讲方法，先讲你失败的第一次 → 再给可复用的三步」',
    '心理与情绪': '「用第二人称描述身体感受 → 命名这种情绪 → 给一个不鸡汤的解释」',
    '领导力': '「一个下属视角的小故事 → 管理者的隐性代价 → 反直觉的一条原则」',
    '哲学与智慧': '「一个日常困惑 → 两千年前的相似回答 → 翻译成今天就成立的结论」',
    '人性与行为': '「反常识实验 → 我们为什么会上当 → 生活里的三个瞬间」',
    '幸福与关系': '「拆掉一个流行说法 → 长期研究怎么说 → 一个很小的关系练习」',
    '衰老与死亡': '「一个具体的长辈/老人细节 → 研究结论 → 对还年轻的我们意味着什么」',
    '社会观察': '「一个你身边的现象 → 它其实是结构问题 → 个人能做的边界在哪」',
    '金钱与阶层': '「先讲钱带来的一个具体尴尬 → 阶层如何塑造选择 → 一句不说教的结论」',
    '自我与身份': '「一个人设崩塌的时刻 → 身份是怎么被外部定义的 → 如何收回定义权」',
}
FALLBACK_ANGLE = '「具体场景 → 反常识结论 → 可执行的一步」'


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Accept': 'application/rss+xml, application/atom+xml, application/xml, text/xml, */*',
        'Accept-Language': 'en-US,en;q=0.9',
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if r.headers.get('Content-Encoding', '').lower() == 'gzip':
            raw = gzip.decompress(raw)
        return raw


def local(tag):
    return tag.rsplit('}', 1)[-1].lower()


def flat(e):
    return re.sub(r'\\s+', ' ', ''.join(e.itertext())).strip()


def strip_html(s):
    s = re.sub(r'<(script|style)[^>]*>.*?</\\1>', ' ', s, flags=re.S | re.I)
    s = re.sub(r'<[^>]+>', ' ', s)
    s = html.unescape(s)
    return re.sub(r'\\s+', ' ', s).strip()


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        return parsedate_to_datetime(s).astimezone(dt.timezone.utc)
    except Exception:
        pass
    t = s.replace('Z', '+00:00')
    t = re.sub(r'(\\.\\d{2})\\d+', r'\\1', t)  # 有些源给 6 位小数秒
    try:
        d = dt.datetime.fromisoformat(t)
        if d.tzinfo:
            return d.astimezone(dt.timezone.utc)
        return d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def parse_feed(raw, base_url=''):
    text = raw.decode('utf-8', 'ignore')
    text = re.sub(r'[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f]', '', text)
    text = text.lstrip('\\ufeff').strip()
    root = ET.fromstring(text)

    items = []
    for el in root.iter():
        if local(el.tag) not in ('item', 'entry'):
            continue
        d = {'title': '', 'link': '', 'date': None, 'summary': '', 'tags': []}
        for c in el:
            n = local(c.tag)
            if n == 'title':
                d['title'] = strip_html(flat(c))
            elif n == 'link':
                href = c.get('href') or flat(c)
                if href:
                    # 有些源（如 HBR）只给相对路径，需要拼成绝对链接
                    href = urllib.parse.urljoin(base_url, href.strip())
                if href.startswith('http') and not d['link']:
                    d['link'] = href
            elif n in ('pubdate', 'published', 'updated', 'date', 'created'):
                if d['date'] is None:
                    d['date'] = parse_date(flat(c))
            elif n in ('description', 'summary', 'content', 'encoded'):
                if not d['summary']:
                    d['summary'] = strip_html(flat(c))[:1200]
            elif n in ('category', 'subject'):
                v = c.get('term') or flat(c)
                if v:
                    d['tags'].append(v.strip())
        if d['title'] and d['link']:
            items.append(d)
    return items


def count_hits(text, kw):
    return len(re.findall(r'\\b' + re.escape(kw) + r'\\b', text, re.I))


def score_item(it, topics, weight, now, max_age=30.0):
    title, summary = it['title'], it['summary']
    total, matched = 0.0, []
    for t in topics:
        s = 0.0
        for kw in t['kw']:
            s += 3.0 * count_hits(title, kw) + 1.0 * count_hits(summary, kw)
        if s > 0:
            total += min(s, 6.0)
            matched.append((t['topic'], s))
    if not matched:
        return None, None

    age_days = None
    if it['date']:
        age_days = max(0.0, (now - it['date']).total_seconds() / 86400.0)
        if age_days > max_age:
            return None, None  # 旧闻直接丢，选题要新

    recency = 0.0 if age_days is None else 3.0 * max(0.0, (max_age - age_days) / max_age)
    hook = 1.5 if HOOKS.search(title) else 0.0
    it['score'] = round(total + weight + recency + hook, 2)
    matched.sort(key=lambda x: -x[1])
    it['topics'] = [m[0] for m in matched]
    it['age_days'] = None if age_days is None else round(age_days, 1)
    return it['score'], it['topics']


def load_seen():
    if SEEN_FILE.exists():
        try:
            return json.loads(SEEN_FILE.read_text('utf-8'))
        except Exception:
            return {}
    return {}


def save_seen(seen, today):
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=45)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=0), 'utf-8')


def render_md(today, ranked, report, top_n):
    now_utc = dt.datetime.now(dt.timezone.utc)
    head = f'# 每日选题日报 · {today}'
    meta = (f'生成时间（UTC）：{now_utc:%Y-%m-%d %H:%M}　｜　'
            f"抓取源 {report['ok']}/{report['total']}　｜　"
            f"进入候选 {report['hits']} 条")
    lines = [head, '', meta, '',
             '> 用法：手指停在 1-2 条上就够。先决定「今天最想讲哪一条」，别全看。', '',
             '## 一、今日精选 Top %d' % min(top_n, len(ranked)), '']

    for i, it in enumerate(ranked[:top_n], 1):
        title, link, src = it['title'], it['link'], it['source']
        summary = it['summary']
        score = it['score']
        topic_text = '、'.join(it['topics'][:3])
        age_days = it.get('age_days')
        age = f'{age_days:.0f} 天前' if age_days is not None else '时间未知'
        angle = ANGLES.get(it['topics'][0], FALLBACK_ANGLE)
        lines.append(f'### {i}. {title}')
        lines.append('')
        lines.append(f'- 来源：{src}　｜　{age}　｜　命中：{topic_text}　｜　热度分 {score}')
        lines.append(f'- 开头结构：{angle}')
        if summary:
            short = summary[:200].rsplit(' ', 1)[0]
            lines.append(f'- 摘要：{short}…')
        lines.append(f'- 原文：{link}')
        lines.append('')

    by_topic = {}
    for it in ranked:
        by_topic.setdefault(it['topics'][0], []).append(it)
    lines += ['## 二、按选题方向分类', '']
    for topic in sorted(by_topic, key=lambda k: -len(by_topic[k])):
        arr = by_topic[topic]
        lines.append(f'**{topic}**（{len(arr)} 条）')
        for it in arr[:4]:
            t, l, s = it['title'], it['link'], it['source']
            lines.append(f'- [{t}]({l})　—　{s}')
        lines.append('')

    lines += ['## 三、今日各源动态', '']
    for r in report['detail']:
        name, fetched, hit, status = r['name'], r['fetched'], r['hit'], r['status']
        if status == 'ok':
            lines.append(f'- OK　{name}：{fetched} 篇，命中 {hit} 篇')
        else:
            lines.append(f'- 失败　{name}：{status} —— 源挂了或改地址了，去 feeds.json 修')
    lines.append('')
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=20)
    ap.add_argument('--max-age', type=float, default=30.0, help='只保留最近 N 天的文章')
    ap.add_argument('--no-seen', action='store_true')
    args = ap.parse_args()

    feeds = json.loads((ROOT / 'feeds.json').read_text('utf-8'))
    topics = json.loads((ROOT / 'topics.json').read_text('utf-8'))['topics']
    now = dt.datetime.now(dt.timezone.utc)
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()

    seen = {} if args.no_seen else load_seen()

    pool, seen_links = [], set()
    report = {'total': len(feeds), 'ok': 0, 'hits': 0, 'detail': []}

    for f in feeds:
        name = f.get('name')
        base = f.get('base') or f['url']
        try:
            items = parse_feed(fetch(f['url']), base)
            ok, err = True, ''
        except Exception as e:
            items, ok, err = [], False, type(e).__name__ + ': ' + str(e)[:80]

        hit = 0
        for it in items:
            key = it['link'].split('?')[0]
            if key in seen_links or key in seen:
                continue
            seen_links.add(key)
            it['source'] = name
            s, _tp = score_item(it, topics, float(f.get('weight', 1.0)), now, args.max_age)
            if s is None:
                continue
            hit += 1
            pool.append(it)

        report['detail'].append({
            'name': name,
            'status': 'ok' if ok else err,
            'fetched': len(items),
            'hit': hit,
        })
        if ok:
            report['ok'] += 1
        report['hits'] += hit
        status = 'ok' if ok else 'fail'
        print(f'[{status}] {name}: {len(items)} items, {hit} hits {err}')

    pool.sort(key=lambda x: -x['score'])
    # 同一来源别霸榜：单个源最多进 4 条
    capped, per_source = [], {}
    for it in pool:
        src = it['source']
        if per_source.get(src, 0) >= 4:
            continue
        per_source[src] = per_source.get(src, 0) + 1
        capped.append(it)
    ranked = capped or pool

    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    (DIGEST_DIR / f'{today}.md').write_text(render_md(today, ranked, report, args.top), 'utf-8')
    payload = {'date': today, 'generated': now.isoformat(), 'report': report,
               'items': ranked[: args.top * 2]}
    (DIGEST_DIR / f'{today}.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), 'utf-8')

    for it in ranked[: args.top * 2]:
        seen[it['link'].split('?')[0]] = today
    save_seen(seen, today)

    files = sorted([p.stem for p in DIGEST_DIR.glob('*.md') if p.stem != 'index'], reverse=True)
    idx = ['# 选题日报归档', ''] + [f'- [{d}]({d}.md)' for d in files[:120]]
    (DIGEST_DIR / 'index.md').write_text('\n'.join(idx) + '\n', 'utf-8')

    print(f'\n完成：digests/{today}.md（{len(ranked)} 条候选，展示 Top {args.top}）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
