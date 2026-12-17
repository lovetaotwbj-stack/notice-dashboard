#!/usr/bin/env python3
"""한국전력거래소 OPEN API 에서 REC 현물시장 가격(거래일별)과 시간별 SMP(계통한계가격)를 받아 data/market.json 에 쌓습니다.

- 인증키는 GitHub Secret(DATA_GO_KR_KEY)으로만 받습니다. 화면(index.html)에는 절대 들어가지 않습니다.
- 이 API 는 하루 호출 100건 제한이므로, 이미 확인한 거래일은 다시 부르지 않고 새 날짜만 부릅니다.
- REC 현물시장은 장이 열리는 날(약 주 2회)에만 값이 있습니다. 값이 없는 날은 '휴장'으로 기록해 다시 부르지 않습니다.
"""
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import functools
import requests

print = functools.partial(print, flush=True)      # 로그가 순서대로 보이게 한다

KST = timezone(timedelta(hours=9))
URL = "https://apis.data.go.kr/B552115/RecMarketInfo2/getRecMarketInfo2"
KEY = unquote(os.environ.get("DATA_GO_KR_KEY", "").strip())      # 포털의 'Encoding' 키를 넣어도, 'Decoding' 키를 넣어도 동작하게 한다
FIRST_DAYS = int(os.environ.get("FIRST_DAYS", "75"))             # 처음 실행할 때 거슬러 올라갈 일수
MAX_CALLS = int(os.environ.get("MAX_CALLS", "85"))               # 한 번 실행에서 부를 최대 횟수(하루 100건 제한 안쪽)
KEEP_DAYS = 400
SMP_URL = "https://apis.data.go.kr/B552115/SmpWithForecastDemand/getSmpWithForecastDemand"
SMP_FIRST_DAYS = int(os.environ.get("SMP_FIRST_DAYS", "30"))      # SMP 는 처음 실행할 때 최근 30일을 채운다
SMP_KEEP_DAYS = 60
OUT = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data")) / "market.json"


def mask(t):
    s = str(t)
    return s.replace(KEY, "***") if KEY else s


def find_items(node):
    """응답 안에서 '항목 목록'(딕셔너리들의 목록)을 찾는다. JSON 모양이 조금 달라도 읽히게 한다."""
    if isinstance(node, list):
        if node and all(isinstance(x, dict) for x in node):
            return node
        for x in node:
            r = find_items(x)
            if r:
                return r
    elif isinstance(node, dict):
        if "item" in node:
            it = node["item"]
            if isinstance(it, dict):
                return [it]
            r = find_items(it)
            if r:
                return r
        for k, v in node.items():
            r = find_items(v)
            if r:
                return r
    return []


def get(url, params):
    """공공데이터포털이 가끔 연결을 끊거나 늦게 답하므로, 실패하면 잠깐 쉬었다가 최대 4번까지 다시 시도한다."""
    last = None
    for i in range(4):
        try:
            return requests.get(url, params=params, timeout=40)
        except requests.RequestException as ex:
            last = ex
            time.sleep(3 * (i + 1))
    raise last


def call(day):
    """한 거래일 조회. 결과: (code, msg, rows)"""
    r = get(URL, {"serviceKey": KEY, "pageNo": 1, "numOfRows": 30, "dataType": "json", "bzDd": day})
    text = r.text.strip()
    code, msg, rows = "", "", []
    try:
        j = r.json()
        head = (j.get("response") or j).get("header") or {}
        code, msg = str(head.get("resultCode", "")), str(head.get("resultMsg", ""))
        rows = find_items(j.get("response", j).get("body") or j)
    except Exception:
        try:
            root = ET.fromstring(text)
            code = (root.findtext(".//resultCode") or "").strip()
            msg = (root.findtext(".//resultMsg") or "").strip()
            for it in root.iter("item"):
                rows.append({c.tag: (c.text or "").strip() for c in it})
        except Exception:
            code, msg = "ERR", text[:120]
    if r.status_code != 200 and not code:
        code, msg = "HTTP%d" % r.status_code, text[:120]
    rows = [{str(k): ("" if v is None else str(v)) for k, v in row.items()} for row in rows]
    return code, msg, rows


def smp_call(day):
    """하루치 시간별 SMP. 결과: {"육지": [24개], "제주": [24개]} (값이 없는 시간은 None). 응답이 비어 있으면 {}"""
    r = get(SMP_URL, {"serviceKey": KEY, "pageNo": 1, "numOfRows": 100, "dataType": "json", "date": day})
    j = r.json()
    resp = j.get("response", j)
    head = resp.get("header") or {}
    code = str(head.get("resultCode", ""))
    if code not in ("00", "0", ""):
        raise RuntimeError("코드=%s 메시지=%s" % (code, str(head.get("resultMsg", ""))[:100]))
    out = {}
    for it in find_items(resp.get("body") or resp):
        try:
            h = int(str(it.get("hour", "")).strip())
            v = round(float(str(it.get("smp", "")).strip()), 2)
        except ValueError:
            continue
        if h == 0:
            h = 24
        area = str(it.get("areaName", "")).strip()
        if area and 1 <= h <= 24 and str(it.get("date", day)).strip() in (day, ""):
            out.setdefault(area, [None] * 24)[h - 1] = v
    return out


def do_smp(db, today):
    """SMP: 지난 날은 한 번만, 오늘과 내일(하루전 발표분)은 매번 다시 받는다. (호출 제한과 별개로 하루 100건 제한이 따로 있다)"""
    smp = db.setdefault("smp", {})
    days = smp.setdefault("days", {})
    want = [(today - timedelta(days=i)).strftime("%Y%m%d") for i in range(SMP_FIRST_DAYS, 1, -1)]
    want = [k for k in want if not (k in days and all(v is not None for a in days[k].values() for v in a) and len(days[k]) >= 2)]
    want += [(today - timedelta(days=1)).strftime("%Y%m%d"), today.strftime("%Y%m%d"), (today + timedelta(days=1)).strftime("%Y%m%d")]
    want = list(dict.fromkeys(want))[-60:]
    n, ok = 0, 0
    for k in want:
        try:
            d = smp_call(k)
        except Exception as ex:
            print(f"  SMP {k} 실패: {mask(ex)[:160]}", file=sys.stderr)
            if "코드=3" in str(ex) or "코드=2" in str(ex):
                break
            time.sleep(1)
            continue
        n += 1
        if d:
            days[k] = d
            ok += 1
        time.sleep(0.4)
    cut = (today - timedelta(days=SMP_KEEP_DAYS)).strftime("%Y%m%d")
    smp["days"] = {k: v for k, v in sorted(days.items()) if k >= cut}
    last = max(smp["days"]) if smp["days"] else ""
    print(f"SMP: 호출 {n}회, 받은 날 {ok}일, 저장된 날 {len(smp['days'])}일 (가장 최근 {last})")


def main():
    if not KEY:
        sys.exit("오류: DATA_GO_KR_KEY 가 없습니다. 저장소 Settings → Secrets and variables → Actions 에 등록해 주세요.")
    try:
        db = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        db = {}
    rec = db.setdefault("rec", {})
    days = rec.setdefault("days", {})
    heal = rec.get("emptyV") != 3
    if heal:      # '휴장'으로 적어 둔 날짜 기록을 지우고, 전체 기간을 한 번 다시 확인한다
        rec["empty"] = []
        rec["emptyV"] = 3
    empty = set(rec.get("empty", []))
    notes = []
    today = datetime.now(KST).date()
    known = set(days) | empty
    start = today - timedelta(days=FIRST_DAYS)
    if known and not heal:
        start = max(start, datetime.strptime(max(known), "%Y%m%d").date() - timedelta(days=2))      # 마지막 확인일 2일 전부터 다시 본다(늦게 올라온 값 반영)
    todo = []
    d = start
    while d <= today:
        k = d.strftime("%Y%m%d")
        if k not in days and k not in empty and d.weekday() < 5:       # 장은 평일에만 열린다
            todo.append(k)
        d += timedelta(days=1)
    todo = todo[-MAX_CALLS:]
    print(f"조회할 날짜 {len(todo)}개 (이미 확인한 날 {len(known)}개)")
    calls, new, fatal = 0, 0, False
    for k in todo:
        try:
            code, msg, rows = call(k)
        except Exception as ex:
            print(f"  {k} 접속 실패: {mask(ex)[:160]}", file=sys.stderr)
            time.sleep(2)
            continue
        calls += 1
        if code not in ("00", "0", "") and not rows:
            if code in ("03", "NODATA") or "NO_DATA" in msg.upper() or "NODATA" in msg.upper():
                pass      # 휴장일(자료 없음)
            else:
                print(f"  {k} 응답 오류: 코드={code} 메시지={mask(msg)[:120]}", file=sys.stderr)
                if code in ("20", "21", "22", "30", "31", "32", "33") or "KEY" in msg.upper():
                    fatal = True
                    break
                continue
        if rows:
            days[k] = rows
            new += 1
            if new == 1:
                print("  응답 항목 이름:", ", ".join(rows[0].keys()))
                print("  첫 줄 값:", json.dumps(rows[0], ensure_ascii=False)[:400])
        else:
            notes.append(f"{k}:{code or '-'}")
            if (today - datetime.strptime(k, "%Y%m%d").date()).days >= 2:
                empty.add(k)      # 오늘·어제 값이 아직 안 올라왔을 수 있어 그 이틀은 휴장으로 확정하지 않는다
        time.sleep(0.4)
    try:
        do_smp(db, today)
    except Exception as ex:
        print("SMP 수집 중 오류:", mask(ex)[:200], file=sys.stderr)
    cut = (today - timedelta(days=KEEP_DAYS)).strftime("%Y%m%d")
    rec["days"] = {k: v for k, v in sorted(days.items()) if k >= cut}
    rec["empty"] = sorted(x for x in empty if x >= cut)
    rec["fields"] = list(next(iter(rec["days"].values()))[0].keys()) if rec["days"] else rec.get("fields", [])
    db["updated"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT)
    if notes:
        print("  값이 없었던 날(날짜:응답코드):", ", ".join(notes[-40:]))
    print(f"완료: 호출 {calls}회, 새 거래일 {new}개, 저장된 거래일 {len(rec['days'])}개")
    if fatal:
        sys.exit("오류: 인증키 문제로 중단했습니다. 키 등록과 활용신청 승인 여부를 확인해 주세요.")


if __name__ == "__main__":
    main()
