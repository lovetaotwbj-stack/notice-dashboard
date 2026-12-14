#!/usr/bin/env python3
"""수집이 일부 실패했으면 잠시 뒤 자동으로 다시 실행되도록 예약합니다. (GitHub 서버용)

GitHub 서버는 실행할 때마다 접속 주소(IP)가 바뀌어서, 같은 사이트가 어떤 실행에서는 열리고 어떤 실행에서는 막힙니다.
그래서 실패가 있으면 일정 시간 뒤 새 실행(새 주소)으로 다시 시도합니다.

- 예약된 시각의 실행(schedule)에서만 시작하고, 직접 누른 실행(수동)에서는 재시도하지 않습니다.
- 최근 3일 안에 성공한 적이 있는 곳만 재시도합니다. 처음부터 계속 막히는 곳 때문에 헛되이 반복하지 않기 위해서입니다.
- 최대 MAX_RETRIES(기본 3)번까지, 각 RETRY_WAIT_MIN(기본 30)분 간격으로 다시 시도합니다.
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
MAX_RETRIES = int(os.environ.get("MAX_RETRIES", "3"))
WAIT_MIN = float(os.environ.get("RETRY_WAIT_MIN", "30"))
RECENT_DAYS = int(os.environ.get("RECENT_DAYS", "3"))
DATA = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
WORKFLOW = os.environ.get("WORKFLOW_FILE", "update.yml")


def recent(stamp):
    """'2026-12-14 09:05' 형태의 시각이 최근 RECENT_DAYS일 안인지."""
    try:
        t = datetime.strptime((stamp or "")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    except ValueError:
        return False
    return datetime.now(KST) - t <= timedelta(days=RECENT_DAYS)


def load(name):
    try:
        return json.loads((DATA / name).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def main():
    event = os.environ.get("EVENT", "")
    given = os.environ.get("ATTEMPT", "").strip()
    if event == "schedule":
        attempt = 0
    elif given.isdigit():
        attempt = int(given)
    else:
        print("직접 실행한 경우에는 자동 재시도를 하지 않습니다.")
        return

    failed = [p["name"] for p in load("minwon.json").get("provinces", [])
              if p.get("status") != "ok" and recent(p.get("lastOk"))]
    if os.environ.get("EIASS_FAILED", "").lower() == "true" and recent(load("eiass.json").get("updated")):
        failed.append("소규모환경영향평가")
    if not failed:
        print("재시도가 필요한 곳이 없습니다.")
        return
    if attempt >= MAX_RETRIES:
        print(f"다시 시도할 곳: {', '.join(failed)} — 이번 예약 시간의 재시도 횟수({MAX_RETRIES}번)를 모두 사용했습니다.")
        return

    print(f"다시 시도할 곳: {', '.join(failed)} — {WAIT_MIN:g}분 뒤 새 실행으로 재시도합니다. ({attempt + 1}/{MAX_RETRIES})")
    time.sleep(WAIT_MIN * 60)
    ref = os.environ.get("GITHUB_REF_NAME", "main")
    r = subprocess.run(["gh", "workflow", "run", WORKFLOW, "--ref", ref, "-f", f"attempt={attempt + 1}"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print("재시도 예약에 실패했습니다: " + (r.stderr or r.stdout).strip(), file=sys.stderr)
        return                        # 재시도는 보조 기능이라 실패해도 전체를 실패로 만들지 않는다
    print("재시도를 예약했습니다.")


if __name__ == "__main__":
    main()
