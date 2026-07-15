# 01 — init 모드 골격: argv·수집 창·완료 통지 (walking skeleton)

Status: ready-for-agent
Parent: ../spec.md · 관련: [ADR 0001](../../../docs/adr/0001-init-cron-split.md)

## What to build

`python dia.py --init [--since YYYY-MM-DD]`가 cron과 **같은 수집 core**를 돌리되, 수집 창을 넓히고(메일함 전체,
또는 `since` 이후) 일일 요약 대신 **완료 통지**를 보내는 init 모드를 만든다. 오프라인 감지·임계값 알림 누적·일일
요약은 init에서 억제한다. 기존 dedup(`Message-ID`/합성키/legacy)이 그대로 "이미 있는 메일은 건너뛰고 누락분만
추가"를 담당하므로, init은 창만 넓히면 백필이 성립한다. cron 동작은 회귀 없이 그대로.

결정 로직은 순수 함수로 끌어올려 `tests.py`에서 검증한다:
- `parse_cli(argv)` → `(mode, since)`
- `resolve_window(mode, since, now)` → `(imap_since_arg | None, cutoff | None)`
- `build_run_notice(mode, …)` → 텔레그램 텍스트 (cron 일일 요약 구성도 이 함수로 리팩터)

`process_emails()`는 `process_emails(mode, since)`로 바뀌어 위 함수들의 결과로 IMAP 검색·per-mail 필터·리포트를 구성한다.

## Acceptance criteria

- [ ] `parse_cli`: 무플래그→cron / `--init`→init / `--since 2026-01-01`→파싱 / 무효 형식→fail-fast(명확한 오류, 전체 스캔 폴백 금지) / `--since` 부재→None. (tests.py)
- [ ] `resolve_window`: cron=`now−WINDOW_HOURS`·SINCE 있음 / init+since=그 날 00:00 KST·SINCE 그 날 / init 전체=SINCE 없음·cutoff 없음(모든 메일 통과). (tests.py)
- [ ] `build_run_notice('init', …)` 텍스트에 임계값/오프라인 라인 없음; `build_run_notice('cron', …)`는 기존 일일 요약 형식(수집/이상/오프라인) 유지. (tests.py)
- [ ] init 모드: 오프라인 감지·임계값 알림 누적·일일 요약을 건너뛰고 완료 통지("🗄️ init 백필 완료 N건, 범위")만 전송.
- [ ] init 전체 스캔은 per-mail cutoff 없이 모든 heartbeat 통과; init+since는 그 날 이후만.
- [ ] 오류/부분실패(연결 오류) 알림 경로는 cron·init 공통 유지(스크립트 실패 시 텔레그램 오류 알림).
- [ ] cron 회귀 없음: `python3 dia.py`가 기존과 동일(48h 창 + 일일 요약).
- [ ] `python3 tests.py` 그린.
- [ ] I/O 스모크(`/verify`): `python3 dia.py --init --since <최근일>`을 테스트 시트에 돌려 완료 통지 수신·이상/오프라인 라인 없음·해당 창 행만 적재 확인.

## Blocked by

None - can start immediately. (이 슬라이스가 이후 구조 게이트 대상 walking skeleton)
