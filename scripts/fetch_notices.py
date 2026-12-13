#!/usr/bin/env python3
"""국민참여입법센터 (지방)입법예고 목록에서 키워드가 들어간 공고를 모아 data/notices.json 에 저장합니다.

- (지방)입법예고는 자치법규정보시스템(ELIS)에 게재된 내용을 기준으로 서비스되는 목록입니다.
- 목록의 최근 N쪽을 읽어 제목에 키워드가 있는 공고만 골라 누적 저장합니다.
- 이미 저장된 공고는 그대로 두고, 새 공고에만 firstSeen(처음 발견한 날짜)을 기록합니다.
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE = "https://community.lawmaking.go.kr"
LIST_URL = BASE + "/gcom/sgLmPp/list"
DETAIL_URL = BASE + "/gcom/sgLmPp/{id}"

KEYWORDS = [k.strip() for k in os.environ.get("KEYWORDS", "도시계획,군계획").split(",") if k.strip()]
MAX_PAGES = int(os.environ.get("MAX_PAGES", "15"))      # 한 번에 읽을 목록 쪽수 (쪽당 20건)
SLEEP = float(os.environ.get("SLEEP", "1.0"))            # 요청 사이 대기(초). 사이트에 부담을 주지 않기 위함
OUT = Path(os.environ.get("OUT", Path(__file__).resolve().parent.parent / "data" / "notices.json"))

KST = timezone(timedelta(hours=9))
HEADERS = {"User-Agent": "Mozilla/5.0 (notice-dashboard; +internal team use)"}
ID_RE = re.compile(r"/gcom/sgLmPp/(\d+)")


def get(url, params=None, retries=3):
    for i in range(retries):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=30)
            r.raise_for_status()
            r.encoding = r.apparent_encoding or "utf-8"
            return r.text
        except requests.RequestException as e:
            print(f"  요청 실패({i + 1}/{retries}): {e}", file=sys.stderr)
            time.sleep(3 * (i + 1))
    return None


def parse_list(html):
    """목록 표(번호/입법예고명/자치단체/공고번호/공고일자/조회수)를 읽어 딕셔너리 목록으로 반환."""
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.select("table tbody tr"):
        a = tr.find("a", href=ID_RE)
        if not a:
            continue
        tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if len(tds) < 5:
            continue
        nid = ID_RE.search(a["href"]).group(1)
        rows.append({
            "id": nid,
            "title": a.get_text(" ", strip=True),
            "org": tds[2],
            "noticeNo": tds[3],
            "date": tds[4],
            "url": DETAIL_URL.format(id=nid),
        })
    return rows


def full_title(nid):
    """목록의 제목이 '...'로 잘렸을 때 상세 페이지에서 전체 제목을 가져옵니다."""
    html = get(DETAIL_URL.format(id=nid))
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    # 상세 페이지에서 '조회수' 글자 바로 앞의 텍스트가 공고 제목이다.
    # (메뉴에도 '입법예고'라는 글자가 많으므로, 반드시 '조회수'를 기준으로 찾는다.)
    # 구조가 바뀌어 못 찾으면 None → 목록에서 본 잘린 제목을 그대로 사용합니다.
    marker = soup.find(string=re.compile(r"조회수"))
    if not marker:
        return None
    prev = marker.find_previous(string=lambda s: s and s.strip())
    title = prev.strip() if prev else ""
    return title if len(title) > 8 else None


def matches(title):
    return any(k in title for k in KEYWORDS)


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        data = json.loads(OUT.read_text(encoding="utf-8"))
    else:
        data = {"items": []}
    known = {it["id"]: it for it in data.get("items", [])}
    today = datetime.now(KST).strftime("%Y-%m-%d")

    scanned = 0
    added = 0
    for page in range(1, MAX_PAGES + 1):
        start = ((page - 1) // 10) * 10 + 1
        html = get(LIST_URL, {"pageIndex": page, "blockStartPage": start})
        if not html:
            print(f"{page}쪽을 읽지 못해 중단합니다.", file=sys.stderr)
            break
        rows = parse_list(html)
        if not rows:
            print(f"{page}쪽에서 목록을 찾지 못했습니다. 사이트 구조가 바뀌었을 수 있습니다.", file=sys.stderr)
            if page == 1:
                sys.exit(1)  # 1쪽부터 비어 있으면 실패로 처리해 알림이 가게 함
            break
        scanned += len(rows)
        for row in rows:
            title = row["title"]
            if row["id"] in known:
                continue
            # 잘린 제목이면 전체 제목 확인 후 필터
            if title.endswith("...") and not matches(title):
                time.sleep(SLEEP)
                ft = full_title(row["id"])
                if ft:
                    title = ft
            if not matches(title):
                continue
            row["title"] = title
            row["keywords"] = [k for k in KEYWORDS if k in title]
            row["firstSeen"] = today
            known[row["id"]] = row
            added += 1
        time.sleep(SLEEP)

    items = sorted(known.values(), key=lambda x: (x["date"], int(x["id"])), reverse=True)
    # 날짜 문자열("2026. 12. 11.")은 정렬이 어긋나므로 숫자 기준으로 다시 정렬
    def dkey(x):
        m = re.findall(r"\d+", x["date"])
        return (tuple(int(n) for n in m[:3]), int(x["id"]))
    items.sort(key=dkey, reverse=True)

    out = {
        "updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "keywords": KEYWORDS,
        "source": "국민참여입법센터 (지방)입법예고 (자치법규정보시스템 게재 기준)",
        "sourceUrl": LIST_URL,
        "items": items,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"확인 {scanned}건 / 신규 {added}건 / 누적 {len(items)}건 → {OUT}")


if __name__ == "__main__":
    main()
