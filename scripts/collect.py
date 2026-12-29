#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''
「观自在の闲里拾趣」每日选题采集器（统一管线）

一条管线，五个领域：人生与个人成长 / 女性成长与现实生活 / 运动身体与健康新知 /
阅读心理学与哲学 / 社会变化与生活观察。

分工：
  - 脚本负责：抓取、去重、来源与类型识别、正文/摘要提取、领域归类、时效分层、
    基础信息整理；不做词频打分，不自动把文章转成视频。
  - 大模型/人工负责：五维评分、评分理由、可信度评定、优先推荐选题。

五维评分（满分 10，权重）：受众共鸣 25 / 认知价值 25 / 账号契合度 25 /
个人表达空间 15 / 传播潜力 10。

产物：
  digests/YYYY-MM-DD.md        统一日报（五部分）
  digests/YYYY-MM-DD.json      结构化数据
  state/seen.json              已推荐链接，避免重复
  state/translations.json      翻译缓存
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

# ---------- 过滤词表（只做排除，不参与打分） ----------
BAD_TITLE = re.compile(
    r'^\s*(methodology|methods|appendix|about|data|executive summary|'
    r'table of contents|correction|editor.s note|how we did|survey methodology)',
    re.I)
LISTICLE = re.compile(
    r'(our favorite|most-read|most read|most popular|best of|book list|'
    r'books of 20|roundup|top \d+|podcast episodes|things to read|'
    r'what we.re reading|crossword|sudoku|puzzle)', re.I)
POLITICS = ['united nations', 'sudan', 'gaza', 'israel', 'ukraine', 'trump',
            'biden', 'election', 'parliament', 'senate', 'congress', 'nato',
            'putin', 'ceasefire', 'military', 'war in', 'white house',
            'secretary-general', 'sanctions', 'government shutdown', 'vote']
OFFTOPIC = ['black hole', 'gravitational wave', 'galaxy', 'universe', 'nasa',
            'spacecraft', 'asteroid', 'quantum', 'particle', 'semiconductor',
            'saas', 'valuation', 'ipo', 'funding round', 'cloud computing',
            'cybersecurity', 'supply chain', 'tariff', 'crypto', 'blockchain',
            'nfl', 'football', 'olympic', 'box office', 'celebrity', 'recipe',
            'startup', 'enterprise software', 'marketing funnel', 'elephant',
            'ant-plant', 'fungus-farming', 'forest', 'ecosystem', 'bird',
            'marine', 'plant', 'bacterial', 'cancer', 'tumor', 'tumour',
            'therapy', 'treatment', 'infection', 'virus', 'vaccine', 'pregnancy',
            'infant', 'pediatric', 'children', 'adolescent', 'clinical',
            'abortion', 'diabetes', 'liver', 'renal', 'kidney', 'triglyceride',
            'cholesterol', 'hypertension', 'blood pressure', 'syndrome',
            'biomarker', 'suicide', 'gun', 'ebola', 'malaria', 'flu',
            'glp-1', 'semaglutide', 'ozempic', 'alzheimer', 'parkinson',
            'plaque', 'antarctica', 'moon', 'baboon', 'fish', 'canine',
            'tsunami', 'earthquake', 'volcano', 'hurricane', 'wildfire',
            'flood', 'drought', 'disaster', 'catastrophe', 'amphibian',
            'fossil', 'dinosaur', 'extinct', 'panda', 'canary', 'ant ',
            'fungus', 'mammal', 'reptile', 'pet ', 'diplocaulus', 'prehistoric',
            'hubble', 'telescope', 'dark matter', 'orbit', 'hip-hop', 'rap ',
            'album', 'concert', 'actor', 'actress', 'film review', 'movie review']

MONTHS = {m: i for i, m in enumerate(
    ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep',
     'Oct', 'Nov', 'Dec'], 1)}

TOPICS = []


# ---------- 基础工具 ----------
def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Accept': 'application/rss+xml, application/atom+xml, application/json, '
                  'application/xml, text/xml, */*',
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


def parse_year_month(y, m, d):
    try:
        y = int(y)
        m = int(m) if m else 1
        d = int(d) if d and str(d).isdigit() else 1
        return dt.datetime(y, m, d, tzinfo=dt.timezone.utc)
    except Exception:
        return None


# ---------- RSS / Atom ----------
def parse_feed(raw, base_url=''):
    text = raw.decode('utf-8', 'ignore')
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)
    text = text.lstrip('\ufeff').strip()
    root = ET.fromstring(text)
    items = []
    for el in root.iter():
        if local(el.tag) not in ('item', 'entry'):
            continue
        d = {'title': '', 'link': '', 'date': None, 'summary': '', 'body': '',
             'author': '', 'journal': ''}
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
            elif n in ('description', 'summary'):
                if not d['summary']:
                    d['summary'] = strip_html(flat(c))[:1200]
            elif n in ('content', 'encoded'):
                if not d['body']:
                    d['body'] = strip_html(flat(c))
            elif n in ('creator', 'author', 'name'):
                if not d['author']:
                    d['author'] = strip_html(flat(c))
        if not d['body']:
            d['body'] = d['summary']
        if d['title'] and d['link']:
            items.append(d)
    return items


# ---------- PubMed E-utilities ----------
def fetch_eutils(feed, retmax=20):
    term = urllib.parse.quote(feed['query'])
    es = ('https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed'
          '&retmode=json&sort=date&retmax=%d&term=%s' % (retmax, term))
    d = json.loads(fetch(es).decode('utf-8'))
    ids = d['esearchresult']['idlist']
    if not ids:
        return []
    su = ('https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed'
          '&id=%s&retmode=json' % ','.join(ids))
    sm = json.loads(fetch(su).decode('utf-8'))['result']
    fx = ('https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed'
          '&id=%s&retmode=xml' % ','.join(ids))
    fxroot = ET.fromstring(fetch(fx))
    abs_map = {}
    for art in fxroot.iter():
        if local(art.tag) != 'pubmedarticle':
            continue
        pmid, text = '', ''
        for c in art.iter():
            if local(c.tag) == 'pmid':
                pmid = flat(c)
            elif local(c.tag) == 'abstracttext':
                text += ' ' + flat(c)
        abs_map[pmid] = strip_html(text)
    items = []
    for pid in ids:
        r = sm[pid]
        items.append({
            'title': strip_html(r.get('title', '')),
            'link': 'https://pubmed.ncbi.nlm.nih.gov/%s/' % pid,
            'date': parse_year_month((r.get('pubdate') or '').split()[0],
                                     (r.get('pubdate') or '').split()[1] if
                                     len((r.get('pubdate') or '').split()) > 1 else None, None),
            'summary': abs_map.get(pid, ''),
            'body': abs_map.get(pid, ''),
            'author': '',
            'journal': r.get('fulljournalname') or r.get('source', 'PubMed'),
            'pubdate': r.get('pubdate', ''),
        })
    return items


# ---------- Europe PMC ----------
def fetch_europepmc(feed, retmax=20):
    q = urllib.parse.quote(feed['query'])
    u = ('https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=%s'
         '&format=json&pageSize=%d&resultType=core' % (q, retmax))
    d = json.loads(fetch(u).decode('utf-8'))
    out = []
    for r in d.get('resultList', {}).get('result', []):
        doi = r.get('doi')
        pmid = r.get('pmid')
        link = ('https://doi.org/' + doi) if doi else (
            'https://europepmc.org/article/MED/' + pmid if pmid else
            r.get('fullTextUrlList', {}).get('fullTextUrl', [{}])[0].get('url', ''))
        date = parse_year_month(r.get('pubYear'), None, None)
        abstract = r.get('abstractText', '')
        out.append({
            'title': strip_html(r.get('title', '')),
            'link': link,
            'date': date,
            'summary': strip_html(abstract),
            'body': strip_html(abstract),
            'author': strip_html(r.get('authorString', '')),
            'journal': r.get('journalTitle', 'Europe PMC'),
            'pubdate': r.get('pubYear', ''),
            'open_access': bool(r.get('isOpenAccess') or r.get('inPMC')),
        })
    return out


# ---------- Crossref（元数据为主） ----------
def fetch_crossref(feed, retmax=15):
    q = urllib.parse.quote(feed['query'])
    u = ('https://api.crossref.org/works?query=%s&rows=%d'
         '&select=title,author,published,DOI,URL,abstract' % (q, retmax))
    d = json.loads(fetch(u).decode('utf-8'))
    out = []
    for m in d.get('message', {}).get('items', []):
        title = (m.get('title') or [''])[0]
        authors = '; '.join(
            (a.get('family', '') + ' ' + a.get('given', '')).strip()
            for a in m.get('author', [])[:4])
        parts = (m.get('published') or {}).get('date-parts', [[None]])[0]
        date = parse_year_month(parts[0], parts[1] if len(parts) > 1 else None,
                                parts[2] if len(parts) > 2 else None)
        abstract = strip_html(m.get('abstract', ''))
        out.append({
            'title': strip_html(title),
            'link': m.get('URL') or ('https://doi.org/' + m.get('DOI', '')),
            'date': date,
            'summary': abstract,
            'body': abstract,
            'author': authors,
            'journal': (m.get('container-title') or ['Crossref'])[0],
            'pubdate': str(parts[0]) if parts and parts[0] else '',
            'meta_only': not abstract,
        })
    return out


# ---------- 归类与过滤 ----------
def count_hits(text, kw):
    return len(re.findall(r'\b' + re.escape(kw) + r'\b', text, re.I))


def distinct_hits(text, kws):
    return sum(1 for k in kws if count_hits(text, k))


def classify(blob):
    scored = []
    for t in TOPICS:
        s = sum(3 * count_hits(blob, k) for k in t['kw']) + \
            sum(1 * count_hits(blob, k) for k in t['kw'])
        if s > 0:
            scored.append((t['topic'], s))
    scored.sort(key=lambda x: -x[1])
    return scored[0][0] if scored else None


def filter_reason(it):
    title, body = it['title'], it['body']
    blob = (title + ' ' + body).lower()
    if BAD_TITLE.match(title):
        return '标题为方法/附录/说明类，非选题'
    if LISTICLE.search(title):
        return '清单体/合集，不适合单条选题'
    if any(w in blob for w in POLITICS):
        return '时政敏感话题，偏离账号定位'
    if any(w in blob for w in OFFTOPIC):
        return '主题偏离（医疗/生态/体育/商业科技等无关内容）'
    if classify(blob) is None:
        return '未归入五大领域'
    return None


def age_tier(age_days):
    if age_days is None:
        return '时间未知'
    if age_days <= 7:
        return '7 天内'
    if age_days <= 30:
        return '30 天内'
    return '经典/长期（%d 天前）' % round(age_days)


# ---------- 翻译 ----------
def _tr_google(text):
    q = urllib.parse.quote(text[:1500])
    url = ('https://translate.googleapis.com/translate_a/single?client=gtx'
           '&sl=en&tl=zh-CN&dt=t&q=' + q)
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=12) as r:
        data = json.loads(r.read().decode('utf-8', 'ignore'))
    return ''.join(s[0] for s in (data[0] or []) if s and s[0]).strip()


def _tr_mymemory(text):
    q = urllib.parse.quote(text[:900])
    url = ('https://api.mymemory.translated.net/get?q=' + q +
           '&langpair=en|zh-CN')
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=12) as r:
        data = json.loads(r.read().decode('utf-8', 'ignore'))
    out = strip_html((data.get('responseData') or {}).get('translatedText') or '')
    if (not out) or out.lower().startswith('mymemory') or 'QUERY LENGTH LIMIT' in out:
        return ''
    return out.strip()


def translate(text, cache):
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


# ---------- 状态 ----------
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


def fetch_source(feed):
    parser = feed.get('parser', 'rss')
    base = feed.get('base') or feed.get('url', '')
    if parser == 'eutils':
        return fetch_eutils(feed)
    if parser == 'europepmc':
        return fetch_europepmc(feed)
    if parser == 'crossref':
        return fetch_crossref(feed)
    return parse_feed(fetch(feed['url']), base)


def normalize(feed, raw, now):
    it = dict(raw)
    it['source'] = feed['name']
    it['kind'] = feed['kind']
    it['lang'] = feed.get('lang', 'en')
    blob = (it['title'] + ' ' + it['body']).strip()
    it['topic'] = classify(blob)
    if it['date']:
        it['age_days'] = max(0.0, (now - it['date']).total_seconds() / 86400.0)
    else:
        it['age_days'] = None
    it['age_tier'] = age_tier(it['age_days'])
    # 全文可读判定：正文足够长，且不是纯元数据
    body_ok = len(it['body']) >= 200 and not it.get('meta_only')
    it['full_text'] = body_ok
    if not body_ok:
        it['partial'] = True
        if it.get('meta_only'):
            it['partial_note'] = '仅获取题录元数据，无摘要/正文，不可高置信度推荐'
        elif len(it['body']) < 200:
            it['partial_note'] = '仅获取 RSS 摘要，未读到全文，结论需核实原文'
        else:
            it['partial_note'] = '正文不完整'
    else:
        it['partial'] = False
        it['partial_note'] = ''
    it['reason'] = filter_reason(it)
    if it.get('meta_only') and it['reason'] is None:
        it['reason'] = '仅获取题录元数据，无可读摘要，不可作为候选'
    return it


def translate_targets(targets, cache):
    done = 0
    for it in targets:
        it['zh_title'] = translate(it['title'], cache)
        it['zh_summary'] = translate((it['summary'] or it['body'])[:600], cache)
        if it['zh_title']:
            done += 1
    return done


def select_candidates(pool, cap, per_source=2, per_topic=3):
    # 可读全文的条目优先，其次按时间新旧；此为基础排序，不做质量打分
    pool = sorted(pool, key=lambda x: (
        1 if x['full_text'] else 0,
        x['date'] or dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)),
        reverse=True)
    out, src_n, topic_n = [], {}, {}
    for it in pool:
        s, t = it['source'], it['topic']
        if src_n.get(s, 0) >= per_source or topic_n.get(t, 0) >= per_topic:
            continue
        src_n[s] = src_n.get(s, 0) + 1
        topic_n[t] = topic_n.get(t, 0) + 1
        out.append(it)
        if len(out) >= cap:
            return out
    used = {o['link'] for o in out}
    for it in pool:
        if len(out) >= cap:
            break
        if it['link'] in used:
            continue
        used.add(it['link'])
        out.append(it)
    return out


# ---------- 日报渲染 ----------
def item_block(it, idx):
    zh = it.get('zh_title') or it['title']
    lines = ['### %d. %s' % (idx, zh), '']
    if it.get('zh_title'):
        lines.append('- 英文原标题：%s' % it['title'])
    meta = '- 来源：%s（%s）' % (it['source'], it['kind'])
    if it.get('author'):
        meta += '　｜　作者：%s' % it['author']
    meta += '　｜　%s　｜　领域：%s' % (it['age_tier'], it['topic'])
    lines.append(meta)
    body_zh = it.get('zh_summary') or it['body']
    if body_zh:
        lines.append('- 内容概述：%s' % body_zh[:400])
    if it.get('journal'):
        lines.append('- 出处：%s　%s' % (it['journal'], it.get('pubdate', '')))
    lines.append('- 全文状态：%s' % ('已读到正文' if it['full_text'] else it['partial_note']))
    lines.append('- 核心观点：〔待大模型提炼，不能只翻译标题〕')
    lines.append('- 主要事实/发现：〔待提炼，区分事实、数据、研究结果与个人经历〕')
    lines.append('- 论证依据与局限：〔待核实研究机构/样本/方法；区分相关与因果〕')
    lines.append('- 与受众联系：〔待结合 35—55 岁人群现实处境〕')
    lines.append('- 切入角度：〔待结合真实观察，不套用固定场景〕')
    lines.append('- 五维评分：共鸣 __ / 认知 __ / 契合 __ / 表达空间 __ / 传播 __（待评定）')
    lines.append('- 可信度：__（高 / 中 / 低，待评定）')
    lines.append('- 原文：%s' % it['link'])
    lines.append('')
    return lines


def render_digest(today, candidates, excluded, report, cache_n):
    now_utc = dt.datetime.now(dt.timezone.utc)
    L = []
    L.append('# 观自在の闲里拾趣 · 每日选题 %s' % today)
    L.append('')
    L.append('生成 %s UTC　｜　源 %d/%d　｜　抓取 %d　｜　有效 %d　｜　'
             '全文可读 %d　｜　部分内容 %d　｜　翻译 %d' % (
                 now_utc.strftime('%Y-%m-%d %H:%M'), report['ok'], report['total'],
                 report['fetched'], report['hits'], report['full_text'],
                 report['partial'], cache_n))
    L.append('')
    L.append('> 本日报只做信息搜集与选题整理；五维评分、可信度与推荐由大模型/人工评定，'
             '脚本不自动把文章转成视频。五维：共鸣 25 / 认知 25 / 契合 25 / 表达空间 15 / 传播 10。')
    L.append('')

    # 一、概览
    L.append('## 一、今日信息概览')
    L.append('')
    L.append('| 来源 | 类型 | 抓取 | 有效 | 全文可读 | 状态/备注 |')
    L.append('|---|---|---|---|---|---|')
    for r in report['detail']:
        note = 'OK' if r['status'] == 'ok' else r['status']
        L.append('| %s | %s | %d | %d | %d | %s |' % (
            r['name'], r['kind'], r['fetched'], r['hit'], r['full_text'], note))
    L.append('')

    # 二、优质信息（按领域分组）
    L.append('## 二、今日优质信息（候选，按领域分组）')
    L.append('')
    if not candidates:
        L.append('今天没有达到候选标准的内容，不为凑数保留条目。')
        L.append('')
    by_topic = {}
    for it in candidates:
        by_topic.setdefault(it['topic'], []).append(it)
    idx = 1
    for topic, items in by_topic.items():
        L.append('### %s' % topic)
        L.append('')
        for it in items:
            L += item_block(it, idx)
            idx += 1

    # 三、优先推荐选题（≤3）
    L.append('## 三、今日优先推荐选题（最多 3 条，可为 0）')
    L.append('')
    L.append('以下条目由大模型依据上方候选池评定，必须来自当天候选；未达标准时可以不推荐。')
    L.append('')
    L.append('对入选选题逐条填写：')
    L.append('- **为什么值得做**：对应候选中的哪一条、哪些维度成立；')
    L.append('- **视频核心观点**：一句话，可被反驳，不写正确废话；')
    L.append('- **可结合的真实生活观察**：来自作者自身经验/观察的具体落点；')
    L.append('- **需要补充核实的信息**：研究出处、样本、数据口径、争议点；')
    L.append('- **推荐标题方向**：2—3 个，不标题党。')
    L.append('')
    L.append('```')
    L.append('你是「观自在の闲里拾趣」的选题编辑。作者是年过半百的普通女性，'
             '不是医生、营养师、健身教练或心理咨询师。受众 35—55 岁。')
    L.append('红线：不制造年龄/身材焦虑，不卖成功学，不写鸡汤；不提供诊断治疗用药建议；')
    L.append('区分相关与因果；争议同时呈现两方；不编造个人经历。')
    L.append('')
    L.append('请基于下方候选池完成：')
    L.append('1) 按五维（共鸣 25 / 认知 25 / 契合 25 / 表达空间 15 / 传播 10，满分 10）'
             '逐条打分并写一句理由，标注可信度高/中/低；')
    L.append('2) 最多推荐 3 条选题（可 0 条），逐条给出：为什么值得做、核心观点、'
             '可结合的真实观察、待核实信息、标题方向 2—3 个；')
    L.append('3) 把暂不适合拍但值得跟踪的话题列入「持续关注」；')
    L.append('4) 把应排除的条目及原因列入「不推荐」。')
    L.append('信息如下：')
    L.append('')
    for it in candidates:
        L.append('- 标题：%s' % (it.get('zh_title') or it['title']))
        L.append('  来源：%s（%s）｜领域：%s｜时效：%s｜全文：%s' % (
            it['source'], it['kind'], it['topic'], it['age_tier'],
            '正文' if it['full_text'] else '部分内容'))
        L.append('  摘要：%s' % (it.get('zh_summary') or it['body'])[:300])
        L.append('  链接：%s' % it['link'])
        L.append('')
    L.append('```')
    L.append('')

    # 四、持续关注
    L.append('## 四、值得持续关注的主题')
    L.append('')
    L.append('记录暂不适合做成视频、但值得以后继续跟踪的研究、现象和话题：缺什么素材、'
             '何时条件成熟再考虑。')
    L.append('')

    # 五、不推荐
    L.append('## 五、今日不推荐的内容')
    L.append('')
    if excluded:
        L.append('| 标题 | 来源 | 排除原因 |')
        L.append('|---|---|---|')
        for it in excluded[:40]:
            L.append('| %s | %s | %s |' % (
                it['title'][:50], it['source'], it['reason']))
    else:
        L.append('无排除条目。')
    L.append('')
    return '\n'.join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=10, help='候选条目上限（5—10）')
    ap.add_argument('--no-seen', action='store_true')
    ap.add_argument('--no-translate', action='store_true')
    args = ap.parse_args()

    feeds = json.loads((ROOT / 'feeds.json').read_text('utf-8'))
    global TOPICS
    TOPICS = json.loads((ROOT / 'topics.json').read_text('utf-8'))['topics']

    now = dt.datetime.now(dt.timezone.utc)
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()

    seen = {} if args.no_seen else load_seen()
    seen_links = set()
    cache = {}
    if TRANS_FILE.exists():
        try:
            cache = json.loads(TRANS_FILE.read_text('utf-8'))
        except Exception:
            cache = {}

    pool, excluded = [], []
    report = {'total': len(feeds), 'ok': 0, 'fetched': 0, 'hits': 0,
              'full_text': 0, 'partial': 0, 'detail': []}

    for feed in feeds:
        name = feed['name']
        try:
            items = fetch_source(feed)
            status, err = 'ok', ''
        except Exception as e:
            items, status, err = [], False, type(e).__name__ + ': ' + str(e)[:80]

        hit, full, partial = 0, 0, 0
        detail = {'name': name, 'kind': feed['kind'], 'fetched': len(items),
                  'hit': 0, 'full_text': 0, 'status': status}
        for raw in items:
            key = raw['link'].split('?')[0]
            if key in seen_links or key in seen:
                continue
            seen_links.add(key)
            it = normalize(feed, raw, now)
            if it['reason']:
                excluded.append(it)
                continue
            hit += 1
            if it['full_text']:
                full += 1
            else:
                partial += 1
            pool.append(it)
        detail['hit'] = hit
        detail['full_text'] = full
        detail['status'] = 'ok' if status == 'ok' else err
        report['detail'].append(detail)
        report['fetched'] += len(items)
        report['hits'] += hit
        report['full_text'] += full
        report['partial'] += partial
        if status == 'ok':
            report['ok'] += 1
        print('[%s] %s: %d items, %d hits' % (status, name, len(items), hit))

    # 翻译
    trans_n = 0
    if not args.no_translate:
        trans_n = translate_targets(pool, cache)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        TRANS_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=0), 'utf-8')

    candidates = select_candidates(pool, args.top)

    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    (DIGEST_DIR / ('%s.md' % today)).write_text(
        render_digest(today, candidates, excluded, report, trans_n), 'utf-8')
    slim_excluded = [{'title': i['title'], 'source': i['source'],
                      'reason': i['reason']} for i in excluded]
    (DIGEST_DIR / ('%s.json' % today)).write_text(json.dumps(
        {'date': today, 'generated': now.isoformat(), 'report': report,
         'candidates': candidates, 'excluded': slim_excluded},
        ensure_ascii=False, indent=2, default=str), 'utf-8')

    for it in candidates:
        seen[it['link'].split('?')[0]] = today
    save_seen(seen, today)

    files = sorted([p.stem for p in DIGEST_DIR.glob('*.md') if p.stem != 'index'],
                    reverse=True)
    idx = ['# 选题日报归档', '']
    for d in files:
        idx.append('- [%s](%s.md)' % (d, d))
    (DIGEST_DIR / 'index.md').write_text('\n'.join(idx) + '\n', 'utf-8')

    print('\n完成：digests/%s.md（候选 %d 条，排除 %d 条）' % (
        today, len(candidates), len(excluded)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
