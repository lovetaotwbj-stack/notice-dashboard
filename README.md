# 정보 모니터링 대시보드 (1번 창: 지방 입법예고)

"도시계획", "군계획"이 제목에 들어간 지방 입법예고를 매일 아침 자동으로 모아 보여주는 페이지입니다.
데이터는 국민참여입법센터의 (지방)입법예고 목록(자치법규정보시스템 게재 기준)에서 가져옵니다.

## 구성

| 파일 | 역할 |
|---|---|
| `index.html` | 대시보드 화면 (정보창 4개 중 1번 연결, 2~4번은 빈 자리) |
| `scripts/fetch_notices.py` | 공고 수집 프로그램 |
| `data/notices.json` | 수집 결과 (자동으로 갱신됨) |
| `data/notices.sample.json` | 화면 미리보기용 가짜 데이터 |
| `.github/workflows/update.yml` | 매일 오전 7시(한국시간) 자동 실행 설정 |

## 설치 순서 (처음 한 번만)

1. **GitHub 가입**: github.com 에서 무료 계정을 만듭니다.
2. **저장소 만들기**: 오른쪽 위 `+` → `New repository` → 이름 입력(예: `notice-dashboard`) → **Public** 선택 → `Create repository`.
   - 무료 계정은 Public 저장소여야 웹페이지(GitHub Pages)를 쓸 수 있습니다. 주소를 아는 사람은 누구나 볼 수 있으므로 공개 정보만 올려주세요.
3. **파일 올리기**: 저장소 화면에서 `uploading an existing file` → 이 폴더 안의 `index.html`, `README.md`, `scripts` 폴더, `data` 폴더를 끌어다 놓고 `Commit changes`.
4. **자동 실행 파일 만들기** (숨김 폴더라 업로드가 안 될 수 있어 직접 만듭니다):
   `Add file` → `Create new file` → 파일 이름 칸에 `.github/workflows/update.yml` 을 입력(슬래시를 치면 폴더가 만들어집니다) → 이 폴더의 `update.yml` 내용을 그대로 붙여넣기 → `Commit changes`.
5. **쓰기 권한 켜기**: `Settings` → `Actions` → `General` → 맨 아래 `Workflow permissions` → **Read and write permissions** 선택 → `Save`.
6. **웹페이지 켜기**: `Settings` → `Pages` → Source를 `Deploy from a branch`, Branch를 `main` / `/ (root)` 로 선택 → `Save`. 몇 분 뒤 상단에 주소가 나타납니다.
7. **처음 한 번 실행해 보기**: `Actions` 탭 → `입법예고 수집` → `Run workflow`. 1~2분 뒤 초록색 체크가 뜨면 성공이고, 대시보드에 공고가 나타납니다.

이후에는 매일 자동으로 실행됩니다. 팀원에게는 6번에서 나온 주소를 공유하면 됩니다.

## 화면 미리보기

주소 끝에 `?demo=1` 을 붙이면 샘플 데이터로 화면을 볼 수 있습니다. (예: `https://계정명.github.io/notice-dashboard/?demo=1`)

## 자주 바꾸는 설정

- **키워드 추가/변경**: `update.yml` 의 `KEYWORDS: "도시계획,군계획"` 를 쉼표로 구분해 수정합니다.
- **읽는 범위**: `MAX_PAGES` 는 목록 최근 몇 쪽(쪽당 20건)까지 볼지입니다. 기본 15쪽은 대략 최근 2주 정도입니다. 하루 단위로 돌리므로 보통은 충분하고, 처음에 더 오래된 공고까지 담고 싶으면 한 번만 `60` 정도로 올려 실행한 뒤 되돌리세요.
- **NEW 표시 기간**: `index.html` 의 `NEW_DAYS` (기본 3일).

## 알아둘 점

- 실행이 실패하면 GitHub가 가입 이메일로 알려줍니다. 사이트 구조가 바뀌면 수집 프로그램을 고쳐야 할 수 있습니다.
- 자동 실행 시각은 GitHub 사정으로 몇 분~수십 분 늦어질 수 있습니다.
- 목록에서 제목이 길어 잘린("...") 공고는 상세 페이지에서 전체 제목을 확인한 뒤 키워드를 판별합니다.
- 링크는 국민참여입법센터의 상세 페이지로 연결되며, 거기서 원문과 첨부파일을 볼 수 있습니다.
- 저장소에 60일간 변경이 없으면 GitHub가 예약 실행을 멈출 수 있습니다. 이 프로젝트는 새 공고가 생길 때마다 데이터가 커밋되어 보통 문제없지만, 멈춘 것 같으면 Actions 탭에서 다시 켜 주세요.
