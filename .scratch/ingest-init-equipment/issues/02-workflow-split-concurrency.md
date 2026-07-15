# 02 — 워크플로우 분리 + 동시성 직렬화

Status: ready-for-agent
Parent: ../spec.md · 관련: [ADR 0001](../../../docs/adr/0001-init-cron-split.md)

## What to build

일상 수집과 init 백필을 별도 워크플로우로 분리하고, 둘이 겹쳐 돌지 않게 직렬화한다.

- `.github/workflows/run.yml` → `cron.yml`로 개명. cron 스케줄(`37 0 * * *`) + `workflow_dispatch`(수동 재실행) 유지.
  keep-alive의 self-enable 경로를 `actions/workflows/cron.yml/enable`로 함께 수정.
- `init.yml` 신설: `workflow_dispatch` 전용, 선택적 `since`(문자열) 입력, `python dia.py --init`(since 전달) 실행.
  keep-alive 스텝은 두지 않는다(수동 전용이라 60일 자동중단 대상 아님).
- 두 워크플로우가 **동일 `concurrency: group: dia-collect` + `cancel-in-progress: false`**를 공유해, cron·init이
  동시에 트리거돼도 GitHub Actions 수준에서 순차 실행된다(read-then-append 경합 방지 — 인메모리 dedup은 한 실행만 보호).

## Acceptance criteria

- [ ] `run.yml` → `cron.yml` 개명, cron + `workflow_dispatch` 유지, 기존 스텝(tests→credentials→스크립트→실패 알림→keep-alive) 보존.
- [ ] keep-alive `enable` API 경로가 `cron.yml`을 가리키도록 수정.
- [ ] `init.yml`: `workflow_dispatch` 전용 + `since` 입력, tests→credentials→`python dia.py --init`(since 전달)→실패 알림. keep-alive 없음.
- [ ] 두 워크플로우가 동일 `concurrency: group: dia-collect` + `cancel-in-progress: false` 공유. (정적 확인)
- [ ] `init.yml`이 cron과 동일 시크릿(GCP_JSON·NAVER_ID/PW·SHEET_ID·TG_*) 사용.
- [ ] (문서) README의 워크플로우 참조를 `cron.yml`/`init.yml`로 갱신하고 init 수동 실행·`since` 사용법 반영(전면 개정은 out-of-scope).

## Blocked by

- #1 (init.yml이 `python dia.py --init`을 호출하므로 init 모드가 먼저 존재해야 함)
