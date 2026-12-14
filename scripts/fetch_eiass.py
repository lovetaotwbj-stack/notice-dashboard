#!/usr/bin/env python3
"""환경영향평가정보지원시스템(EIASS) '소규모환경영향평가 > 사업조회' 결과를 모아 data/eiass.json 에 저장합니다.

사이트의 검색 화면이 내부적으로 보내는 요청(/searchApi/search.do, POST)을 그대로 재현합니다.
- 검색어(QUERY, 기본 '태양광')로 검색하고, 접수일이 오늘 기준 LOOKBACK_DAYS일(기본 30일) 이내인 사업만 담습니다.
- 사업 진행 상태(완료일, 진행현황)는 시간이 지나면 바뀌므로, 매일 30일 치를 다시 읽어 최신 상태로 갱신합니다.
- 중간에 읽기에 실패하면 기존 데이터를 건드리지 않고 오류로 종료합니다. (일부만 저장되는 것을 막기 위함)
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

SITE = "https://www.eiass.go.kr"
PAGE_URL = SITE + "/biz/base/info/perList.do?menu=biz&biz_gubn=M"
API_URL = SITE + "/searchApi/search.do"
VIEW_NAME = "/eiass/user/biz/base/info/searchListPer_searchApi"   # 사이트 화면이 지정하는 결과 화면 이름

QUERY = os.environ.get("QUERY", "태양광").strip()
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "30"))        # 접수일 기준 며칠 전까지 담을지
MAX_PAGES = int(os.environ.get("MAX_PAGES", "80"))                # 안전장치: 이 쪽수를 넘으면 중단
LIST_COUNT = int(os.environ.get("LIST_COUNT", "10"))              # 쪽당 건수 (사이트 기본값 10)
SLEEP = float(os.environ.get("SLEEP", "1.0"))                     # 요청 사이 대기(초)
STOP_AFTER_OLD_PAGES = int(os.environ.get("STOP_AFTER_OLD_PAGES", "2"))   # 기간 밖 쪽이 연속 몇 번이면 멈출지
# 진행구분: 화면의 체크박스와 같은 뜻. 초안(CHOAN) / 평가서=0, 재협의=A, 변경협의=B (BONAN)
INCLUDE_CHOAN = os.environ.get("INCLUDE_CHOAN", "N").strip().upper() == "Y"
BONAN_CODES = [c.strip() for c in os.environ.get("BONAN_CODES", "0,A").split(",") if c.strip()]
PROGRESS = os.environ.get("PROGRESS", "").strip()                 # 진행현황: "" 전체 / "완료" / "진행"
DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
OUT = DATA_DIR / "eiass.json"

KST = timezone(timedelta(hours=9))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
VIEW_RE = re.compile(r"view\(\s*'per'\s*,\s*'([^']+)'\s*,\s*'([^']+)'\s*\)")


def fail(msg):
    print("오류: " + msg, file=sys.stderr)
    sys.exit(1)


def enc(value):
    """자바스크립트 encodeURIComponent 와 같은 방식으로 인코딩."""
    return quote(str(value), safe="-_.!~*'()")


def build_exquery():
    """화면의 '진행구분' 체크박스 선택을 검색엔진 조건식으로 바꾼다. (사이트 스크립트와 동일한 형식)"""
    q = ""
    if INCLUDE_CHOAN:
        q = "<CHOAN:contains:Y>"
    if BONAN_CODES:
        bonan = "(<BONAN:contains:Y> <BIZ_TYPE_CD:contains:%s>)" % "|".join(BONAN_CODES)
        q = q + " | " + bonan if q else bonan
    return q


def build_url_string():
    params = [
        ("alias", 2),                      # 소규모환경영향평가가 속한 메뉴 구분
        ("completeFl", PROGRESS),
        ("openFl", ""),                    # 원문공개여부: 전체
        ("businessExquery", build_exquery()),
        ("whrChFl", ""),
        ("aSYear", ""), ("aEYear", ""), ("rSYear", ""), ("rEYear", ""),
        ("orgnCd", ""), ("nrvFl", ""), ("bizGubunCd", ""),
        ("perssGubn", "M"),
    ]
    return "".join("&%s=%s" % (k, enc(v)) for k, v in params)


def decode(resp):
    try:
        return resp.content.decode("utf-8")
    except UnicodeDecodeError:
        return resp.content.decode(resp.apparent_encoding or "euc-kr", errors="replace")


def post_page(session, page):
    data = {
        "query": QUERY,
        "collection": "business",
        "urlString": build_url_string(),
        "viewName": VIEW_NAME,
        "currentPage": page,
        "sort": "DATE/DESC",
        "listCount": LIST_COUNT,
    }
    headers = {
        "Referer": PAGE_URL,
        "Origin": SITE,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "text/html, */*; q=0.01",
    }
    for i in range(3):
        try:
            r = session.post(API_URL, data=data, headers=headers, timeout=40)
            r.raise_for_status()
            return decode(r)
        except requests.RequestException as e:
            print(f"  요청 실패({i + 1}/3): {e}", file=sys.stderr)
            time.sleep(3 * (i + 1))
    return None


def to_iso(text):
    """'2026.12.11' -> '2026-12-11'. 비어 있거나 읽을 수 없으면 ''."""
    m = re.findall(r"\d+", text or "")
    if len(m) >= 3:
        try:
            return "%04d-%02d-%02d" % (int(m[0]), int(m[1]), int(m[2]))
        except ValueError:
            return ""
    return ""


def parse_page(html):
    """결과 화면(HTML)에서 (사이트 전체 건수, 사업 목록)을 읽는다."""
    soup = BeautifulSoup(html, "html.parser")
    total = None
    m = re.search(r"검색결과\s*:\s*([\d,]+)\s*건", soup.get_text(" "))
    if m:
        total = int(m.group(1).replace(",", ""))

    table = soup.select_one("table.disPc") or soup.find("table")
    rows = []
    if not table:
        return total, rows
    for tr in table.select("tbody tr"):
        a = tr.find("a", href=VIEW_RE)
        if not a:
            continue
        per_cd, seq = VIEW_RE.search(a["href"]).groups()
        cells = {}
        for td in tr.find_all("td"):
            label = (td.get("data-cell-header") or "").replace(":", "").strip()
            cells[label] = td.get_text(" ", strip=True)
        rows.append({
            "id": f"{per_cd}_{seq}",
            "perCd": per_cd,                 # 상세 보기 연결에 필요한 값 (화면에는 표시하지 않음)
            "seq": seq,
            "title": a.get_text(" ", strip=True),
            "receipt": to_iso(cells.get("접수일")),
            "done": to_iso(cells.get("완료일")),
            "status": cells.get("진행현황", ""),
        })
    return total, rows


def load_previous():
    if OUT.exists():
        try:
            return json.loads(OUT.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print("기존 eiass.json 을 읽지 못해 새로 시작합니다.", file=sys.stderr)
    return {"items": []}


def main():
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    cutoff = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")

    prev_items = {it["id"]: it for it in load_previous().get("items", [])}
    first_run = not prev_items

    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"})
    try:   # 사이트 화면을 먼저 열어 접속 정보(쿠키)를 받아 둔다. 실패해도 계속 시도.
        session.get(PAGE_URL, timeout=40)
    except requests.RequestException as e:
        print(f"사이트 첫 화면을 열지 못했습니다(계속 진행): {e}", file=sys.stderr)

    collected = {}
    site_total = None
    pages_read = 0
    old_streak = 0
    hit_cap = True
    for page in range(1, MAX_PAGES + 1):
        html = post_page(session, page)
        if html is None:
            fail(f"{page}쪽을 읽지 못했습니다. 기존 데이터는 그대로 둡니다. "
                 "사이트가 해외 접속을 막고 있거나 일시적인 장애일 수 있습니다.")
        total, rows = parse_page(html)
        if page == 1:
            site_total = total
        if not rows:
            if page == 1:
                print("받은 내용 앞부분: " + re.sub(r"\s+", " ", html)[:300], file=sys.stderr)
                fail("1쪽에서 사업 목록을 찾지 못했습니다. 접속이 차단되었거나 사이트 구조가 바뀌었을 수 있습니다.")
            hit_cap = False      # 결과의 끝까지 읽음
            break
        pages_read += 1

        in_window = 0
        for r in rows:
            if r["receipt"] and r["receipt"] < cutoff:
                continue                      # 기간 밖(오래된 사업)
            in_window += 1
            collected[r["id"]] = r

        # 사이트 정렬이 접수일 순서와 완전히 같지는 않아서, 기간 밖 쪽이 연속으로 나올 때만 멈춘다
        old_streak = old_streak + 1 if in_window == 0 else 0
        if old_streak >= STOP_AFTER_OLD_PAGES:
            hit_cap = False
            break
        time.sleep(SLEEP)

    if hit_cap:
        print(f"안전장치({MAX_PAGES}쪽)에 도달해 중단했습니다. 결과가 일부일 수 있습니다.", file=sys.stderr)
    if not collected:
        fail(f"최근 {LOOKBACK_DAYS}일 안에 접수된 사업을 하나도 찾지 못했습니다. 기존 데이터는 그대로 둡니다.")

    added = changed = 0
    items = []
    for r in collected.values():
        old = prev_items.get(r["id"])
        if old and old.get("firstSeen"):
            r["firstSeen"] = old["firstSeen"]
            if (old.get("status"), old.get("done")) != (r["status"], r["done"]):
                changed += 1
        else:
            added += 1
            # 처음 실행할 때는 과거 사업이 전부 NEW가 되지 않도록 접수일을 기준으로 한다
            r["firstSeen"] = min(today, r["receipt"]) if (first_run and r["receipt"]) else today
        items.append(r)
    items.sort(key=lambda x: (x["receipt"], int(x["seq"]) if x["seq"].isdigit() else 0), reverse=True)

    out = {
        "updated": now.strftime("%Y-%m-%d %H:%M"),
        "query": QUERY,
        "lookbackDays": LOOKBACK_DAYS,
        "siteTotal": site_total,
        "source": "환경영향평가정보지원시스템 소규모환경영향평가 사업조회",
        "sourceUrl": PAGE_URL,
        "items": items,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(OUT)
    print(f"{pages_read}쪽 확인 / 최근 {LOOKBACK_DAYS}일 접수 {len(items)}건 "
          f"(신규 {added}건, 상태 변경 {changed}건) / 사이트 전체 검색결과 {site_total}건")


if __name__ == "__main__":
    main()
