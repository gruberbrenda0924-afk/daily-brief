#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''
「观自在の闲里拾趣」每日选题采集器

每天抓取 feeds.json 全部 RSS -> 去重 -> 按 topics.json 五个方向打分
-> 输出 10 条候选信息 + 精选 5 个选题骨架 + 一段可直接喂给 AI 的加工指令
标题与摘要自动翻成中文（机器翻译，只当理解用）。

产物：
  digests/YYYY-MM-DD.md   日报（人读，含三维评分与切入角度）
  digests/YYYY-MM-DD.json 结构化数据
  state/seen.json         已推荐链接，避免重复
  state/translations.json 翻译缓存
'''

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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIGEST_DIR = ROOT / 'digests'
STATE_DIR = ROOT / 'state'
SEEN_FILE = STATE_DIR / 'seen.json'
TRANS_FILE = STATE_DIR / 'translations.json'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/122 Safari/537.36')

HOOKS = re.compile(
    r'(why |how |secret|science of|truth about|case for|case against|'
    r'what we get wrong|nobody|the end of|is over|actually|really|myth|'
    r'better way|hard truth|what .* taught me|i tried|in defence of|in defense of)',
    re.I)

# 受众贴合度：命中这些词说明与 35-55 岁女性的处境直接相关
CORE_KW = ['midlife', 'middle age', 'middle-aged', 'women', 'woman', 'female',
           'mother', 'daughter', 'caregiver', 'caregiving', 'retirement',
           'retire', 'aging', 'ageing', 'older', 'empty nest', 'menopause',
           'career change', 'career pivot', 'second act', 'divorce',
           'marriage', 'family', 'generation', 'sandwich', 'parent', 'widow',
           'loneliness', 'friend', 'friendship', 'work-life', 'burnout']
EMOTION_KW = ['regret', 'grief', 'anxiety', 'fear', 'shame', 'guilt', 'hope',
              'joy', 'longing', 'anger', 'relief', 'loss', 'lonely', 'love',
              'happiness', 'worth', 'dignity', 'courage']
EVIDENCE_KW = ['study', 'research', 'survey', 'data', 'report', 'analysis',
               'experiment', 'found that', 'percent', 'economists',
               'scientists', 'psychologists', 'according to', 'sample']
SCENE_KW = ['walk', 'walking', 'run', 'running', 'park', 'river', 'garden',
            'kitchen', 'morning', 'commute', 'train', 'supermarket', 'books',
            'reading', 'hike', 'hiking', 'trail', 'coffee', 'window', 'home']
TENSION_KW = ['why', 'myth', 'wrong', 'never', 'always', 'should', 'conflict',
              'debate', 'controversial', 'backlash', 'decline', 'crisis',
              'warning', 'risk', 'truth']

# 明显不是「文章」的页面（方法说明、附录、目录页）
BAD_TITLE = re.compile(
    r'^\s*(methodology|methods|appendix|about|data|executive summary|'
    r'table of contents|correction|editor.s note|how we did|survey methodology)',
    re.I)
# 榜单/书单/播客清单：没有观点，改不成口播
LISTICLE = re.compile(
    r'(our favorite|most-read|most read|most popular|best of|book list|'
    r'books of 20|roundup|top \d+|podcast episodes|things to read|'
    r'what we.re reading)', re.I)
# 硬政治/国际冲突：不是本账号的社会观察
POLITICS = ['united nations', 'sudan', 'gaza', 'israel', 'ukraine', 'trump',
            'biden', 'election', 'parliament', 'senate', 'congress', 'nato',
            'putin', 'ceasefire', 'military', 'war in', 'white house',
            'secretary-general', 'sanctions']

# 与「中年生活」无关的领域：天体物理、B2B、科技产业、体育娱乐
OFFTOPIC = ['black hole', 'gravitational wave', 'galaxy', 'universe', 'nasa',
            'spacecraft', 'asteroid', 'quantum', 'particle', 'semiconductor',
            'saas', 'valuation', 'ipo', 'funding round', 'cloud computing',
            'cybersecurity', 'supply chain', 'tariff', 'crypto', 'blockchain',
            'nfl', 'football', 'olympic', 'box office', 'celebrity', 'recipe',
            'startup', 'enterprise software', 'marketing funnel']

ANGLES = {
    '人生与个人成长': '从一个年龄节点说起（退休那天 / 45 岁生日 / 孩子离家）→ 讲你当时以为的 → 再讲现在才明白的',
    '女性成长与现实生活': '从一个具体的家庭或职场瞬间说起（饭桌、报销单、家长会）→ 拆出背后的结构性事实 → 落到「我自己的选择」',
    '社会现象与生活观察': '从身边一个变化说起（超市、地铁、朋友圈）→ 用一组数据说明它不只是个人感受 → 个人能做的边界',
    '心理学哲学与认知': '先说出那个说不出口的感受 → 给这个感受一个名字（概念/研究）→ 翻译成今天就能用的一句话',
    '生活方式与精神生活': '用第一人称的户外或日常画面开场（清晨的公园、一段路）→ 走到某个具体的念头 → 停在一个不用解决的地方',
}
FALLBACK_ANGLE = '一个具体场景 → 一个反常识的事实 → 一句留给观众的话'

KIND_SCORE = {'学术研究': 3.0, '调查数据': 3.0, '媒体报道': 1.5, '个人观点': 1.0}
DIRECTION_BONUS = {
    '人生与个人成长': 2.0,
    '女性成长与现实生活': 2.0,
    '社会现象与生活观察': 1.8,
    '心理学哲学与认知': 1.5,
    '生活方式与精神生活': 1.2,
}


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
    return re.sub(r'\s+', ' ', ''.join(e.itertext())).strip()


def strip_html(s):
    s = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', s, flags=re.S | re.I)
    s = re.sub(r'<[^>]+>', ' ', s)
    s = html.unescape(s)
    return re.sub(r'\s+', ' ', s).strip()


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        return parsedate_to_datetime(s).astimezone(dt.timezone.utc)
    except Exception:
        pass
    t = s.replace('Z', '+00:00')
    t = re.sub(r'(\.\d{2})\d+', r'\1', t)
    try:
        d = dt.datetime.fromisoformat(t)
        if d.tzinfo:
            return d.astimezone(dt.timezone.utc)
        return d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def parse_feed(raw, base_url=''):
    text = raw.decode('utf-8', 'ignore')
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)
    text = text.lstrip('\ufeff').strip()
    root = ET.fromstring(text)

    items = []
    for el in root.iter():
        if local(el.tag) not in ('item', 'entry'):
            continue
        d = {'title': '', 'link': '', 'date': None, 'summary': ''}
        for c in el:
            n = local(c.tag)
            if n == 'title':
                d['title'] = strip_html(flat(c))
            elif n == 'link':
                href = c.get('href') or flat(c)
                if href:
                    href = urllib.parse.urljoin(base_url, href.strip())
                if href.startswith('http') and not d['link']:
                    d['link'] = href
            elif n in ('pubdate', 'published', 'updated', 'date', 'created'):
                if d['date'] is None:
                    d['date'] = parse_date(flat(c))
            elif n in ('description', 'summary', 'content', 'encoded'):
                if not d['summary']:
                    d['summary'] = strip_html(flat(c))[:1200]
        if d['title'] and d['link']:
            items.append(d)
    return items


def count_hits(text, kw):
    return len(re.findall(r'\b' + re.escape(kw) + r'\b', text, re.I))


def distinct_hits(text, kws):
    return sum(1 for k in kws if count_hits(text, k))


def score_item(it, topics, weight, now, max_age=30.0, min_score=3.0):
    title, summary = it['title'], it['summary']
    blob = title + ' ' + summary

    if BAD_TITLE.match(title) or LISTICLE.search(title):
        return None
    low = blob.lower()
    if any(w in low for w in POLITICS) or any(w in low for w in OFFTOPIC):
        return None

    topic_total, matched = 0.0, []
    for t in topics:
        s = 0.0
        for kw in t['kw']:
            s += 3.0 * count_hits(title, kw) + 1.0 * count_hits(summary, kw)
        if s > 0:
            topic_total += min(s, 6.0)
            matched.append((t['topic'], s))
    if not matched:
        return None
    matched.sort(key=lambda x: -x[1])
    primary = matched[0][0]

    age_days = None
    if it['date']:
        age_days = max(0.0, (now - it['date']).total_seconds() / 86400.0)
        if age_days > max_age:
            return None

    core = distinct_hits(blob, CORE_KW)
    emo = distinct_hits(blob, EMOTION_KW)
    evi = distinct_hits(blob, EVIDENCE_KW)
    scene = distinct_hits(blob, SCENE_KW)
    tension = distinct_hits(blob, TENSION_KW)
    recency_norm = 0.5 if age_days is None else max(0.0, (max_age - age_days) / max_age)

    resonance = min(10.0, 2.0 * core + 1.5 * emo + DIRECTION_BONUS.get(primary, 1.0))
    insight = min(10.0, 2.0 * evi + KIND_SCORE.get(it.get('kind', '媒体报道'), 1.5)
                  + (1.5 if HOOKS.search(title) else 0.0))
    spread = min(10.0, 1.5 * tension + 1.0 * scene + 3.0 * recency_norm + 1.5)
    total = round(resonance * 0.4 + insight * 0.35 + spread * 0.25, 2)

    # 硬门槛：必须与 35-55 岁受众的处境有关，宁可当天少几条也不凑数
    if resonance < 2.5:
        return None
    if core == 0 and primary in ('女性成长与现实生活', '社会现象与生活观察'):
        return None
    if total < min_score:
        return None

    it['topics'] = [m[0] for m in matched]
    it['primary'] = primary
    it['score'] = total
    it['scores'] = {'resonance': round(resonance, 1), 'insight': round(insight, 1),
                    'spread': round(spread, 1)}
    it['age_days'] = None if age_days is None else round(age_days, 1)
    it['raw_score'] = round(topic_total + weight, 2)
    return total


def _tr_google(text):
    q = urllib.parse.quote(text[:1500])
    url = ('https://translate.googleapis.com/translate_a/single?client=gtx'
           '&sl=en&tl=zh-CN&dt=t&q=' + q)
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=12) as r:
        data = json.loads(r.read().decode('utf-8', 'ignore'))
    segs = data[0] or []
    return ''.join(s[0] for s in segs if s and s[0]).strip()


def _tr_mymemory(text):
    q = urllib.parse.quote(text[:900])
    url = ('https://api.mymemory.translated.net/get?q=' + q + '&langpair=en|zh-CN')
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=12) as r:
        data = json.loads(r.read().decode('utf-8', 'ignore'))
    out = strip_html((data.get('responseData') or {}).get('translatedText') or '')
    if (not out) or out.lower().startswith('mymemory') or 'QUERY LENGTH LIMIT' in out:
        return ''
    return out.strip()


def translate(text, cache):
    '''英文 -> 中文。两个免费接口依次尝试，都失败就返回空串，日报退回英文原文。'''
    if not text:
        return ''
    key = hashlib.sha1(text.strip().lower().encode('utf-8')).hexdigest()[:20]
    if key in cache:
        return cache[key]
    for fn in (_tr_google, _tr_mymemory):
        try:
            zh = fn(text)
            if zh and re.search(r'[\u4e00-\u9fff]', zh):
                cache[key] = zh
                return zh
        except Exception:
            continue
    return ''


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


def pick(items, limit, per_source=2, per_topic=3):
    out, src_n, topic_n = [], {}, {}
    for it in items:
        s, t = it['source'], it['primary']
        if src_n.get(s, 0) >= per_source or topic_n.get(t, 0) >= per_topic:
            continue
        src_n[s] = src_n.get(s, 0) + 1
        topic_n[t] = topic_n.get(t, 0) + 1
        out.append(it)
        if len(out) >= limit:
            return out
    # 配额压住了总数（候选不多时常见）：用剩下分数最高的补满
    used = {o['link'] for o in out}
    for it in items:
        if len(out) >= limit:
            break
        if it['link'] in used:
            continue
        used.add(it['link'])
        out.append(it)
    return out


def title_slots(it):
    return [
        '问题式：为什么____？',
        '反常识式：关于____，我们可能一直想错了',
        '第一人称式：我____那年才明白',
    ]


def render_md(today, picks10, picks5, report, top_n):
    now_utc = dt.datetime.now(dt.timezone.utc)
    lines = []
    lines.append(f'# 观自在の闲里拾趣 · 每日选题 {today}')
    lines.append('')
    lines.append(f"生成 {now_utc:%Y-%m-%d %H:%M} UTC　｜　源 {report['ok']}/{report['total']}　｜　"
                 f"候选 {report['hits']} 条　｜　翻译 {report.get('translated', 0)}/{len(picks10) + len(picks5)}　｜　"
                 f"口径：共鸣 40% + 认知 35% + 传播 25%")
    lines.append('')
    lines.append('> 今天真正要做的决定只有一个：这 5 个里拍哪一个。其余当库存，别读第二遍。')
    lines.append('')

    lines.append('## 一、今日 10 条信息')
    lines.append('')
    for i, it in enumerate(picks10, 1):
        s = it['scores']
        age = f"{it['age_days']:.0f} 天前" if it['age_days'] is not None else '时间未知'
        zh = it.get('zh_title') or ''
        lines.append(f"### {i}. {zh or it['title']}")
        lines.append('')
        if zh:
            lines.append(f"- 英文原标题：{it['title']}")
        lines.append(f"- 来源：{it['source']}（{it.get('kind', '媒体报道')}）　｜　{age}　｜　方向：{it['primary']}")
        lines.append(f"- 评分：共鸣 {s['resonance']} / 认知 {s['insight']} / 传播 {s['spread']}　→　**{it['score']}**")
        body = it.get('zh_summary') or it['summary']
        if body:
            lines.append(f"- 摘要：{body[:320]}")
        lines.append(f"- 原文：{it['link']}")
        lines.append('')

    lines.append('## 二、今天推荐拍的 5 个选题')
    lines.append('')
    for i, it in enumerate(picks5, 1):
        s = it['scores']
        age = f"{it['age_days']:.0f} 天前" if it['age_days'] is not None else '时间未知'
        lines.append(f"### 选题 {i}｜{it['primary']}｜{it['score']} 分")
        lines.append('')
        lines.append(f"- 原始信息：{it.get('zh_title') or it['title']}")
        if it.get('zh_title'):
            lines.append(f"- 英文原标题：{it['title']}")
        lines.append(f"- 来源与时效：{it['source']}（{it.get('kind', '媒体报道')}）　{age}")
        lines.append(f"- 三维：共鸣 {s['resonance']} / 认知 {s['insight']} / 传播 {s['spread']}")
        lines.append(f"- 切入角度：{ANGLES.get(it['primary'], FALLBACK_ANGLE)}")
        lines.append('- 标题槽位：' + '　｜　'.join(title_slots(it)))
        lines.append(f"- 原文：{it['link']}")
        lines.append('')

    lines.append('## 三、把这 5 条交给 AI 出稿（整段复制）')
    lines.append('')
    lines.append('```')
    lines.append('你是「观自在の闲里拾趣」的文案。作者是年过半百的女性，讲生活观察、')
    lines.append('个人成长和人生思考。风格真实、理性、温和、有生活气息；不制造焦虑、')
    lines.append('不卖成功学、不写情感鸡汤。受众 35-55 岁女性。')
    lines.append('')
    lines.append('请对下面每条信息输出：')
    lines.append('1) 选题标题（中文，一个问题或一个观点，不标题党）')
    lines.append('2) 核心内容（3 句话说明原文讲了什么）')
    lines.append('3) 核心观点（一句话，必须是能被反驳的观点，不要正确废话）')
    lines.append('4) 与受众的关联（为什么 35-55 岁的人会关心）')
    lines.append('5) 视频切入角度（一个具体生活场景，越具体越好）')
    lines.append('6) 视频标题 2 个（视频号风格，20 字以内）')
    lines.append('7) 60 秒口播稿（一个观点到底，开头用问题或现象，结尾留一句让人想评论的话）')
    lines.append('')
    lines.append('信息如下：')
    for i, it in enumerate(picks5, 1):
        lines.append('')
        lines.append(f'[{i}] {it.get("zh_title") or it["title"]}')
        lines.append(f'    来源：{it["source"]}（{it.get("kind", "媒体报道")}）')
        lines.append(f'    原标题：{it["title"]}')
        lines.append(f'    摘要：{it.get("zh_summary") or it["summary"]}')
        lines.append(f'    链接：{it["link"]}')
    lines.append('```')
    lines.append('')

    lines.append('## 四、今日各源动态')
    lines.append('')
    for r in report['detail']:
        if r['status'] == 'ok':
            lines.append(f"- OK　{r['name']}：{r['fetched']} 篇，命中 {r['hit']} 篇")
        else:
            lines.append(f"- 失败　{r['name']}：{r['status']}")
    lines.append('')
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=10)
    ap.add_argument('--max-age', type=float, default=30.0)
    ap.add_argument('--min-score', type=float, default=3.0, help='低于这个分不进候选')
    ap.add_argument('--no-seen', action='store_true')
    ap.add_argument('--no-translate', action='store_true', help='跳过中文翻译')
    args = ap.parse_args()

    feeds = json.loads((ROOT / 'feeds.json').read_text('utf-8'))
    topics = json.loads((ROOT / 'topics.json').read_text('utf-8'))['topics']
    now = dt.datetime.now(dt.timezone.utc)
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()

    seen = {} if args.no_seen else load_seen()
    pool, seen_links = [], set()
    report = {'total': len(feeds), 'ok': 0, 'hits': 0, 'translated': 0, 'detail': []}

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
            it['kind'] = f.get('kind', '媒体报道')
            if score_item(it, topics, float(f.get('weight', 1.0)), now,
                          args.max_age, args.min_score) is None:
                continue
            hit += 1
            pool.append(it)

        report['detail'].append({'name': name, 'status': 'ok' if ok else err,
                                 'fetched': len(items), 'hit': hit})
        if ok:
            report['ok'] += 1
        report['hits'] += hit
        status = 'ok' if ok else 'fail'
        print(f'[{status}] {name}: {len(items)} items, {hit} hits {err}')

    pool.sort(key=lambda x: -x['score'])
    picks10 = pick(pool, args.top, per_source=2, per_topic=4)
    picks5 = pick(pool, 5, per_source=1, per_topic=1)

    if not args.no_translate:
        cache = {}
        if TRANS_FILE.exists():
            try:
                cache = json.loads(TRANS_FILE.read_text('utf-8'))
            except Exception:
                cache = {}
        got = {p['link'] for p in picks10}
        targets = picks10 + [it for it in picks5 if it['link'] not in got]
        done = 0
        for it in targets:
            it['zh_title'] = translate(it['title'], cache)
            it['zh_summary'] = translate(it['summary'][:600], cache)
            if it['zh_title']:
                done += 1
        report['translated'] = done
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        TRANS_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=0), 'utf-8')
        print(f'翻译：{done}/{len(targets)} 条已转中文')

    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    (DIGEST_DIR / f'{today}.md').write_text(
        render_md(today, picks10, picks5, report, args.top), 'utf-8')
    payload = {'date': today, 'generated': now.isoformat(), 'report': report,
               'top10': picks10, 'picks5': picks5}
    (DIGEST_DIR / f'{today}.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), 'utf-8')

    for it in picks10:
        seen[it['link'].split('?')[0]] = today
    save_seen(seen, today)

    files = sorted([p.stem for p in DIGEST_DIR.glob('*.md') if p.stem != 'index'], reverse=True)
    idx = ['# 选题日报归档', ''] + [f'- [{d}]({d}.md)' for d in files[:120]]
    (DIGEST_DIR / 'index.md').write_text('\n'.join(idx) + '\n', 'utf-8')

    print(f'\n完成：digests/{today}.md（候选 {len(pool)} 条，10 条信息 + 5 个选题）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
