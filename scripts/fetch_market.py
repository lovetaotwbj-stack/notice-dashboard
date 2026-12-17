#!/usr/bin/env python3
"""한국전력거래소 'REC 현물시장 정보' OPEN API 에서 거래일별 REC 가격을 받아 data/market.json 에 쌓습니다.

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

import requests

KST = timezone(timedelta(hours=9))
URL = "https://apis.data.go.kr/B552115/RecMarketInfo2/getRecMarketInfo2"
KEY = unquote(os.environ.get("DATA_GO_KR_KEY", "").strip())      # 포털의 'Encoding' 키를 넣어도, 'Decoding' 키를 넣어도 동작하게 한다
FIRST_DAYS = int(os.environ.get("FIRST_DAYS", "75"))             # 처음 실행할 때 거슬러 올라갈 일수
MAX_CALLS = int(os.environ.get("MAX_CALLS", "85"))               # 한 번 실행에서 부를 최대 횟수(하루 100건 제한 안쪽)
KEEP_DAYS = 400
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


def call(day):
    """한 거래일 조회. 결과: (code, msg, rows)"""
    r = requests.get(URL, params={"serviceKey": KEY, "pageNo": 1, "numOfRows": 30, "dataType": "json", "bzDd": day}, timeout=40)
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


def main():
    if not KEY:
        sys.exit("오류: DATA_GO_KR_KEY 가 없습니다. 저장소 Settings → Secrets and variables → Actions 에 등록해 주세요.")
    try:
        db = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        db = {}
    rec = db.setdefault("rec", {})
    days, empty = rec.setdefault("days", {}), set(rec.get("empty", []))
    today = datetime.now(KST).date()
    known = set(days) | empty
    start = today - timedelta(days=FIRST_DAYS)
    if known:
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
            if code in ("03", "NODATA") or "NO_DATA" in msg.upper() or "데이터" in msg:
                pass      # 휴장일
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
            if (today - datetime.strptime(k, "%Y%m%d").date()).days >= 2:
                empty.add(k)      # 오늘·어제 값이 아직 안 올라왔을 수 있어 그 이틀은 휴장으로 확정하지 않는다
        time.sleep(0.4)
    cut = (today - timedelta(days=KEEP_DAYS)).strftime("%Y%m%d")
    rec["days"] = {k: v for k, v in sorted(days.items()) if k >= cut}
    rec["empty"] = sorted(x for x in empty if x >= cut)
    rec["fields"] = list(next(iter(rec["days"].values()))[0].keys()) if rec["days"] else rec.get("fields", [])
    db["updated"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT)
    print(f"완료: 호출 {calls}회, 새 거래일 {new}개, 저장된 거래일 {len(rec['days'])}개")
    if fatal:
        sys.exit("오류: 인증키 문제로 중단했습니다. 키 등록과 활용신청 승인 여부를 확인해 주세요.")


if __name__ == "__main__":
    main()
