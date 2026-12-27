"""구글뉴스 키워드(북한·통일 등) 신규 기사 → 텔레그램 알림 (외교안보 알림과 같은 방).

- 10분마다 GitHub Actions가 실행. 구글뉴스 RSS를 키워드별로 최근 1시간 범위로 조회.
- 제목에 키워드가 들어간 기사만 알림(본문에만 나오는 기사는 제외 — 양이 너무 많음).
- '조건부키워드'(예: 기고)는 제목에 관련어가 함께 있을 때만 알림.
- '별칭'(北→북한)도 같은 키워드로 취급.
- '제외패턴'(정규식, 예: 통일신라·통일교)이 제목에 있으면 그 키워드 매칭에서 뺌.
- 환경변수: DIPLO_TELEGRAM_BOT_TOKEN, DIPLO_TELEGRAM_CHAT_ID (GitHub Secrets)
- 상태 파일: seen_nk.txt (링크·제목지문). 없으면 첫 실행은 기록만 하고 알림 없음.
- 옵션: --dry-run  전송·저장 없이 출력만
"""
import html, json, os, re, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

BASE = os.path.dirname(os.path.abspath(__file__))
CONF = json.load(open(os.path.join(BASE, 'config_nk.json'), encoding='utf-8'))
SEEN = os.path.join(BASE, 'seen_nk.txt')
SEEN_MAX = 20000
DRY = '--dry-run' in sys.argv
UA = {'User-Agent': 'Mozilla/5.0'}


def get(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                return r.read()
        except Exception as e:
            err = e
            time.sleep(3)
    raise RuntimeError(f'fetch failed: {err}')


def norm(s):
    return re.sub(r'\s+', '', s)


def fp(title):
    return 'T:' + re.sub(r'[^0-9A-Za-z가-힣]', '', title)


def matched(title):
    """제목에서 걸린 키워드 목록(긴 키워드 우선, 포함관계 중복 제거)"""
    t = norm(title)
    for pat in CONF.get('제외패턴', []):
        t = re.sub(pat, ' ', t)
    hits = []
    for a, kw in CONF.get('별칭', {}).items():  # 예: 北 → 북한
        if a in t and kw not in hits:
            hits.append(kw)
    for kw in sorted(CONF['키워드'], key=len, reverse=True):
        if kw in hits or norm(kw) not in t or any(norm(kw) in norm(h) for h in hits):
            continue
        cond = CONF.get('조건부키워드', {}).get(kw)
        if cond and not any(c in t.replace(norm(kw), '') for c in cond):
            continue
        hits.append(kw)
    return hits


def window():
    """평소엔 최근 1시간. 방해 금지 시간 직후(05:30~06:30)엔 밤사이 기사까지 받도록 7시간."""
    import datetime
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    return '7h' if (5, 30) <= (now.hour, now.minute) < (6, 30) else '1h'


def fetch():
    items, errors = [], 0
    for kw in CONF['키워드'] + list(CONF.get('별칭', {})):
        q = f'intitle:"{kw}" when:{window()}'
        url = 'https://news.google.com/rss/search?' + urllib.parse.urlencode(
            {'q': q, 'hl': 'ko', 'gl': 'KR', 'ceid': 'KR:ko'})
        try:
            root = ET.fromstring(get(url))
        except Exception as e:
            errors += 1
            print(f'RSS 오류({kw}): {e}', file=sys.stderr)
            continue
        for it in root.iter('item'):
            title = html.unescape(it.findtext('title', '')).strip()
            src = it.find('source')
            press = (src.text or '').strip() if src is not None else ''
            if press and title.endswith(' - ' + press):
                title = title[:-len(' - ' + press)].strip()
            items.append(dict(title=title, press=press, link=(it.findtext('link') or '').strip(),
                              date=it.findtext('pubDate', '')))
        time.sleep(1.5)
    return items, errors


def real_url(link):
    """구글뉴스 중계 링크 → 실제 기사 주소 (실패하면 원래 링크)"""
    try:
        from googlenewsdecoder import gnewsdecoder
        r = gnewsdecoder(link)
        if r.get('status') or r.get('success'):
            return r['decoded_url']
    except Exception:
        pass
    return link


def send(text):
    if DRY:
        print('[DRY]', text.replace('\n', ' | '))
        return True
    tok, chat = os.environ['DIPLO_TELEGRAM_BOT_TOKEN'], os.environ['DIPLO_TELEGRAM_CHAT_ID']
    data = urllib.parse.urlencode({'chat_id': chat, 'text': text}).encode()
    for i in range(3):
        try:
            urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/sendMessage', data, timeout=30).read()
            return True
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(int(e.headers.get('Retry-After', '5')) + 1)
                continue
            print('전송 실패', e, file=sys.stderr)
            return False
        except Exception as e:
            print('전송 실패', e, file=sys.stderr)
            time.sleep(3)
    return False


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
    items, errors = fetch()
    if errors == len(CONF['키워드']) + len(CONF.get('별칭', {})):
        sys.exit('구글뉴스 RSS 전부 실패')
    excl = CONF.get('언론사제외', [])
    first = not os.path.exists(SEEN)
    lines = [] if first else open(SEEN, encoding='utf-8').read().splitlines()
    seen = set(lines)
    new = []
    for it in items:
        if not it['link'] or it['link'] in seen or fp(it['title']) in seen:
            continue
        seen.update([it['link'], fp(it['title'])])
        lines += [it['link'], fp(it['title'])]
        hits = matched(it['title'])
        if hits and not any(x in it['press'] for x in excl):
            new.append((it, hits))
    if first:
        print(f'첫 실행: 현재 기사 {len(items)}건을 기록만 하고 알림은 보내지 않음')
    else:
        new.sort(key=lambda x: x[0]['date'])
        for it, hits in new:
            send(f"🔎 [{'·'.join(hits)}] {it['press']}\n{it['title']}\n{real_url(it['link'])}")
            time.sleep(0.5)
        print(f'수집 {len(items)}건, 신규 알림 {len(new)}건')
    if not DRY:
        open(SEEN, 'w', encoding='utf-8').write('\n'.join(lines[-SEEN_MAX:]) + '\n')


if __name__ == '__main__':
    main()
