#!/usr/bin/env python3
"""광역 지자체 '민원처리 공개 목록'에서 '전기사업허가' 민원사무를 모아 data/minwon.json 에 저장합니다. (정보창 3)

- 8개 광역 지자체를 모두 같은 키워드(KEYWORD, 기본 '전기사업허가')로 검색하고,
  접수일이 오늘 기준 LOOKBACK_DAYS일(기본 30일) 이내인 민원만 담습니다.
- 강원/경기/충북/충남/전북/전남/경북은 행정안전부 '시도 민원처리 공개(citynet)' 화면을 같이 씁니다. (POST 방식)
- 경남은 자체 화면이며 접수일 검색기간이 7일까지만 허용되어, 7일 단위로 나누어 여러 번 검색합니다. (GET 방식)
- 각 민원의 상세 화면도 읽어 와 저장해 두므로, 대시보드 안에서 새 창 없이 상세 내용을 볼 수 있습니다.
- 지자체마다 따로 성공/실패를 기록합니다. 한 곳이 실패해도 나머지는 갱신되고, 실패한 곳은 이전 데이터를 유지합니다.
"""
import json
import math
import os
import re
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

import requests
import urllib3
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_eiass as ei  # 인증서 보완 함수(빠진 중간 인증서 가져오기)를 같이 씁니다

KEYWORD = os.environ.get("KEYWORD", "전기사업허가").strip()
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "30"))
MAX_PAGES = int(os.environ.get("MAX_PAGES", "40"))              # 지자체별 안전장치(쪽 수)
PAGE_SIZE = int(os.environ.get("PAGE_SIZE", "10"))              # citynet 쪽당 건수 (사이트 기본 10)
SLEEP = float(os.environ.get("SLEEP", "0.6"))                   # 요청 사이 대기(초)
STOP_AFTER_OLD_PAGES = int(os.environ.get("STOP_AFTER_OLD_PAGES", "2"))
MAX_DETAIL_PER_PROVINCE = int(os.environ.get("MAX_DETAIL_PER_PROVINCE", "300"))  # 하루에 상세를 새로 읽을 최대 건수
GN_WINDOW_DAYS = int(os.environ.get("GN_WINDOW_DAYS", "7"))     # 경남 한 번에 검색할 일수(사이트 제한: 7일 이내)
ONLY = [c.strip() for c in os.environ.get("ONLY", "").split(",") if c.strip()]   # 시험용: 특정 지자체만
INSECURE_SSL = os.environ.get("INSECURE_SSL", "N").strip().upper() == "Y"
DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
OUT = DATA_DIR / "minwon.json"

KST = timezone(timedelta(hours=9))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")

# type: citynet(공통 화면) / gyeongnam(경남 자체 화면). action: 검색 요청을 보내는 주소.
PROVINCES = [
    {"code": "gw", "name": "강원특별자치도", "type": "citynet",
     "action": "https://minwon.gwd.go.kr/citynet/jsp/svp/mwMinwonOpen.do",
     "page": "https://state.gwd.go.kr/portal/minwon/epeople/counselList"},
    {"code": "gg", "name": "경기도", "type": "citynet",
     "action": "https://sido.gg.go.kr/citynet/jsp/svp/mwMinwonOpen.do",
     "page": "https://sido.gg.go.kr/citynet/jsp/svp/home.jsp"},
    {"code": "cb", "name": "충청북도", "type": "citynet",
     "action": "https://mwhj.chungbuk.go.kr/citynet/jsp/svp/mwMinwonOpen.do",
     "page": "https://mwhj.chungbuk.go.kr/citynet/jsp/svp/home.jsp"},
    {"code": "cn", "name": "충청남도", "type": "citynet",
     "action": "https://minwon.chungnam.go.kr/citynet/jsp/svp/mwMinwonOpen.do",
     "page": "https://www.chungnam.go.kr/cnportal/main/contents.do?menuNo=500207"},
    {"code": "jb", "name": "전북특별자치도", "type": "citynet",
     "action": "http://minwon.jeonbuk.go.kr/citynet/jsp/svp/mwMinwonOpen.do",
     "page": "http://minwon.jeonbuk.go.kr/citynet/jsp/svp/home.jsp"},
    {"code": "jn", "name": "전라남도", "type": "citynet",
     "action": "https://sido.jeonnam.go.kr/citynet/jsp/svp/mwMinwonOpen.do",
     "page": "https://www.jeonnam-gwangju.go.kr/contentsView.do?pageId=jngj88"},
    {"code": "gb", "name": "경상북도", "type": "citynet",
     "action": "https://sido.gb.go.kr/citynet/jsp/svp/mwMinwonOpen.do",
     "page": "https://www.gb.go.kr/page/10221/10153.do"},
    {"code": "gn", "name": "경상남도", "type": "gyeongnam",
     "action": "https://www.gyeongnam.go.kr/index.gyeong",
     "menuCd": "DOM_000000136002002000",
     "page": "https://www.gyeongnam.go.kr/index.gyeong?menuCd=DOM_000000136002002000"},
]


# ---------------------------------------------------------------- 공통 도구
class SiteError(Exception):
    """지자체 한 곳을 읽다가 생긴 문제. 그 지자체만 실패로 기록하고 나머지는 계속한다."""


def clean(s):
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def decode(resp):
    data = resp.content
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp949", errors="replace")      # citynet 은 EUC-KR(cp949)


def to_iso(text):
    m = re.findall(r"\d+", text or "")
    if len(m) >= 3:
        try:
            return "%04d-%02d-%02d" % (int(m[0]), int(m[1]), int(m[2]))
        except ValueError:
            return ""
    return ""


class Tls12Adapter(HTTPAdapter):
    """오래된 보안장비가 최신 접속 방식(TLS 1.3)을 거부하고 연결을 끊는 사이트를 위한 보조 접속 방식.

    TLS 1.2 까지만 제안하고 옛 서버 설정도 허용한다. 인증서 검증은 그대로 한다.
    """

    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
        except ssl.SSLError:
            pass
        kwargs["ssl_context"] = ctx
        super().init_poolmanager(*args, **kwargs)


def use_tls12(sess):
    if not getattr(sess, "tls12", False):
        sess.mount("https://", Tls12Adapter())
        sess.tls12 = True
        print("    TLS 1.2 보조 접속 방식으로 바꿔 다시 시도합니다.", file=sys.stderr)


def is_reset(e):
    """연결이 중간에 끊긴 경우(시간 초과는 제외). 이때도 보조 접속 방식을 써 본다."""
    return isinstance(e, requests.exceptions.ConnectionError) and not isinstance(e, requests.exceptions.Timeout)


def is_cert_error(e):
    return "CERTIFICATE_VERIFY_FAILED" in str(e)


def request(sess, method, url, **kw):
    """요청 한 건. 일시 오류는 4번까지 다시 시도한다. (연결이 끊기면 보조 접속 방식도 써 본다)
    인증서 검증 오류는 그대로 올려보낸다."""
    last = None
    for i in range(4):
        try:
            r = sess.request(method, url, timeout=(10, 40), verify=getattr(sess, "ca_verify", True), **kw)
            r.raise_for_status()
            return r
        except requests.exceptions.SSLError as e:
            if is_cert_error(e):
                raise
            last = e
            print(f"    보안 연결 실패({i + 1}/4): {e}", file=sys.stderr)
            sess.close()
            if i >= 1:
                use_tls12(sess)
            time.sleep(2 * (i + 1))
        except requests.RequestException as e:
            last = e
            print(f"    요청 실패({i + 1}/4): {e}", file=sys.stderr)
            if is_reset(e):
                sess.close()
                if i >= 1:
                    use_tls12(sess)
            time.sleep(2 * (i + 1))
    raise SiteError(f"접속하지 못했습니다: {last}")


def open_session(url):
    """접속 준비. 인증서 오류가 나면 빠진 중간 인증서를 보완해 다시 시도한다. (정보창 2와 같은 방식)"""
    sess = requests.Session()
    sess.headers.update({"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9", "Connection": "close"})
    sess.ca_verify = True
    p = urlparse(url)
    last, cert_problem = None, False
    for i in range(4):               # 일시적인 접속 지연에 대비해 첫 화면은 여러 번 시도한다
        try:
            sess.get(url, timeout=(10, 40), verify=True)           # 첫 화면을 열어 쿠키를 받아 둔다
            return sess
        except requests.exceptions.SSLError as e:
            if is_cert_error(e):
                print(f"    인증서 확인 실패. 중간 인증서 보완을 시도합니다: {e}", file=sys.stderr)
                cert_problem, last = True, None
                break
            last = e
            print(f"    보안 연결 실패({i + 1}/4): {e}", file=sys.stderr)
            sess.close()
            if i >= 1:
                use_tls12(sess)
            time.sleep(3 * (i + 1))
        except requests.RequestException as e:
            last = e
            print(f"    첫 화면 접속 실패({i + 1}/4): {e}", file=sys.stderr)
            if is_reset(e):
                sess.close()
                if i >= 1:
                    use_tls12(sess)
            time.sleep(3 * (i + 1))
    if not cert_problem:
        raise SiteError(f"사이트에 접속하지 못했습니다: {last}")

    pems = []
    try:
        pems = ei.missing_intermediates(p.hostname, p.port or 443)
    except Exception as e:
        print(f"    중간 인증서를 받아오지 못했습니다: {e}", file=sys.stderr)
    if pems:
        sess.ca_verify = ei.make_bundle(pems)
        try:
            sess.get(url, timeout=(10, 40), verify=sess.ca_verify)
            print(f"    중간 인증서 {len(pems)}개를 보완해 접속했습니다.")
            return sess
        except requests.exceptions.SSLError as e:
            print(f"    보완 후에도 인증서 확인 실패: {e}", file=sys.stderr)
        except requests.RequestException as e:
            raise SiteError(f"사이트에 접속하지 못했습니다: {e}")
    if INSECURE_SSL:
        print("    경고: INSECURE_SSL=Y 이므로 인증서 확인 없이 접속합니다. (공개 목록 읽기 전용)", file=sys.stderr)
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        sess.ca_verify = False
        return sess
    raise SiteError("인증서 확인에 실패했습니다. (INSECURE_SSL 설명은 README 참고)")


# ---------------------------------------------------------------- 상세 화면 읽기 (공통)
def _cell_texts(cells):
    return [clean(c.get_text(" ")) for c in cells]


DETAIL_VERSION = 3                      # 상세 저장 형식 번호. 올리면 기존 상세도 한 번 다시 읽는다
HEADING_RE = re.compile(r"^[^:：]{1,12}(내용|결과|내역|사항|정보)$")
PAIR_RE = re.compile(r"^(.{1,40}?)\s*[:：]\s*(.*)$")


def _text_with_lines(cell):
    """칸 안의 글을 줄바꿈을 살려 읽는다. (<br>, 문단 단위로 줄을 나눔)"""
    for br in cell.find_all("br"):
        br.replace_with("\n")
    for blk in cell.find_all(["p", "div", "li", "tr"]):
        blk.append("\n")
    txt = cell.get_text("")
    return [clean(x) for x in txt.split("\n") if clean(x)]


def parse_disclosure(lines):
    """'공개 내역' 칸의 줄들을 [{title, lines:[[항목, 값], ...]}] 로 나눈다.

    예) '신청내용' 제목 아래 '민원접수번호 : 2026-...' 같은 줄들이 이어지는 형태.
    """
    sections, cur = [], None
    for ln in lines:
        m = PAIR_RE.match(ln)
        if m and not HEADING_RE.match(ln):
            if cur is None:
                cur = {"title": "", "lines": []}
                sections.append(cur)
            cur["lines"].append([m.group(1), m.group(2)])
        elif HEADING_RE.match(ln) or cur is None:
            cur = {"title": ln if HEADING_RE.match(ln) else "", "lines": []}
            sections.append(cur)
            if not HEADING_RE.match(ln):
                cur["lines"].append(["", ln])
        else:                                   # 이어지는 줄: 앞 항목의 값에 붙인다
            if cur["lines"]:
                last = cur["lines"][-1]
                last[1] = (last[1] + "\n" + ln).strip()
            else:
                cur["lines"].append(["", ln])
    return [sec for sec in sections if sec["lines"] or sec["title"]]


def extract_detail(html, root_selector=None):
    """상세 화면에서 처리단계, 민원정보, '공개 내역'(신청내용 등)을 읽어 낸다.

    - 처리상태 칸: 단계 이름 목록 (예: 신청내용, 처리중, 결과처리)
    - 공개 내역 칸: 제목별로 '항목 : 값' 줄을 나누어 저장 (sections)
    - 그 밖의 표: 항목/값 쌍(fields) 또는 표(tables)
    아무것도 못 읽으면 화면의 글자만 짧게 저장한다.
    """
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "iframe", "form"]):
        if t.name == "form" and t.find("table"):
            continue                 # citynet 은 form 안에 화면 전체가 들어 있다
        t.decompose()
    root = (soup.select_one(root_selector) if root_selector else None) or soup.body or soup

    out = {"v": DETAIL_VERSION}
    special = []                     # 따로 읽은 칸: 아래 일반 표 읽기에서는 건너뛴다
    for c in root.find_all(["td", "th"]):
        key = re.sub(r"\s", "", c.get_text())
        if key not in ("처리상태", "공개내역") or c.find(["td", "th"]):
            continue
        val = c.find_next_sibling(["td", "th"])
        if val is None:
            continue
        special.append(val)
        if key == "처리상태":
            toks = clean(val.get_text(" ")).split(" ")
            if 2 <= len(toks) <= 8 and all(len(x) <= 10 for x in toks):
                out["steps"] = toks
        elif "sections" not in out:
            secs = parse_disclosure(_text_with_lines(val))
            if secs:
                out["sections"] = secs

    fields, tables, seen = [], [], set()
    for tb in root.find_all("table"):
        if tb.find("table"):
            continue
        if tb.select_one('a[href^="javascript:read("]') or tb.select_one("table.A-13"):
            continue                 # 목록 표는 제외
        if any(sp is p for sp in special for p in tb.parents) or any(sp is tb for sp in special):
            continue
        rows = []
        for tr in tb.find_all("tr"):
            cells = tr.find_all(["th", "td"], recursive=False)
            if cells:
                rows.append(cells)
        if not rows:
            continue

        def is_label(c):
            cls = " ".join(c.get("class", []))
            return c.name == "th" or "tit" in cls or "label" in cls

        has_label = any(is_label(c) for r in rows for c in r)
        positional = (not has_label and all(len(r) % 2 == 0 for r in rows)
                      and all(len(clean(r[0].get_text())) <= 12 for r in rows))
        if not has_label and not positional:
            head = _cell_texts(rows[0])
            body = [_cell_texts(r) for r in rows[1:31] if any(clean(c.get_text()) for c in r)]
            if body and len(tables) < 4:
                tables.append({"head": head, "rows": body})
            continue
        if has_label and all(c.name == "th" for c in rows[0]) and len(rows[0]) >= 3 and len(rows) > 1:
            head = _cell_texts(rows[0])
            body = [_cell_texts(r) for r in rows[1:31] if any(clean(c.get_text()) for c in r)]
            if body and len(tables) < 4:
                tables.append({"head": head, "rows": body})
            continue
        for cells in rows:
            i = 0
            while i < len(cells):
                c = cells[i]
                if positional or (is_label(c) and i + 1 < len(cells) and not is_label(cells[i + 1])):
                    if i + 1 >= len(cells):
                        break
                    k, v = clean(c.get_text(" ")), clean(cells[i + 1].get_text(" "))
                    i += 2
                elif len(cells) == 2 and i == 0:
                    k, v = clean(cells[0].get_text(" ")), clean(cells[1].get_text(" "))
                    i += 2
                else:
                    i += 1
                    continue
                if k and (k, v) not in seen and len(k) <= 40 and len(fields) < 60:
                    seen.add((k, v))
                    fields.append([k, v[:600]])
    out["fields"] = fields
    if "sections" not in out:
        # 표가 아닌 글 줄('성명 : 홍길동' 형태)로 적힌 화면을 위한 보완: 화면 전체에서 '항목 : 값' 줄을 모은다
        pairs = [ln for ln in _text_with_lines(root) if PAIR_RE.match(ln) and len(ln) < 300]
        if len(pairs) >= 3:
            secs = parse_disclosure(pairs)
            if secs:
                out["sections"] = secs
    if tables:
        out["tables"] = tables
    if not fields and not tables and "sections" not in out:
        out["text"] = clean(root.get_text(" "))[:1500]
    return out


# ---------------------------------------------------------------- citynet (7개 지자체 공통)
def citynet_form(extra):
    data = {
        "method": "list", "mwTakeNo": "", "currPage": "1", "pageSize": str(PAGE_SIZE), "sidoMwAfrCatNo": "",
        "afrNm": KEYWORD.encode("cp949"),            # 사이트가 EUC-KR 이라 같은 방식으로 보낸다
        "mwKindCode": "", "dealGbn": "",
        "takeYmdFrom_view": "", "takeYmdFrom": "", "takeYmdTo_view": "", "takeYmdTo": "",
    }
    data.update(extra)
    return data


def citynet_list_html(sess, prov, page):
    form = citynet_form({"method": "list", "currPage": str(page)})
    r = request(sess, "POST", prov["action"], data=form)
    html = decode(r)
    if "민원접수번호" not in html and "총 0건" not in html:
        # 일부 사이트는 POST 를 받지 않을 수 있어, 같은 내용을 주소에 붙여 한 번 더 시도한다
        q = {k: (v.decode("cp949") if isinstance(v, bytes) else v) for k, v in form.items()}
        r = request(sess, "GET", prov["action"] + "?" + urlencode(q, encoding="cp949"))
        html = decode(r)
    return html


def parse_citynet_list(html):
    """(전체 건수, 민원 목록)"""
    total = None
    m = re.search(r"\d+\s*/\s*\d+\s*\(\s*총\s*([\d,]+)\s*건\s*\)", html)
    if m:
        total = int(m.group(1).replace(",", ""))
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        a = tr.find("a", href=re.compile(r"read\("))
        if not a:
            continue
        mm = re.search(r"read\(\s*'([^']*)'\s*,\s*'([^']*)'\s*\)", a["href"])
        tds = tr.find_all("td", recursive=False)
        if not mm or len(tds) < 8:
            continue
        t = [clean(td.get_text(" ")) for td in tds]
        rows.append({
            "id": mm.group(1), "mwTakeNo": mm.group(1), "cat": mm.group(2),
            "no": t[1], "receipt": to_iso(t[2]), "title": t[3], "deadline": to_iso(t[4]),
            "step": t[5], "stage": t[6], "status": t[7],
        })
    has_table = "민원접수번호" in html
    return total, rows, has_table


def citynet_detail(sess, prov, item):
    form = citynet_form({"method": "read", "mwTakeNo": item["mwTakeNo"], "sidoMwAfrCatNo": item.get("cat", "")})
    r = request(sess, "POST", prov["action"], data=form)
    return extract_detail(decode(r))


# ---------------------------------------------------------------- 경남
def gn_url(prov, start, end, page):
    q = {"menuCd": prov["menuCd"], "takeYmdStart": start, "takeYmdEnd": end,
         "mwGbn": "", "dealGbn": "", "mwAfrNm": KEYWORD, "page": page}
    return prov["action"] + "?" + urlencode(q)


def parse_gn_list(html, base_url):
    soup = BeautifulSoup(html, "html.parser")
    total = None
    el = soup.select_one(".count-1")
    if el and re.search(r"\d", el.get_text()):
        total = int(re.sub(r"\D", "", el.get_text()))
    table = soup.select_one("table.A-13")
    rows = []
    if table is None:
        return total, rows, False
    for tr in table.select("tbody tr"):
        a = tr.find("a", href=re.compile(r"mwTakeNo="))
        tds = tr.find_all("td", recursive=False)
        if not a or len(tds) < 8:
            continue
        url = urljoin(base_url, a["href"].replace("&amp;", "&"))
        m = re.search(r"mwTakeNo=(\d+)", url)
        t = [clean(td.get_text(" ")) for td in tds]
        rows.append({
            "id": m.group(1), "url": url,
            "no": t[1], "receipt": to_iso(t[2]), "title": t[3], "deadline": to_iso(t[4]),
            "step": t[5], "stage": t[6], "status": t[7],
        })
    return total, rows, True


def gn_windows(start, end):
    """start~end(날짜)를 7일 이내 구간으로 나눈다. (사이트가 7일 넘는 기간 검색을 막기 때문)"""
    out, cur = [], start
    while cur <= end:
        stop = min(cur + timedelta(days=GN_WINDOW_DAYS - 1), end)
        out.append((cur.strftime("%Y-%m-%d"), stop.strftime("%Y-%m-%d")))
        cur = stop + timedelta(days=1)
    return out


def collect_gyeongnam(sess, prov, today_d, cutoff):
    start = datetime.strptime(cutoff, "%Y-%m-%d").date()
    found = {}
    for (s, e) in gn_windows(start, today_d):
        page, pages = 1, 1
        while page <= pages and page <= MAX_PAGES:
            url = gn_url(prov, s, e, page)
            html = decode(request(sess, "GET", url))
            total, rows, ok = parse_gn_list(html, url)
            if not ok:
                raise SiteError("경남 목록 표를 찾지 못했습니다. (접속 차단이거나 화면이 바뀌었을 수 있습니다)")
            if total is not None:
                pages = max(1, math.ceil(total / 10))
            if not rows:
                break
            for r in rows:
                if KEYWORD in r["title"] and r["receipt"] >= cutoff:
                    found[r["id"]] = r
            page += 1
            time.sleep(SLEEP)
    return found


def extract_gn_detail(html):
    """경남 상세 화면: 제목, 처리담당자/부서/기한 목록, 공개 내역 글(신청내용 ...)을 읽는다."""
    soup = BeautifulSoup(html, "html.parser")
    view = soup.select_one(".basicView")
    if view is None:
        return extract_detail(html, root_selector="#subCnt")
    out = {"v": DETAIL_VERSION, "steps": ["신청내용", "처리중", "결과처리"]}
    fields = []
    title = view.select_one("h4")
    if title and clean(title.get_text()):
        fields.append(["민원사무명", clean(title.get_text(" "))])
    for li in view.select(".conField li"):
        sp, pp = li.find("span"), li.find("p")
        if sp and pp and clean(sp.get_text()) not in ("처리상태",):
            fields.append([clean(sp.get_text(" ")), clean(pp.get_text(" "))])
    out["fields"] = fields
    body = view.select_one(".conText")
    if body is not None:
        secs = parse_disclosure(_text_with_lines(body))
        if secs:
            out["sections"] = secs
    if not fields and "sections" not in out:
        out["text"] = clean(view.get_text(" "))[:1500]
    return out


def gn_detail(sess, prov, item):
    return extract_gn_detail(decode(request(sess, "GET", item["url"])))


# ---------------------------------------------------------------- 지자체 한 곳 수집
def collect_citynet(sess, prov, cutoff):
    found, old_streak = {}, 0
    for page in range(1, MAX_PAGES + 1):
        html = citynet_list_html(sess, prov, page)
        total, rows, has_table = parse_citynet_list(html)
        if not has_table:
            print("    받은 내용 앞부분: " + clean(html)[:200], file=sys.stderr)
            raise SiteError("민원처리공개목록 화면을 찾지 못했습니다. (접속 차단이거나 주소/화면이 다를 수 있습니다)")
        if not rows:
            break
        in_window = 0
        for r in rows:
            if r["receipt"] and r["receipt"] < cutoff:
                continue
            in_window += 1
            if KEYWORD in r["title"]:
                found[r["id"]] = r
        old_streak = old_streak + 1 if in_window == 0 else 0
        if old_streak >= STOP_AFTER_OLD_PAGES:
            break
        if total is not None and page * PAGE_SIZE >= total:
            break
        time.sleep(SLEEP)
    return found


def process_province(prov, prev, now, cutoff):
    sess = open_session(prov["action"])
    if prov["type"] == "gyeongnam":
        found = collect_gyeongnam(sess, prov, now.date(), cutoff)
        get_detail = gn_detail
    else:
        found = collect_citynet(sess, prov, cutoff)
        get_detail = citynet_detail

    today = now.strftime("%Y-%m-%d")
    prev_items = {it["id"]: it for it in (prev or {}).get("items", [])}
    first_run = not prev_items
    items, detail_calls, detail_fail = [], 0, 0
    for r in sorted(found.values(), key=lambda x: (x["receipt"], x["id"]), reverse=True):
        old = prev_items.get(r["id"])
        if old and old.get("firstSeen"):
            r["firstSeen"] = old["firstSeen"]
        else:
            r["firstSeen"] = min(today, r["receipt"]) if (first_run and r["receipt"]) else today
        changed = (not old) or (old.get("stage"), old.get("status")) != (r["stage"], r["status"])
        if old and (old.get("detail") or {}).get("v") != DETAIL_VERSION:
            changed = True                    # 예전 형식으로 저장된 상세는 한 번 다시 읽는다
        if old and old.get("detail") and not changed:
            r["detail"] = old["detail"]
        elif detail_calls < MAX_DETAIL_PER_PROVINCE:
            detail_calls += 1
            try:
                r["detail"] = get_detail(sess, prov, r)
            except SiteError as e:
                detail_fail += 1
                if old and old.get("detail"):
                    r["detail"] = old["detail"]
                print(f"    상세 읽기 실패({r['no']}): {e}", file=sys.stderr)
            time.sleep(SLEEP)
        elif old and old.get("detail"):
            r["detail"] = old["detail"]
        items.append(r)
    if detail_calls and detail_fail == detail_calls:
        print("    경고: 상세 화면을 하나도 읽지 못했습니다. 목록만 표시됩니다.", file=sys.stderr)
    return items, detail_calls, detail_fail


def main():
    now = datetime.now(KST)
    cutoff = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    prev_all = {}
    if OUT.exists():
        try:
            prev_all = {p["code"]: p for p in json.loads(OUT.read_text(encoding="utf-8")).get("provinces", [])}
        except (json.JSONDecodeError, KeyError):
            print("기존 minwon.json 을 읽지 못해 새로 시작합니다.", file=sys.stderr)

    provinces, ok_count = [], 0
    for prov in PROVINCES:
        prev = prev_all.get(prov["code"])
        entry = {"code": prov["code"], "name": prov["name"], "type": prov["type"],
                 "action": prov["action"], "page": prov["page"]}
        if ONLY and prov["code"] not in ONLY:
            entry.update({"status": (prev or {}).get("status", "fail"), "items": (prev or {}).get("items", []),
                          "lastOk": (prev or {}).get("lastOk", ""), "error": (prev or {}).get("error", "")})
            provinces.append(entry)
            continue
        print(f"== {prov['name']}")
        try:
            items, dc, df = process_province(prov, prev, now, cutoff)
            entry.update({"status": "ok", "items": items, "lastOk": now.strftime("%Y-%m-%d %H:%M"), "error": ""})
            ok_count += 1
            print(f"   최근 {LOOKBACK_DAYS}일 {len(items)}건 (상세 새로 읽음 {dc}건, 실패 {df}건)")
        except (SiteError, requests.RequestException) as e:
            msg = str(e)[:300]
            print(f"   실패: {msg}", file=sys.stderr)
            print(f"::warning title={prov['name']} 수집 실패::{msg}")
            entry.update({"status": "fail", "error": msg,
                          "items": (prev or {}).get("items", []), "lastOk": (prev or {}).get("lastOk", "")})
        provinces.append(entry)

    if ok_count == 0:
        print("오류: 모든 지자체에서 실패했습니다. 기존 데이터는 그대로 둡니다.", file=sys.stderr)
        sys.exit(1)

    out = {"updated": now.strftime("%Y-%m-%d %H:%M"), "keyword": KEYWORD, "lookbackDays": LOOKBACK_DAYS,
           "provinces": provinces}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(OUT)
    failed = [p["name"] for p in provinces if p["status"] != "ok"]
    print(f"완료: 성공 {ok_count}곳" + (f" / 실패 {len(failed)}곳({', '.join(failed)})" if failed else ""))


if __name__ == "__main__":
    main()
