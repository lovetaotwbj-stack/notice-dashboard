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
import socket
import ssl
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import certifi
import requests
import urllib3
from bs4 import BeautifulSoup

SITE = "https://www.eiass.go.kr"
PAGE_URL = SITE + "/biz/base/info/perList.do?menu=biz&biz_gubn=M"
DETAIL_URL = SITE + "/biz/base/info/perInfo.do"                   # 사업 상세 화면 (사업시행자명을 여기서 읽는다)
API_URL = SITE + "/searchApi/search.do"
VIEW_NAME = "/eiass/user/biz/base/info/searchListPer_searchApi"   # 사이트 화면이 지정하는 결과 화면 이름

QUERY = os.environ.get("QUERY", "태양광").strip()
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "30"))        # 접수일 기준 며칠 전까지 담을지
MAX_PAGES = int(os.environ.get("MAX_PAGES", "80"))                # 안전장치: 이 쪽수를 넘으면 중단
LIST_COUNT = int(os.environ.get("LIST_COUNT", "10"))              # 쪽당 건수 (사이트 기본값 10)
MAX_DETAIL = int(os.environ.get("MAX_DETAIL", "80"))              # 한 번에 상세 화면을 읽을 최대 사업 수
SLEEP = float(os.environ.get("SLEEP", "1.0"))                     # 요청 사이 대기(초)
STOP_AFTER_OLD_PAGES = int(os.environ.get("STOP_AFTER_OLD_PAGES", "2"))   # 기간 밖 쪽이 연속 몇 번이면 멈출지
# 진행구분: 화면의 체크박스와 같은 뜻. 초안(CHOAN) / 평가서=0, 재협의=A, 변경협의=B (BONAN)
INCLUDE_CHOAN = os.environ.get("INCLUDE_CHOAN", "N").strip().upper() == "Y"
BONAN_CODES = [c.strip() for c in os.environ.get("BONAN_CODES", "0,A").split(",") if c.strip()]
PROGRESS = os.environ.get("PROGRESS", "").strip()                 # 진행현황: "" 전체 / "완료" / "진행"
# 인증서 확인을 끄는 비상용 스위치. 기본은 N(끄지 않음). 자세한 설명은 README 참고.
INSECURE_SSL = os.environ.get("INSECURE_SSL", "N").strip().upper() == "Y"
BASE_BUNDLE = certifi.where()                                     # 신뢰하는 기관(루트) 인증서 모음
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
            r = session.post(API_URL, data=data, headers=headers, timeout=40,
                             verify=getattr(session, "ca_verify", True))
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


def parse_operator(html):
    """상세 화면에서 '사업시행자명'을 읽는다. 여러 명이면 쉼표로 잇는다. 화면 구조가 다르면 None."""
    soup = BeautifulSoup(html, "html.parser")
    if "사업코드" not in soup.get_text(" "):
        return None                       # 상세 화면이 아닌 내용(차단 안내 등)
    names = []
    for th in soup.find_all("th"):
        if th.get_text(" ", strip=True) != "사업시행자명":
            continue
        td = th.find_next_sibling("td")
        if td:
            v = re.sub(r"\s+", " ", td.get_text(" ", strip=True).replace("\xa0", " ")).strip()
            if v and v not in names:
                names.append(v)
    return ", ".join(names)               # 시행자 칸이 비어 있으면 "" (읽기는 성공)


def fetch_operator(session, per_cd, seq):
    """사업 하나의 상세 화면을 읽어 사업시행자명을 돌려준다. 읽지 못하면 None."""
    headers = {"Referer": PAGE_URL, "Origin": SITE}
    for i in range(2):
        try:
            r = session.post(DETAIL_URL, data={"PER_CD": per_cd, "REVIRPT_SEQ": seq}, headers=headers,
                             timeout=(10, 40), verify=getattr(session, "ca_verify", True))
            r.raise_for_status()
            return parse_operator(decode(r))
        except requests.RequestException as e:
            print(f"  상세 요청 실패({i + 1}/2) {per_cd}: {e}", file=sys.stderr)
            time.sleep(2)
    return None


def load_previous():
    if OUT.exists():
        try:
            return json.loads(OUT.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print("기존 eiass.json 을 읽지 못해 새로 시작합니다.", file=sys.stderr)
    return {"items": []}


def _read_certs(data):
    """내려받은 인증서 파일(DER/PEM/PKCS7 어느 형식이든)에서 인증서 목록을 읽는다."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import pkcs7
    for loader in (x509.load_der_x509_certificate, x509.load_pem_x509_certificate):
        try:
            return [loader(data)]
        except ValueError:
            pass
    for loader in (pkcs7.load_der_pkcs7_certificates, pkcs7.load_pem_pkcs7_certificates):
        try:
            return list(loader(data))
        except ValueError:
            pass
    return []


def missing_intermediates(host, port=443):
    """서버가 보내지 않은 '중간 인증서'를, 인증서 안에 적힌 발급자 안내 주소(AIA)에서 받아 온다.

    브라우저가 하는 일과 같다. 받아 온 인증서는 신뢰하는 루트 인증서까지 이어져야만 쓸 수 있으므로,
    가짜 인증서를 끼워 넣어도 검증을 통과할 수 없다. (루트 인증서 자체는 내려받아 추가하지 않는다.)
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

    # 서버의 인증서(공개 정보)만 읽어 오는 연결이다. 이 연결로는 아무 데이터도 주고받지 않는다.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=30) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            der = tls.getpeercert(binary_form=True)
    cert = x509.load_der_x509_certificate(der)

    found = []
    for _ in range(4):                      # 중간 인증서가 여러 단계일 수 있어 최대 4단계까지 따라간다
        if cert.issuer == cert.subject:
            break
        try:
            aia = cert.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
        except x509.ExtensionNotFound:
            break
        urls = [d.access_location.value for d in aia
                if d.access_method == AuthorityInformationAccessOID.CA_ISSUERS]
        if not urls:
            break
        data = requests.get(urls[0], timeout=30).content
        certs = _read_certs(data)
        issuer = next((c for c in certs if c.subject == cert.issuer), None)
        if issuer is None or issuer.subject == issuer.issuer:
            break                           # 루트(스스로 서명한 인증서)에 도달: 추가하지 않는다
        found.append(issuer.public_bytes(serialization.Encoding.PEM))
        cert = issuer
    return found


def make_bundle(pems):
    """신뢰하는 루트 인증서 모음 + 보완한 중간 인증서를 한 파일로 묶는다."""
    f = tempfile.NamedTemporaryFile(delete=False, suffix=".pem")
    f.write(Path(BASE_BUNDLE).read_bytes() + b"\n" + b"\n".join(pems))
    f.close()
    return f.name


def prepare_session():
    """접속 준비. 인증서 오류가 나면 빠진 중간 인증서를 보완해 다시 시도한다."""
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"})
    parsed = urlparse(SITE)
    host, port = parsed.hostname, parsed.port or 443
    # 인증서 설정은 세션이 아니라 요청마다 직접 넘긴다. (환경변수가 세션 설정을 덮어쓰는 것을 막기 위함)
    session.ca_verify = True
    try:   # 사이트 화면을 먼저 열어 접속 정보(쿠키)를 받아 둔다.
        session.get(PAGE_URL, timeout=40, verify=session.ca_verify)
        return session
    except requests.exceptions.SSLError as e:
        print(f"인증서 확인에 실패했습니다. 빠진 중간 인증서 보완을 시도합니다: {e}", file=sys.stderr)
    except requests.RequestException as e:
        print(f"사이트 첫 화면을 열지 못했습니다(계속 진행): {e}", file=sys.stderr)
        return session

    try:
        pems = missing_intermediates(host, port)
    except Exception as e:                  # 네트워크 오류, 인증서 형식 문제 등
        print(f"중간 인증서를 받아오지 못했습니다: {e}", file=sys.stderr)
        pems = []
    if pems:
        session.ca_verify = make_bundle(pems)
        try:
            session.get(PAGE_URL, timeout=40, verify=session.ca_verify)
            print(f"중간 인증서 {len(pems)}개를 보완해 접속했습니다.")
            return session
        except requests.exceptions.SSLError as e:
            print(f"보완 후에도 인증서 확인에 실패했습니다: {e}", file=sys.stderr)
        except requests.RequestException as e:
            print(f"보완 후 접속 오류(계속 진행): {e}", file=sys.stderr)
            return session
    else:
        print("보완할 중간 인증서를 찾지 못했습니다.", file=sys.stderr)

    if INSECURE_SSL:
        print("경고: INSECURE_SSL=Y 이므로 인증서 확인 없이 접속합니다. (공개 목록 읽기 전용)", file=sys.stderr)
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        session.ca_verify = False
        return session
    fail("인증서 확인에 실패했습니다. 오류 메시지 전체를 알려주세요. "
         "급한 경우 update.yml 의 INSECURE_SSL 을 \"Y\"로 바꾸면 인증서 확인 없이 읽을 수 있습니다 (README 참고).")


def main():
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    cutoff = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")

    prev_items = {it["id"]: it for it in load_previous().get("items", [])}
    first_run = not prev_items

    session = prepare_session()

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
        if old and "operator" in old:
            r["operator"] = old["operator"]       # 이미 읽은 시행자명은 다시 읽지 않는다
        if old and old.get("firstSeen"):
            r["firstSeen"] = old["firstSeen"]
            if (old.get("status"), old.get("done")) != (r["status"], r["done"]):
                changed += 1
        else:
            added += 1
            # 처음 실행할 때는 과거 사업이 전부 NEW가 되지 않도록 접수일을 기준으로 한다
            r["firstSeen"] = min(today, r["receipt"]) if (first_run and r["receipt"]) else today
        items.append(r)

    # 사업시행자명: 아직 못 읽은 사업만 상세 화면에서 읽는다. 실패해도 목록 수집은 성공으로 처리하고 다음에 다시 시도한다.
    todo = [x for x in items if "operator" not in x][:MAX_DETAIL]
    got = bad = streak = 0
    for x in todo:
        name = fetch_operator(session, x["perCd"], x["seq"])
        if name is None:
            bad += 1
            streak += 1
            if streak >= 3:
                print("상세 화면 읽기가 연속 실패해 이번에는 여기서 멈춥니다. 다음 수집 때 이어서 읽습니다.", file=sys.stderr)
                break
        else:
            streak = 0
            x["operator"] = name
            got += 1
        time.sleep(SLEEP)
    print(f"사업시행자명: 새로 읽음 {got}건, 읽지 못함 {bad}건, 남은 대기 {sum(1 for x in items if 'operator' not in x)}건")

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
