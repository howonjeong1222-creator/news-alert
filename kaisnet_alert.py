# -*- coding: utf-8 -*-
"""
한국국제정치학회(kaisnet.or.kr) 새 게시물 알림 — 클라우드(GitHub Actions)용 1회 실행 버전

  - 10분마다 GitHub Actions가 1번 실행하고 종료 (상시 실행 아님)
  - 텔레그램 토큰·chat_id는 GitHub Secrets(환경변수)에서 읽음 (코드에 비밀값 없음)
    KAIS_TELEGRAM_BOT_TOKEN / KAIS_TELEGRAM_CHAT_ID가 있으면 전용 봇(@politic_paper_bot) 사용,
    없으면 뉴스알림과 같은 봇(TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) 사용
  - 이미 알림 보낸 글(seen_kaisnet.txt)은 실행 후 저장소에 커밋되어 유지됨

수집: 홈페이지 + config_kaisnet.json의 각 게시판 목록 페이지에서 (게시판번호, 글번호) 추출.
  공지사항(bt=1)은 목록 페이지가 비회원에게 막혀 있어("접근 권한이 없는 게시판입니다")
  홈페이지의 최신 공지 위젯(최근 5건)에서 읽는다.

로컬 테스트:  python kaisnet_alert.py --test   (텔레그램 없이 화면 출력만)
"""

import html
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
CONF = json.loads((BASE / "config_kaisnet.json").read_text(encoding="utf-8"))
SEEN_PATH = BASE / "seen_kaisnet.txt"
SEEN_MAX_LINES = 20000  # 파일이 무한정 커지지 않도록 최근 기록만 유지

SITE = "https://kaisnet.or.kr"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) KaisnetAlert/1.0"}

BOARDS = {int(k): v for k, v in CONF["게시판"].items()}
HOMEPAGE_ONLY = {int(x) for x in CONF.get("홈페이지에서만_확인", [])}

TEST_MODE = "--test" in sys.argv
TG_TOKEN = os.environ.get("KAIS_TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("KAIS_TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID", "")

LINK_RE = re.compile(
    r'href="(?:https?://(?:www\.)?kaisnet\.or\.kr)?/content/community/post_view\.php\?'
    r'bt=(\d+)&(?:amp;)?post_id=(\d+)[^"]*"[^>]*>(.*?)</a>',
    re.S,
)
ICON = {1: "📢", 14: "📚", 7: "📚", 12: "🎓", 15: "📝"}


# ---------------------------------------------------------------- 수집기
def clean_title(inner):
    t = html.unescape(" ".join(re.sub(r"<[^>]+>", " ", inner).split()))
    return re.sub(r"^\d{2}\.\d{2}\.\d{2}\s+", "", t).strip()  # 홈페이지 위젯의 "26.12.01 " 날짜 제거


def fetch_page(url):
    """페이지에서 {(게시판, 글번호): 제목}. 같은 글이 여러 번 나오면 가장 긴 제목 사용."""
    r = requests.get(url, headers=UA, timeout=20)
    r.raise_for_status()
    r.encoding = "utf-8"
    if "접근 권한이 없는" in r.text or "게시판이 존재하지 않습니다" in r.text:
        raise RuntimeError("접근 불가 게시판")
    found = {}
    for bt, pid, inner in LINK_RE.findall(r.text):
        key = (int(bt), int(pid))
        if key[0] not in BOARDS:
            continue
        title = clean_title(inner)
        if len(title) > len(found.get(key, "")):
            found[key] = title
    return found


def collect():
    urls = [SITE + "/"] + [
        f"{SITE}/content/community/post_list.php?bt={bt}"
        for bt in BOARDS if bt not in HOMEPAGE_ONLY
    ]
    posts = {}
    for url in urls:
        try:
            got = fetch_page(url)
            print(f"수집: {url} {len(got)}건")
            for k, t in got.items():
                if len(t) > len(posts.get(k, "")):
                    posts[k] = t
        except Exception as e:
            print(f"⚠ 수집 실패: {url} — {e}")
        time.sleep(1)  # 페이지 간 1초 간격 (학회 서버 부담 최소화)
    return posts


# ---------------------------------------------------------------- 텔레그램
def send_telegram(bt, pid, title):
    url = f"{SITE}/content/community/post_view.php?bt={bt}&post_id={pid}"
    text = f"{ICON.get(bt, '🆕')} [국제정치학회 · {BOARDS[bt]}]\n{title}\n{url}"
    if TEST_MODE:
        print(f"[테스트] {text}\n")
        return True
    r = requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        data={"chat_id": TG_CHAT, "text": text},
        timeout=15,
    )
    return r.json().get("ok", False)


# ---------------------------------------------------------------- 메인
def main():
    if not TEST_MODE and (not TG_TOKEN or not TG_CHAT):
        print("오류: KAIS_TELEGRAM_BOT_TOKEN / KAIS_TELEGRAM_CHAT_ID 환경변수(Secrets)가 없습니다")
        sys.exit(1)

    posts = collect()
    if not posts:
        print("수집된 글이 없어 종료 (다음 실행 때 재시도 — 계속되면 사이트 구조 변경 확인)")
        return

    keys = sorted(posts, key=lambda k: k[1])  # 글번호 순 = 대체로 올린 순서

    # 첫 실행(기록 없음): 현재 글을 기준점으로만 저장, 알림 없음
    if not SEEN_PATH.exists():
        if TEST_MODE:
            print(f"[테스트] 첫 실행 — 기준점 {len(keys)}건 (저장 안 함)")
            return
        SEEN_PATH.write_text("\n".join(f"{b}/{p}" for b, p in keys) + "\n", encoding="utf-8")
        print(f"첫 실행 — 기준점 {len(keys)}건 저장 (알림 없음)")
        return

    seen_lines = SEEN_PATH.read_text(encoding="utf-8").splitlines()
    seen = set(seen_lines)
    sent = 0
    for bt, pid in keys:
        key = f"{bt}/{pid}"
        if key in seen:
            continue
        if send_telegram(bt, pid, posts[(bt, pid)]):
            seen.add(key)
            seen_lines.append(key)
            sent += 1
            print(f"알림: [{BOARDS[bt]}] {posts[(bt, pid)]}")
            time.sleep(0.5)
        else:
            print(f"전송 실패(다음 실행 때 재시도): {posts[(bt, pid)]}")

    if not TEST_MODE:
        SEEN_PATH.write_text("\n".join(seen_lines[-SEEN_MAX_LINES:]) + "\n", encoding="utf-8")
    print(f"완료 — 새 알림 {sent}건")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
