#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''
「观自在の闲里拾趣」每日选题采集器（精修管线）

一条管线，六个方向：中年生活与人生转变 / 心理学与行为研究 / 女性与现实生活 /
社会变化与消费观察 / 文化阅读与思想 / 科技与信息时代。

分工：
  - 脚本负责：抓取、去重、来源与类型识别、正文/摘要提取、方向归类、时效分层、
    相关性门槛与基础质量信号；不做五维语义打分，不自动把文章转成视频。
  - 大模型/人工负责：五维评分、评分理由、可信度评定、优先推荐选题。

五维评分（满分 10，权重）：共鸣 25 / 认知 25 / 契合 25 / 表达空间 15 / 传播 10。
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

# ---------- 格式黑名单：元信息 / 播客 / 通讯 / 日历 / 推广 / 合集 ----------
BAD_TITLE = re.compile(
    r'(methodology|methods|appendix|executive summary|table of contents|'
    r'contents|correction|editor.s note|how we did|survey methodology|'
    r'acknowledg?e?ments|credits|affiliations|newsletter|digest|calendar|'
    r'what it.s like to be|obituary|obit|episode|podcast|encore|series|'
    r'member spotlight|spotlight|profile of|meet our|staff profile)', re.I)
BAD_URL = re.compile(
    r'/podcast(s)?/|/episode/|buzzsprout|knowledge-project|/newsletter/|'
    r'newsletter/|/episode-', re.I)
FORMAT_BODY = re.compile(
    r'\{embed=|\[buzzsprout|player=\'true\'|player="true"|subscribe\s*↗|'
    r'click here to subscribe|follow us on|happiness calendar|'
    r'daily happiness guide|sign up for our newsletter|episode transcript', re.I)
LISTICLE = re.compile(
    r'(our favorite|most-read|most read|most popular|best of|book list|'
    r'books of 20|roundup|top \d+|top (six|five|ten|seven|eight|nine|three|four|two)|'
    r'podcast episodes|things to read|six insights|five insights|'
    r'what we.re reading|crossword|sudoku|puzzle|hottest book|book to carry)', re.I)

# ---------- 主题黑名单：时政 / 动物生态 / 临床疾病 / 金融创业 / 娱乐体育 / 工程设备 / 灾害 ----------
POLITICS = ['united nations', 'un still fit', 'un fit for purpose',
            'sudan', 'gaza', 'israel', 'ukraine', 'trump',
            'biden', 'election', 'parliament', 'senate', 'congress', 'nato',
            'putin', 'ceasefire', 'military', 'war in', 'white house',
            'secretary-general', 'sanctions', 'government shutdown', 'vote',
            'russia', 'ukraine war', 'syria', 'iran', 'israeli', 'palestinian',
            'cuba', 'menace', 'threat to the us', 'tariff', 'president',
            'pep band', 'marine band', 'first lady']

OFFTOPIC = {
    '动物/生态/硬科学': [
        'bee', 'bees', 'colony', 'honey', 'pollinator', 'ant', 'ant-plant',
        'fungus', 'fish', 'bird', 'panda', 'dinosaur', 'fossil', 'extinct',
        'amphibian', 'reptile', 'mammal', 'canine', 'pet ', 'puppy', 'kitten',
        'dog', 'dogs', 'cat', 'collie', 'breed', 'crufts', 'baboon',
        'penguin', 'shark', 'elephant', 'wildlife', 'species', 'animal',
        'hyena', 'hyenas',
        'mouse', 'mice', 'rat', 'rodent', 'zebrafish', 'monkey', 'chimp',
        'prehistoric', 'canary', 'diplocaulus', 'frog', 'snake', 'turtle',
        'deer', 'insect', 'worm', 'coral', 'hive', 'caterpillar', 'butterfly',
        'black hole', 'gravitational wave', 'galaxy', 'universe', 'nasa',
        'spacecraft', 'asteroid', 'quantum', 'particle', 'semiconductor',
        'dark matter', 'hubble', 'telescope', 'orbit', 'moon', 'antarctica',
        'moiré', 'kondo', 'lattice', 'physics', 'forest',
        'ecosystem', 'marine', 'plant', 'bacterial', 'fungus-farming',
        'ant-plant', 'amphibian', 'wildfire',
        'genome', 'draft genome', 'genome sequence', 'lactobacillus',
        'plantibacillus', 'lactiplantibacillus', 'bacterium', 'bacteria',
        'microbiome', 'microbial', 'cell line', 'in vitro', 'in vitro study',
        'theorem', 'riemann', 'mathematics', 'million lines', 'benchmark',
        'neural network', 'algorithm proof', 'plateau', 'tibetan',
        'climate-adaptive', 'sojourning', 'rhythmanalysis', 'pastoral',
        'adaptation ecology', 'math', 'mathematical', 'proof', 'greatest mystery',
        'exomoon', 'exoplanet', 'orbiting', 'planets beyond', 'solar system'],
    '临床/疾病/用药': [
        'cancer', 'tumor', 'tumour', 'therapy', 'treatment', 'infection',
        'virus', 'vaccine', 'pregnancy', 'infant', 'pediatric',
        'clinical', 'abortion', 'diabetes', 'liver', 'renal',
        'kidney', 'triglyceride', 'cholesterol', 'hypertension',
        'blood pressure', 'syndrome', 'biomarker', 'suicide', 'gun',
        'ebola', 'malaria', 'flu', 'glp-1', 'semaglutide', 'ozempic',
        'alzheimer', 'parkinson', 'plaque', 'dementia', 'stroke',
        'schizophrenia', 'patient', 'surgery', 'drug', 'heart', 'cardiac',
        'cardiovascular', 'reverse aging', 'anti-aging', 'cardiology',
        'cooking fuel', 'unclean', 'indoor air', 'stove', 'biomass fuel',
        'pollution', 'lung', 'respiratory', 'spinal', 'occupational health',
        'computer vision', 'spinal health', 'occupational injury', 'fall risk',
        'heartbeat', 'fibrillation', 'atrial', 'heart rhythm', 'meningitis',
        'electricity', 'health facility', 'reduces deaths', 'save lives',
        'power supply', 'sterilisation', 'diagnostic equipment', 'mortality',
        'developing country', 'vaccines'],
    '金融/创业/企业叙事': [
        'saas', 'valuation', 'ipo', 'funding round', 'startup',
        'enterprise software', 'marketing funnel', 'equity', 'stock',
        'investor', 'investment', 'hedge fund', 'acquisition', 'acquirer',
        'turnaround', 'ceo', 'founder', 'venture', 'billionaire', 'market cap',
        'crypto', 'blockchain', 'tariff', 'supply chain', 'cybersecurity',
        'cloud computing', 'enterprise', 'private equity', 'earnings',
        'revenue', 'opendoor', 'ackman', 'billion', 'synergy', 'm&a',
        'merger', 'acquirers', 'shareholder', 'board', 'boardroom',
        'activist', 'nvidia', 'buffett', 'warren', 'second-in-command',
        'activist investor', 'board review', 'ecommerce', 'agentic',
        'customer care', 'customer service', 'frontrunner', 'data quality',
        'identity intelligence', 'data problem', 'customer outcome',
        'customer experience', 'state of customer', 'telecom',
        'telecommunications', 'market share', 'value proposition',
        'unique advantage', 'competitors', 'escalation era',
        'multinational', 'global market', 'emerging market', 'compete with',
        'competitive edge', 'brand strategy', 'go-to-market',
        'game theory', 'competitor’s next', 'anticipate your competitor',
        'fashion', 'luxury brand', 'domestic champion', 'global challenger',
        'fashion company', 'brand competition', 'out-invent', 'out-execute',
        'cofounder', 'co-founder', 'entrepreneur', 'future-back',
        'turning ideas into companies', 'moderna', 'flagship pioneering',
        'cpg', 'consumer packaged goods', 'growth equation', 'global ceo',
        'local brands', 'global ceo’s perspective'],
    '娱乐/体育/影视': [
        'nfl', 'football', 'olympic', 'box office', 'celebrity', 'actor',
        'actress', 'film review', 'movie review', 'recipe', 'hip-hop',
        'rap', 'album', 'concert', 'film', 'movie', 'sports', 'soccer',
        'tennis', 'basketball', 'baseball', 'racing', 'singer', 'song',
        'boxing', 'championship', 'soft power', 'sovereignty', 'geopolitics',
        'ferrari', 'formula 1', 'formula one', 'team boss', 'grand prix', 'f1',
        'hollywood', 'eastwood', 'actor, producer', 'grossed', 'legend who',
        'film legend', 'director', 'obituary of'],
    '工程/设备/康复器械': [
        'mechanical cost', 'gait monitoring', 'inertial measurement',
        'prosthetic', 'prosthetic', 'implant', 'wearable device', 'sensor',
        'robotics', 'exoskeleton', 'rehabilitation device',
        'transportation', 'civil aviation', 'aviation engineer'],
    '灾害/事故': [
        'tsunami', 'earthquake', 'volcano', 'hurricane', 'flood', 'drought',
        'disaster', 'catastrophe', 'tornado', 'avalanche',
        'climate change', 'climate', 'global warming', 'heatwave', 'heat wave',
        'unprecedented heat', 'recorded history', 'heat like'],
    '宏观宗教/地缘': [
        'religious', 'buddhist', 'buddhism', 'church', 'denomination',
        'scripture', 'scriptural', 'landscape globally', 'proselytize',
        'geopolitical', 'foreign policy', 'sovereignty', 'soft power',
        'battleship', 'warship', 'havana', 'spanish-american', 'naval',
        'uss maine', 'naval history'],
    '伤害/犯罪': [
        'violence', 'perpetration', 'assault', 'murder', 'abuse', 'crime',
        'stabbing', 'shooting', 'harassment', 'homicide', 'sexual assault',
        'racism', 'racial', 'racist', 'racial discrimination'],
}

TOPICS = []

# 正文命中即排除的硬离题类（安全/地缘/伤害/灾害）；其余为软离题类，允许标题保护
HARD_OFFTOPIC = {'宏观宗教/地缘', '伤害/犯罪', '灾害/事故'}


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


def clean_summary(s):
    """去掉订阅/嵌入/播客导航等网页 boilerplate，只保留可读正文。"""
    if not s:
        return ''
    s = FORMAT_BODY.sub(' ', s)
    s = re.sub(r'\{embed="[^"]*"\}', ' ', s)
    s = re.sub(r'\[buzzsprout[^\]]*\]', ' ', s)
    s = re.sub(r'subscribe[^.]*\.?', ' ', s, flags=re.I)
    s = strip_html(s)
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
    text = text.lstrip('﻿').strip()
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


# ---------- 归类：high 信号必须至少命中 1 个 ----------
def hits(text, kws):
    return [k for k in kws if re.search(r'\b' + re.escape(k) + r'\b', text, re.I)]


def classify(blob):
    scored = []
    for t in TOPICS:
        high = hits(blob, t['high'])
        weak = hits(blob, t.get('weak', []))
        if not high:
            continue
        score = 3 * len(high) + len(weak)
        scored.append((t['topic'], score, len(high)))
    if not scored:
        return None
    scored.sort(key=lambda x: (-x[2], -x[1]))
    return scored[0][0]


def _word_hit(word, blob):
    if ' ' in word or '-' in word:
        return word in blob
    variants = [word, word + 's', word + 'es', word + 'ed', word + 'ing',
                word + 'er', word + 'ers']
    if word.endswith('y'):
        variants += [word[:-1] + 'ies', word[:-1] + 'ier']
    alt = '|'.join(re.escape(v) for v in variants)
    return re.search(r'\b(?:' + alt + r')\b', blob) is not None


def off_topic_cats(blob):
    return [cat for cat, words in OFFTOPIC.items()
            if any(_word_hit(w, blob) for w in words)]


def filter_reason(it):
    title, body, link = it['title'], it['body'], it['link']
    title_l = title.lower()
    blob = (title + ' ' + body).lower()
    if BAD_TITLE.search(title):
        return '格式为元信息/合集/通讯/日历/访谈，非选题'
    if BAD_URL.search(link):
        return '播客/访谈剧集或通讯链接，不可直接成稿'
    if FORMAT_BODY.search(body):
        return '页面含订阅/嵌入/播客推广等无效内容'
    if LISTICLE.search(title):
        return '清单体/合集，不适合单条选题'
    topic = classify(blob)

    def title_hit(words):
        return any(_word_hit(w, title_l) for w in words)

    # 时政：严格判定，标题/正文出现敏感词即排除（安全优先，不为放宽牺牲准确性）。
    if any(_word_hit(w, blob) for w in POLITICS):
        return '时政敏感话题，偏离账号定位'
    cats = off_topic_cats(blob)
    if cats:
        hard = [c for c in cats if c in HARD_OFFTOPIC]
        if hard:
            return '主题偏离（%s）' % hard[0]
        title_cats = [c for c in cats if title_hit(OFFTOPIC[c])]
        # 软离题类：仅当离题词出现在标题、或文章无方向信号时排除；
        # 仅正文偶然提及、且标题归入某方向的条目保留。
        if topic is None or title_cats:
            return '主题偏离（%s）' % (title_cats[0] if title_cats else cats[0])
    if topic is None:
        return '仅弱通用词，未归入六个方向'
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
            if zh and re.search(r'[一-鿿]', zh):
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


STUDY_RE = re.compile(
    r'\b(study|studies|research|researchers|participants|sample|survey|'
    r'surveyed|cohort|experiment|analysis|analyzed|trial|interviewed)\b', re.I)
DATA_RE = re.compile(r'\d+(?:\.\d+)?%|\b\d{2,}\b')


def clean_author(a):
    if not a:
        return ''
    a = re.sub(r'https?://\S+', '', a)
    a = re.split(r'\s+(is the|is author|president|managing editor|author of|'
                 'professor|founder|CEO|is the author)', a)[0]
    return re.sub(r'\s+', ' ', strip_html(a)).strip()


def normalize(feed, raw, now):
    it = dict(raw)
    it['source'] = feed['name']
    it['kind'] = feed['kind']
    it['lang'] = feed.get('lang', 'en')
    it['author'] = clean_author(it.get('author', ''))
    it['body'] = clean_summary(it.get('body', ''))
    it['summary'] = clean_summary(it.get('summary', ''))
    blob = (it['title'] + ' ' + it['body']).strip()
    it['topic'] = classify(blob)
    if it['date']:
        it['age_days'] = max(0.0, (now - it['date']).total_seconds() / 86400.0)
    else:
        it['age_days'] = None
    it['age_tier'] = age_tier(it['age_days'])
    it['has_study'] = bool(STUDY_RE.search(it['body']))
    it['has_data'] = bool(DATA_RE.search(it['body']))
    body_ok = len(it['body']) >= 200 and not it.get('meta_only')
    it['full_text'] = body_ok
    if not body_ok:
        it['partial'] = True
        if it.get('meta_only'):
            it['partial_note'] = '仅获取题录元数据，无摘要/正文，不可高置信度推荐'
        elif len(it['body']) < 120:
            it['partial_note'] = '未获取全文，仅有短摘要，结论需核实原文'
        else:
            it['partial_note'] = '正文不完整，未获取全文'
    else:
        it['partial'] = False
        it['partial_note'] = ''
    it['reason'] = filter_reason(it)
    if it['reason'] is None and len(it['body']) < 80 and not (it['has_study'] or it['has_data']):
        it['reason'] = '内容过短，仅有标题或导航信息，无具体内容'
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
    # 基础排序：全文 > 有研究/数据 > 近期；此为相关性排序，不做五维打分
    def rank_key(x):
        concrete = 1 if (x['has_study'] or x['has_data']) else 0
        return (1 if x['full_text'] else 0, concrete,
                x['date'] or dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc))
    pool = sorted(pool, key=rank_key, reverse=True)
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
def quality_tags(it):
    tags = []
    if it['full_text']:
        tags.append('已读正文')
    else:
        tags.append('未获取全文')
    if it['has_study']:
        tags.append('含研究/调查')
    if it['has_data']:
        tags.append('含具体数据')
    return '、'.join(tags)


def item_block(it, idx):
    zh = it.get('zh_title') or it['title']
    lines = ['### %d. %s' % (idx, zh), '']
    if it.get('zh_title'):
        lines.append('- 英文原标题：%s' % it['title'])
    meta = '- 来源：%s（%s）' % (it['source'], it['kind'])
    if it.get('author'):
        meta += '　｜　作者：%s' % it['author']
    meta += '　｜　%s　｜　方向：%s' % (it['age_tier'], it['topic'])
    lines.append(meta)
    lines.append('- 质量信号：%s' % quality_tags(it))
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


def render_digest(today, candidates, excluded, report, cache_n, classics=None):
    classics = classics or []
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

    L.append('## 一、今日信息概览')
    L.append('')
    L.append('| 来源 | 类型 | 抓取 | 有效 | 全文可读 | 状态/备注 |')
    L.append('|---|---|---|---|---|---|')
    for r in report['detail']:
        note = 'OK' if r['status'] == 'ok' else r['status']
        L.append('| %s | %s | %d | %d | %d | %s |' % (
            r['name'], r['kind'], r['fetched'], r['hit'], r['full_text'], note))
    L.append('')

    L.append('## 二、今日优质信息（候选，按方向分组）')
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
    L.append('你是「观自在の闲里拾趣」的选题编辑。作者是年过半百、做过图书编辑的普通女性，'
             '喜欢阅读、跑步、徒步，不是医生、营养师、健身教练或心理咨询师。受众 35—55 岁。')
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
        L.append('  来源：%s（%s）｜方向：%s｜时效：%s｜%s' % (
            it['source'], it['kind'], it['topic'], it['age_tier'], quality_tags(it)))
        L.append('  摘要：%s' % (it.get('zh_summary') or it['body'])[:300])
        L.append('  链接：%s' % it['link'])
        L.append('')
    L.append('```')
    L.append('')

    L.append('## 四、值得持续关注的主题')
    L.append('')
    L.append('记录暂不适合做成视频、但值得以后继续跟踪的研究、现象和话题：缺什么素材、'
             '何时条件成熟再考虑。')
    L.append('')
    if classics:
        L.append('### 长期阅读素材（30 天以上，不进入今日最新候选）')
        L.append('')
        for it in classics[:10]:
            L.append('- %s（%s，%s）｜%s' % (
                it['title'], it['source'], it['age_tier'], it['link']))
        L.append('')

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
    ap.add_argument('--top', type=int, default=12, help='候选条目上限（10—15）')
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

    trans_n = 0
    if not args.no_translate:
        trans_n = translate_targets(pool, cache)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        TRANS_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=0), 'utf-8')

    recent_pool = [x for x in pool if x['age_days'] is None or x['age_days'] <= 30]
    classic_pool = [x for x in pool if x['age_days'] is not None and x['age_days'] > 30]
    candidates = select_candidates(recent_pool, args.top)

    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    (DIGEST_DIR / ('%s.md' % today)).write_text(
        render_digest(today, candidates, excluded, report, trans_n, classic_pool), 'utf-8')
    slim_excluded = [{'title': i['title'], 'source': i['source'],
                      'reason': i['reason']} for i in excluded]
    (DIGEST_DIR / ('%s.json' % today)).write_text(json.dumps(
        {'date': today, 'generated': now.isoformat(), 'report': report,
         'candidates': candidates, 'classics': classic_pool,
         'excluded': slim_excluded},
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
