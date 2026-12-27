"""중앙일보·조선일보·동아일보 외교안보 섹션 신규 기사 → 텔레그램 알림.

환경변수: DIPLO_TELEGRAM_BOT_TOKEN, DIPLO_TELEGRAM_CHAT_ID (GitHub Secrets)
상태 파일: seen_diplo.json (이미 알린 기사 링크). 파일이 없으면 첫 실행에서 현재 기사를
'본 것'으로만 기록하고 알림은 보내지 않는다(과거 기사 폭탄 방지).
옵션: --dry-run  텔레그램 전송 없이 출력만
"""
import json, os, re, sys, html, time, datetime, urllib.parse, urllib.request

SEEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'seen_diplo.json')
KST = datetime.timezone(datetime.timedelta(hours=9))
UA = {'User-Agent': 'Mozilla/5.0'}
DRY = '--dry-run' in sys.argv

JOONGANG = [('diplomacy', '외교'), ('northkorea', '북한'), ('nk', '국방')]
CHOSUN = [('diplomacy-defense', '외교국방'), ('north_korea', '북한'), ('blue_house', '청와대')]
DONGA = [('Dip', '외교안보'), ('NK', '북한'), ('CWD', '대통령실')]


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:
            err = e
            time.sleep(3)
    raise RuntimeError(f'fetch failed {url}: {err}')


def clean(s):
    return re.sub(r'\s+', ' ', html.unescape(re.sub('<[^>]+>', '', s))).strip()


def joongang():
    out = []
    for sec, name in JOONGANG:
        h = get(f'https://www.joongang.co.kr/politics/{sec}?page=1')
        i = h.find('id="story_list"'); j = h.find('</ul>', i)
        for c in re.findall(r'<li class="card".*?</li>', h[i:j], re.S):
            m = re.search(r'article/(\d+)', c)
            t = re.search(r'class="headline">\s*<a[^>]*>(.*?)</a>', c, re.S)
            if not m or not t:
                continue
            d = re.search(r'class="date">(.*?)</p>', c)
            out.append(dict(paper='중앙', sec=name, title=clean(t.group(1)), author='',
                            date=d.group(1).strip() if d else '',
                            link=f'https://www.joongang.co.kr/article/{m.group(1)}'))
    return out


def joongang_author(link):
    try:
        m = re.search(r'<meta name="author" content="([^"]*)"', get(link))
        return html.unescape(m.group(1)).strip() if m else ''
    except Exception:
        return ''


def chosun_name(c):
    o = (c.get('additional_properties') or {}).get('original') or {}
    b = (o.get('byline') or '').strip()
    if b:
        tok = b.split()[0].split('=')[-1]
        if re.fullmatch(r'[가-힣]{2,4}', tok) and tok not in ('내셔널', '일본', '공동취재단'):
            return tok
    if o.get('lastName') or o.get('firstName'):
        return (o.get('lastName') or '') + (o.get('firstName') or '')
    return c.get('name', '').strip()


def chosun():
    out = []
    for sec, name in CHOSUN:
        q = json.dumps({"includeSections": f"/politics/{sec}", "includeContentTypes": "story", "size": 20, "offset": 0})
        d = json.loads(get('https://www.chosun.com/pf/api/v3/content/fetch/story-feed?query=' + urllib.parse.quote(q)))
        for s in d.get('content_elements', []):
            dt = datetime.datetime.fromisoformat(s['display_date'].replace('Z', '+00:00')).astimezone(KST)
            out.append(dict(paper='조선', sec=name, title=html.unescape(s['headlines']['basic']).strip(),
                            author=','.join(chosun_name(c) for c in s.get('credits', {}).get('by', []) if c.get('name')),
                            date=dt.strftime('%Y.%m.%d %H:%M'),
                            link='https://www.chosun.com' + s.get('canonical_url', '')))
    return out


def donga():
    out = []
    for sec, name in DONGA:
        h = get(f'https://www.donga.com/news/Politics/{sec}')
        i = h.find('<ul class="row_list">'); k = h.find('page_list_wrap', i)
        for c in re.findall(r"<article class='news_card'>.*?</article>", h[i:k if k > 0 else len(h)], re.S):
            m = re.search(r"href='(https://www\.donga\.com/news/Politics/article/all/(\d{8})/\d+/\d)'", c)
            t = re.search(r"<h4 class='tit'><a[^>]*>(.*?)</a>", c, re.S)
            if not m or not t:
                continue
            d = m.group(2)
            out.append(dict(paper='동아', sec=name, title=clean(t.group(1)), author='',
                            date=f'{d[:4]}.{d[4:6]}.{d[6:]}', link=m.group(1)))
    return out


def donga_author(link):
    try:
        h = get(link)
        by = re.search(r"<div class='byline'>(.*?)</div>", h, re.S)
        names = []
        for part in re.split(r'<br\s*/?>', by.group(1) if by else ''):
            m = re.match(r'\s*(?:[가-힣A-Za-z]+=)?([가-힣]{2,4})\s*(?:기자|특파원|논설위원|선임기자|전문기자|위원)', clean(part))
            if m:
                names.append(m.group(1))
        if names:
            return ','.join(dict.fromkeys(names))
        return '(뉴시스)' if re.search(r'=\s*뉴시스\]', h) else ''
    except Exception:
        return ''


def send(text):
    if DRY:
        print('[DRY]', text.replace('\n', ' | '))
        return
    tok, chat = os.environ['DIPLO_TELEGRAM_BOT_TOKEN'], os.environ['DIPLO_TELEGRAM_CHAT_ID']
    data = urllib.parse.urlencode({'chat_id': chat, 'text': text, 'disable_web_page_preview': 'false'}).encode()
    for i in range(3):
        try:
            urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/sendMessage', data, timeout=30).read()
            return
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(int(e.headers.get('Retry-After', '5')) + 1); continue
            raise
    time.sleep(1)


def quiet_hours():
    """방해 금지 시간(KST 00:00~05:30)이면 True — 이 시간엔 알림도 기록도 하지 않고 종료.
    밤사이 기사는 '본 것'으로 기록되지 않으므로 05:30 이후 첫 실행에서 몰아서 전송됨."""
    import datetime
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    return (now.hour, now.minute) < (5, 30)


def main():
    if quiet_hours() and '--force' not in sys.argv:
        print('방해 금지 시간(KST 00:00~05:30) — 알림 없이 종료')
        return
    first = not os.path.exists(SEEN)
    seen = {} if first else json.load(open(SEEN, encoding='utf-8'))  # link -> 처음 본 날짜
    arts, errors = [], []
    for fn in (joongang, chosun, donga):
        try:
            arts += fn()
        except Exception as e:
            errors.append(str(e)); print('ERROR', e, file=sys.stderr)
    # 같은 기사가 여러 섹션에 걸리면 한 번만, 섹션은 합쳐서 표시
    merged = {}
    for a in arts:
        if a['link'] in merged:
            if a['sec'] not in merged[a['link']]['sec']:
                merged[a['link']]['sec'] += '·' + a['sec']
        else:
            merged[a['link']] = dict(a)
    new = [a for l, a in merged.items() if l not in seen]
    if first:
        print(f'첫 실행: 현재 기사 {len(merged)}건을 기록만 하고 알림은 보내지 않음')
    else:
        for a in reversed(new):  # 목록은 최신순이므로 오래된 것부터 전송
            if a['paper'] == '중앙' and not a['author']:
                a['author'] = joongang_author(a['link'])
            if a['paper'] == '동아' and not a['author']:
                a['author'] = donga_author(a['link'])
            send(f"[{a['paper']} {a['sec']}] {a['title']}\n{a['author'] or '기자 표기 없음'} · {a['date']}\n{a['link']}")
        print(f'신규 {len(new)}건 전송')
    today = datetime.datetime.now(KST).strftime('%Y-%m-%d')
    for l in merged:
        seen.setdefault(l, today)
    cutoff = (datetime.datetime.now(KST) - datetime.timedelta(days=60)).strftime('%Y-%m-%d')
    seen = {l: d for l, d in seen.items() if d >= cutoff}  # 60일 지난 기록은 정리
    if not DRY:
        json.dump(dict(sorted(seen.items())), open(SEEN, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    if errors and not merged:
        sys.exit(1)


if __name__ == '__main__':
    main()
