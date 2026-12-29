#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''
「观自在の闲里拾趣」每日选题采集器（双线路）

life 线：生活观察 / 个人成长 / 人生思考（原有五个方向，三维评分）
health 线：运动科学 / 营养与体重 / 女性与年龄 / 睡眠恢复与代谢 / 健康科技（五维 5 分制）

标题与摘要自动翻成中文（机器翻译，只当理解用）。

产物：
  digests/YYYY-MM-DD.md        生活线日报
  digests/health-YYYY-MM-DD.md  健康线日报
  digests/YYYY-MM-DD.json       生活线结构化数据
  digests/health-YYYY-MM-DD.json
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

# ---------- 生活线关键词 ----------
HOOKS = re.compile(
    r'(why |how |secret|science of|truth about|case for|case against|'
    r'what we get wrong|nobody|the end of|is over|actually|really|myth|'
    r'better way|hard truth|what .* taught me|i tried|in defence of|in defense of)',
    re.I)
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

BAD_TITLE = re.compile(
    r'^\s*(methodology|methods|appendix|about|data|executive summary|'
    r'table of contents|correction|editor.s note|how we did|survey methodology)',
    re.I)
LISTICLE = re.compile(
    r'(our favorite|most-read|most read|most popular|best of|book list|'
    r'books of 20|roundup|top \d+|podcast episodes|things to read|'
    r'what we.re reading)', re.I)
POLITICS = ['united nations', 'sudan', 'gaza', 'israel', 'ukraine', 'trump',
            'biden', 'election', 'parliament', 'senate', 'congress', 'nato',
            'putin', 'ceasefire', 'military', 'war in', 'white house',
            'secretary-general', 'sanctions']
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
    '人生与个人成长': 2.0, '女性成长与现实生活': 2.0, '社会现象与生活观察': 1.8,
    '心理学哲学与认知': 1.5, '生活方式与精神生活': 1.2,
}

# ---------- 健康线关键词 ----------
HLIFE = ['women', 'woman', 'menopause', 'perimenopause', 'midlife', 'older',
         'aging', 'weight', 'sleep', 'fitness', 'exercise', 'diet', 'muscle',
         'bone', 'body composition', 'metabolism', 'sedentary', 'longevity',
         'lifespan', 'steps', 'walking', 'protein', 'fasting', 'glucose',
         'insulin', 'cortisol', 'hrv', 'heart rate', "women's health",
         'middle-aged', 'resting heart rate', 'strength', 'nutrition',
         'meditation', 'mindfulness', 'mediterranean', 'resistance']
HEVID = ['randomized', 'controlled trial', 'rct', 'placebo', 'double-blind',
         'meta-analysis', 'systematic review', 'cohort', 'longitudinal',
         'observational', 'cross-sectional', 'evidence']
HNOVEL = ['myth', 'rethink', 'challenge', 'contradict', 'debunk', 'contrary',
          'conventional', 'surprising', 'reassess', 'question', 'revisit',
          'rethinking', 'wrong', 'misconception']
HPRACT = ['how to', 'guide', 'tips', 'workout', 'strength', 'walking',
          'protein', 'fasting', 'meal', 'sleep', 'training', 'steps', 'habit',
          'routine', 'strategy', 'approach', 'plan', 'practice', 'supplement',
          'recover', 'stretch', 'balance', 'nutrition', 'diet', 'exercise',
          'meditation', 'mindfulness', 'mediterranean']
HSCENE = ['morning', 'kitchen', 'supermarket', 'grocery', 'park', 'walking',
          'running', 'gym', 'home', 'daily', 'bedroom', 'evening', 'commute',
          'street', 'table']
HTENSION = ['why', 'what', 'how', 'risk', 'should', 'myth', 'wrong', 'truth',
            'common', 'actually', 'really', 'biggest', 'misconception']

# 健康线排除：生态/动物/植物题材 + 疾病诊疗/药物题材 + 敏感社会议题（本号做生活方式，不做医疗）
HEALTH_OFFTOPIC = ['elephant', 'ant-plant', 'fungus-farming', 'forest', 'ecosystem',
                   'species', 'bird', 'marine', 'plant', 'bacterial', 'cancer',
                   'tumor', 'tumour', 'patient', 'therapy', 'treatment',
                   'infection', 'virus', 'vaccine', 'dementia', 'stroke',
                   'heart attack', 'hospitalization', 'depression', 'anxiety disorder',
                   'schizophrenia', 'pharmaceutical', 'surgery', 'pregnancy',
                   'infant', 'pediatric', 'children', 'adolescent', 'clinical',
                   'abortion', 'diabetes', 'liver', 'renal', 'kidney',
                   'glomerular', 'egfr', 'triglyceride', 'cholesterol',
                   'hypertension', 'blood pressure', 'syndrome', 'biomarker',
                   'perfusion', 'neurovascular', 'fatty liver', 'masld',
                   'chronic disease', 'chronic diseases', 'depressive', 'suicide',
                   'racism', 'gun', 'ebola', 'malaria', 'flu', 'abortion law',
                   'tsunami', 'disaster', 'unesco', 'ozempic', 'glp-1',
                   'semaglutide', 'alzheimer', 'parkinson', 'plaque', 'antarctica',
                   'ozone', 'plastic', 'supermaterial', 'microbe', 'genome',
                   'fnirs', 'embryo', 'arctic', 'moon', 'baboon', 'fish', 'canine',
                   'heartbeat', 'arrhythmia', 'heart rhythm', 'blood pressure',
                   'pregnanc', 'hypotension', 'beetroot']

HEALTH_ANGLES = {
    '运动科学与健身': '从一个常见运动场景切入（快走、公园、小区楼下）→ 讲这项研究改变了哪个旧观念 → 落到普通人能改的一个小动作',
    '营养与体重管理': '从饭桌上的一个选择切入（主食、加餐、空腹晨练）→ 讲研究到底说了什么、没说什么 → 不推销任何饮食法',
    '女性与年龄增长': '从身体变化的一个感受切入（力气、睡眠、体重）→ 给一个有依据的解释 → 不渲染年龄焦虑',
    '睡眠恢复与代谢': '从晚上睡不着、白天累的场景切入 → 讲睡眠/恢复与身体的关系 → 落到一个可操作的习惯',
    '健康科技与趋势': '从手表上的一个数据切入（步数、心率、睡眠分）→ 讲这类数据能说明什么、不能说明什么',
}
KIND_SCORE_H = {'学术研究': 1.2, '调查数据': 1.2, '媒体报道': 0.8, '个人观点': 0.5}

MONTHS = {m: i for i, m in enumerate(
    ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep',
     'Oct', 'Nov', 'Dec'], 1)}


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


def parse_pubmed_date(s):
    if not s:
        return None
    parts = s.split()
    try:
        y = int(parts[0])
        if len(parts) < 2:
            # 只有年份，无法判断月份，不参与时效过滤，避免被当成 1 月 1 日过期淘汰
            return None
        month = MONTHS.get(parts[1], 1)
        day = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 1
        return dt.datetime(y, month, day, tzinfo=dt.timezone.utc)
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


def fetch_eutils(feed, retmax=20):
    '''PubMed E-utilities：esearch 取 PMID，esummary 取题录，efetch 取摘要。'''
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
            n = local(c.tag)
            if n == 'pmid':
                pmid = flat(c)
            elif n == 'abstracttext':
                text += ' ' + flat(c)
        abs_map[pmid] = strip_html(text)
    items = []
    for pid in ids:
        r = sm[pid]
        items.append({
            'title': strip_html(r.get('title', '')),
            'link': 'https://pubmed.ncbi.nlm.nih.gov/%s/' % pid,
            'date': parse_pubmed_date(r.get('pubdate', '')),
            'summary': abs_map.get(pid, ''),
            'source_journal': r.get('fulljournalname') or r.get('source', 'PubMed'),
            'pubdate': r.get('pubdate', ''),
        })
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


def evidence_grade(blob):
    b = blob.lower()
    if re.search(r'random(ized)? (controlled )?trial|\brct\b|double-blind|placebo-controlled', b):
        return '随机对照试验（RCT）'
    if 'meta-analysis' in b or 'meta analysis' in b:
        return 'Meta 分析'
    if 'systematic review' in b:
        return '系统综述'
    if 'cohort' in b or 'longitudinal' in b or 'observational' in b:
        return '观察性研究'
    if 'cross-sectional' in b:
        return '横断面研究（观察性）'
    if any(w in b for w in ['mice', 'mouse', 'rats', 'rat ', 'animal study']):
        return '动物实验（结论不可直接外推到人）'
    if any(w in b for w in ['commentary', 'editorial', 'perspective', 'expert opinion']):
        return '专家观点/评论'
    return '研究类型未注明（摘要信息不足）'


def type_tags(blob):
    b = blob.lower()
    tags = []
    if any(w in b for w in ['study', 'trial', 'analysis', 'cohort', 'survey', 'findings', 'review']):
        tags.append('新研究')
    if any(w in b for w in ['myth', 'rethink', 'challenge', 'contradict', 'debunk',
                            'reassess', 'contrary', 'conventional wisdom']):
        tags.append('新观念')
    if any(w in b for w in ['how to', 'guide', 'tips', 'strategy', 'workout',
                            'habit', 'routine', 'approach', 'steps', 'plan']):
        tags.append('新方法')
    if any(w in b for w in ['debate', 'disagree', 'controversy', 'conflicting', 'opposing']):
        tags.append('争议')
    return tags or ['其他']


def score_health(it, topics, weight, now, max_age=30.0, min_score=1.25):
    title, summary = it['title'], it['summary']
    blob = title + ' ' + summary
    low = blob.lower()
    if BAD_TITLE.match(title) or LISTICLE.search(title):
        it['_why'] = 'bad_title'
        return None
    # 无关词只在标题上过滤，避免摘要里带疾病词的合法生活方式研究被误杀
    if any(w in title.lower() for w in HEALTH_OFFTOPIC):
        it['_why'] = 'offtopic'
        return None

    matched = []
    for t in topics:
        s = 0.0
        for kw in t['kw']:
            s += 3.0 * count_hits(title, kw) + 1.0 * count_hits(summary, kw)
        if s > 0:
            matched.append((t['topic'], s))
    if not matched:
        it['_why'] = 'no_topic'
        return None
    matched.sort(key=lambda x: -x[1])
    primary = matched[0][0]

    age_days = None
    if it['date']:
        age_days = max(0.0, (now - it['date']).total_seconds() / 86400.0)
        if age_days > max_age:
            it['_why'] = f'age {age_days:.0f}d'
            return None

    hlife = distinct_hits(blob, HLIFE)
    hevid = distinct_hits(blob, HEVID)
    hnovel = distinct_hits(blob, HNOVEL)
    hpract = distinct_hits(blob, HPRACT)
    hscene = distinct_hits(blob, HSCENE)
    htension = distinct_hits(blob, HTENSION)
    recency_norm = 0.5 if age_days is None else max(0.0, (max_age - age_days) / max_age)

    attention = min(5, 1.1 * hlife + 0.4 * hscene)
    science = min(5, 0.9 * hevid + KIND_SCORE_H.get(it.get('kind', '媒体报道'), 0.8))
    if 'RCT' in it.get('_ev', '') or 'Meta' in it.get('_ev', '') or '综述' in it.get('_ev', ''):
        science = min(5, science + 0.8)
    novelty = min(5, 1.1 * hnovel + 0.7 * recency_norm)
    practical = min(5, 0.9 * hpract + 0.4 * hscene)
    spread = min(5, 0.8 * htension + 0.5 * hscene + 1.2 * recency_norm)

    # 方法学/设备验证/统计建模类论文：离普通人日常较远，压低关注与实用分，避免压过生活方式科普
    methods_hit = any(m in title.lower() for m in
                      ['imu', 'bayesian', 'estimation', 'protocol', 'validation',
                       'cost of transport', 'regression', 'factorial', 'model',
                       'sensor', 'kinematic', 'cohort', 'cross-sectional'])
    if methods_hit:
        attention = attention * 0.8
        practical = practical * 0.5
    # 媒体科普一般更贴近日常表达，给一点实用度加成
    if it.get('kind') == '媒体报道':
        practical = min(5, practical + 0.6)
    total = round(0.30 * attention + 0.15 * science + 0.15 * novelty
                  + 0.30 * practical + 0.10 * spread, 2)

    if attention < 1.3:
        it['_why'] = f'attention {attention:.1f}'
        return None
    if total < min_score:
        it['_why'] = f'total {total:.2f} < {min_score}'
        return None

    ev = evidence_grade(blob)
    it['_ev'] = ev
    it['primary'] = primary
    it['score'] = total
    it['scores'] = {'attention': round(attention, 1), 'science': round(science, 1),
                   'novelty': round(novelty, 1), 'practical': round(practical, 1),
                   'spread': round(spread, 1)}
    it['evidence'] = ev
    it['tags'] = type_tags(blob)
    it['age_days'] = None if age_days is None else round(age_days, 1)
    return total


def limitation_note(it):
    ev = it['evidence']
    notes = []
    if '动物' in ev:
        notes.append('动物实验，结论不能直接套用到人身上')
    if '观察性' in ev:
        notes.append('观察性研究只能提示相关，不能当作因果结论')
    if '未注明' in ev:
        notes.append('摘要未交代样本量、研究周期与对象，需读原文核实')
    notes.append('单项研究不等于科学共识，引用前看样本量与可重复性')
    return '；'.join(notes)


# ---------- 翻译 ----------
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
    return ['问题式：为什么____？', '反常识式：关于____，我们可能一直想错了',
            '第一人称式：我____那年才明白']


def translate_targets(targets, cache):
    done = 0
    for it in targets:
        it['zh_title'] = translate(it['title'], cache)
        it['zh_summary'] = translate(it['summary'][:600], cache)
        if it['zh_title']:
            done += 1
    return done


# ---------- 生活线日报 ----------
def render_life_md(today, picks10, picks5, report, top_n):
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


# ---------- 健康线日报 ----------
def render_health_md(today, picks12, picks5, report):
    now_utc = dt.datetime.now(dt.timezone.utc)
    lines = []
    lines.append(f'# 观自在の闲里拾趣 · 健康 / 营养 / 减肥 选题 {today}')
    lines.append('')
    lines.append(f"生成 {now_utc:%Y-%m-%d %H:%M} UTC　｜　源 {report['ok']}/{report['total']}　｜　"
                 f"候选 {report['hits']} 条　｜　翻译 {report.get('translated', 0)}/{len({id(x) for x in picks12 + picks5})}　｜　"
                 f"五维 5 分制：关注 / 科学 / 新鲜 / 实用 / 传播")
    lines.append('')
    lines.append('> 健康线只做有依据的生活方式话题：不提供诊断治疗建议，不夸大效果，不制造身材和年龄焦虑。')
    lines.append('')

    lines.append('## 一、今日候选（10–12 条）')
    lines.append('')
    for i, it in enumerate(picks12, 1):
        s = it['scores']
        age = f"{it['age_days']:.0f} 天前" if it['age_days'] is not None else '时间未知'
        zh = it.get('zh_title') or ''
        lines.append(f"### {i}. {zh or it['title']}")
        lines.append('')
        if zh:
            lines.append(f"- 英文原标题：{it['title']}")
        lines.append(f"- 来源：{it['source']}（{it.get('kind', '媒体报道')}）　｜　{age}　｜　方向：{it['primary']}")
        lines.append(f"- 标签：{'、'.join(it['tags'])}　｜　证据等级：{it['evidence']}")
        lines.append(f"- 五维：关注 {s['attention']} / 科学 {s['science']} / 新鲜 {s['novelty']} / 实用 {s['practical']} / 传播 {s['spread']}　→　**{it['score']}**")
        body = it.get('zh_summary') or it['summary']
        if body:
            lines.append(f"- 摘要：{body[:320]}")
        lines.append(f"- 原文：{it['link']}")
        lines.append('')

    lines.append('## 二、精选 5 个选题')
    lines.append('')
    for i, it in enumerate(picks5, 1):
        s = it['scores']
        age = f"{it['age_days']:.0f} 天前" if it['age_days'] is not None else '时间未知'
        lines.append(f"### 选题 {i}｜{it['primary']}｜{it['score']} 分")
        lines.append('')
        lines.append(f"- 选题标题：{it.get('zh_title') or it['title']}")
        if it.get('zh_title'):
            lines.append(f"- 英文原标题：{it['title']}")
        journal = it.get('source_journal', '')
        journal_txt = f"（{journal}）" if journal and journal != 'PubMed' else ''
        lines.append(f"- 研究依据：{it['source']}{journal_txt}　{it.get('pubdate', age)}")
        lines.append(f"- 证据等级：{it['evidence']}")
        lines.append(f"- 类型标签：{'、'.join(it['tags'])}")
        lines.append(f"- 研究局限：{limitation_note(it)}")
        lines.append(f"- 对普通人的意义：与日常{it['primary']}相关；先弄清研究到底说了什么，不要直接照搬结论。")
        lines.append(f"- 视频切入角度：{HEALTH_ANGLES.get(it['primary'], FALLBACK_ANGLE)}")
        lines.append(f"- 五维：关注 {s['attention']} / 科学 {s['science']} / 新鲜 {s['novelty']} / 实用 {s['practical']} / 传播 {s['spread']}")
        lines.append('- 视频标题：' + '　｜　'.join(title_slots(it)))
        lines.append(f"- 原文：{it['link']}")
        lines.append('')

    lines.append('## 三、交给 AI 出稿（健康版，整段复制）')
    lines.append('')
    lines.append('```')
    lines.append('你是「观自在の闲里拾趣」的健康内容文案。作者年过半百女性，受众 35-55 岁。')
    lines.append('红线：不提供诊断/治疗/用药建议；不夸大减脂、运动、补剂功效；')
    lines.append('区分相关与因果；不制造年龄和身材焦虑；遇到争议同时呈现两方说法。')
    lines.append('')
    lines.append('请对下面每条信息输出：')
    lines.append('1) 选题标题（通俗、有吸引力，不夸大）')
    lines.append('2) 最新动态：发生了什么研究或观点变化')
    lines.append('3) 核心发现：研究具体发现了什么')
    lines.append('4) 研究依据：机构 / 期刊 / 日期 / 链接')
    lines.append('5) 证据等级：RCT / 观察性研究 / Meta 分析 / 系统综述 / 专家观点')
    lines.append('6) 研究局限：样本、对象、周期、能否外推')
    lines.append('7) 对普通人的意义：日常运动、饮食、作息上可以怎么参考')
    lines.append('8) 视频切入角度：一个普通人愿意看的日常问题')
    lines.append('9) 视频标题 2 个（20 字以内，不标题党）')
    lines.append('10) 60 秒口播稿：一个观点到底，从日常场景切入，结尾留一句可讨论的话')
    lines.append('')
    lines.append('信息如下：')
    for i, it in enumerate(picks5, 1):
        lines.append('')
        lines.append(f'[{i}] {it.get("zh_title") or it["title"]}')
        lines.append(f'    来源：{it["source"]}（{it.get("kind", "媒体报道")}）')
        lines.append(f'    原标题：{it["title"]}')
        lines.append(f'    摘要：{it.get("zh_summary") or it["summary"]}')
        lines.append(f'    证据等级：{it["evidence"]}')
        lines.append(f'    链接：{it["link"]}')
    lines.append('```')
    lines.append('')

    lines.append('## 四、各源动态')
    lines.append('')
    for r in report['detail']:
        if r['status'] == 'ok':
            lines.append(f"- OK　{r['name']}：{r['fetched']} 篇，命中 {r['hit']} 篇")
        else:
            lines.append(f"- 失败　{r['name']}：{r['status']}")
    lines.append('')
    return '\n'.join(lines)


def run_category(cat, feeds, topics, args, now, seen, seen_links):
    pool = []
    report = {'total': len(feeds), 'ok': 0, 'hits': 0, 'translated': 0, 'detail': []}
    for f in feeds:
        name = f.get('name')
        base = f.get('base') or f.get('url', '')
        try:
            if f.get('parser') == 'eutils':
                items = fetch_eutils(f)
            else:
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
            if cat == 'health':
                if score_health(it, topics, float(f.get('weight', 1.0)), now,
                               args.max_age, args.min_score_health) is None:
                    continue
            else:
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
        print(f'[{"ok" if ok else "fail"}] {name}: {len(items)} items, {hit} hits {err}')

    pool.sort(key=lambda x: -x['score'])
    top_n = 12 if cat == 'health' else args.top
    picks_top = pick(pool, top_n, per_source=3, per_topic=3)
    picks5 = pick(pool, 5, per_source=2, per_topic=1)
    return pool, picks_top, picks5, report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=10)
    ap.add_argument('--max-age', type=float, default=30.0)
    ap.add_argument('--min-score', type=float, default=3.0)
    ap.add_argument('--min-score-health', type=float, default=1.25)
    ap.add_argument('--no-seen', action='store_true')
    ap.add_argument('--no-translate', action='store_true')
    args = ap.parse_args()

    feeds = json.loads((ROOT / 'feeds.json').read_text('utf-8'))
    topics = json.loads((ROOT / 'topics.json').read_text('utf-8'))['topics']
    now = dt.datetime.now(dt.timezone.utc)
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()

    life_feeds = [f for f in feeds if f.get('category', 'life') == 'life']
    health_feeds = [f for f in feeds if f.get('category') == 'health']
    life_topics = [t for t in topics if t.get('category', 'life') == 'life']
    health_topics = [t for t in topics if t.get('category') == 'health']

    seen = {} if args.no_seen else load_seen()
    seen_links = set()

    life_pool, life_top10, life_pick5, life_report = run_category(
        'life', life_feeds, life_topics, args, now, seen, seen_links)
    health_pool, health_top12, health_pick5, health_report = run_category(
        'health', health_feeds, health_topics, args, now, seen, seen_links)

    cache = {}
    if TRANS_FILE.exists():
        try:
            cache = json.loads(TRANS_FILE.read_text('utf-8'))
        except Exception:
            cache = {}

    if not args.no_translate:
        life_targets = life_top10 + [it for it in life_pick5 if it not in life_top10]
        health_targets = health_top12 + [it for it in health_pick5 if it not in health_top12]
        life_report['translated'] = translate_targets(life_targets, cache)
        health_report['translated'] = translate_targets(health_targets, cache)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        TRANS_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=0), 'utf-8')
        print(f"翻译：生活 {life_report['translated']}/{len(life_targets)}，"
              f"健康 {health_report['translated']}/{len(health_targets)}")

    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    (DIGEST_DIR / f'{today}.md').write_text(
        render_life_md(today, life_top10, life_pick5, life_report, args.top), 'utf-8')
    (DIGEST_DIR / f'{today}.json').write_text(json.dumps(
        {'date': today, 'line': 'life', 'generated': now.isoformat(), 'report': life_report,
         'top': life_top10, 'picks5': life_pick5}, ensure_ascii=False, indent=2, default=str), 'utf-8')
    (DIGEST_DIR / f'health-{today}.md').write_text(
        render_health_md(today, health_top12, health_pick5, health_report), 'utf-8')
    (DIGEST_DIR / f'health-{today}.json').write_text(json.dumps(
        {'date': today, 'line': 'health', 'generated': now.isoformat(), 'report': health_report,
         'top': health_top12, 'picks5': health_pick5}, ensure_ascii=False, indent=2, default=str), 'utf-8')

    for it in life_top10 + health_top12:
        seen[it['link'].split('?')[0]] = today
    save_seen(seen, today)

    files = sorted([p.stem for p in DIGEST_DIR.glob('*.md') if p.stem != 'index'], reverse=True)
    idx = ['# 选题日报归档', '']
    for d in files:
        idx.append(f'- [{d}]({d}.md)')
    (DIGEST_DIR / 'index.md').write_text('\n'.join(idx) + '\n', 'utf-8')

    print(f"\n完成：digests/{today}.md（生活 {len(life_pool)} 条），"
          f"digests/health-{today}.md（健康 {len(health_pool)} 条）")
    return 0


if __name__ == '__main__':
    sys.exit(main())
