# Verification — ingest-init-equipment

- Verified at: HEAD `52619445f80b3728e990ee8468e2f753f2da07ef` · tree `7192d2568ad27d4ebd4b86120b408b10c2217888`
- Branch: `feat/ingest-init-equipment` · base `main`
- Issues: #01 init 모드 골격 / #02 워크플로우 분리·동시성 / #03 장비설정 reconciliation — **모두 done**
- Gate 결과: plan ✅(waiver) · structure ✅(r2 approve) · release ✅(r1 3건+r2 RL-3' 반영, 라이브 스모크·라운드3 waiver) — **세 게이트 통과**

## 결정적(자동) 검증 — 이 환경에서 실행됨

| 항목 | 명령 | 결과 |
|---|---|---|
| 순수함수 회귀 스위트 | `python3 tests.py` | ✅ 모든 테스트 통과 (167개 `check` assertion) |
| 구문 컴파일 | `python3 -m py_compile dia.py tests.py` | OK |
| 워크플로우 YAML 파싱 | `yaml.safe_load(cron.yml/init.yml)` | OK (둘 다 `concurrency.group: dia-collect` 일치, init.yml=`workflow_dispatch` 전용+`since` 입력) |
| argv 배선 fail-fast | `python3 dia.py --init --since bad` | `❌ 실행 인자 오류: --since 값 'bad'…` · exit 1 |

**스위트가 결정적으로 덮는 것**(시엄 결정: `dia.py` 순수함수 ↔ `tests.py`):
- `parse_cli` — cron/init 판정, `--since` 파싱·무효 fail-fast·부재 None.
- `resolve_window` — cron 48h·SINCE / init+since 그 날부터 / init 전체 ALL·cutoff None.
- `build_run_notice` — init 완료 통지(이상·오프라인 억제) / cron 일일 요약 / **init 부분실패→'백필 중단'(‘완료’ 아님)** [structure S-1].
- `equipment_rows_to_add` — 미등록만 행 생성·시리얼+영문명·스펙/한글 빈칸·헤더 순서·중복 1회·`미등록`→빈칸, **복구 속성(결정적): this_run 비어도 existing 쪽 미등록 시리얼이 행이 된다** [plan R-1].
- `parse_spec` — **빈칸/해석불가/0이하 → None(미설정)**. 자동등록된 빈 스펙 행이 추측 45로 잘못된 사용량을 안 남기고, 사용량 경로가 `spec is None`이면 원시값만(이연) [release RL-1].
- `raw_header_matches` — RawData 헤더가 24열 `COLUMNS`와 정확히 일치할 때만 True. 구 21열/불일치면 실행 시 `fail()`로 **차단** [release RL-2].
- `run_incomplete` — 연결오류/헤더/본문 스킵이 있으면 True → init은 '중단'+exit 1 [release RL-3].
- `unrecordable` — 본문 없음/MB 없음이면 True → 그 스킵도 `body_errors`로 집계돼 init이 '완료'로 오인하지 않음 [release RL-3'].
- 기존 파싱·계산·dedup·스키마 회귀 전부 유지.

## 수동 스모크(`/verify`) — 병합 전 운영자 게이트 (WAIVED, 옵션 b)

라이브 IMAP+Sheets+Telegram 자격증명이 이 환경에 없어 결정적 실행이 불가하다(시엄 결정상 `process_emails` I/O 껍데기는 단위테스트가 아니라 스모크로 확인). **병합 전 운영자가** 아래를 수행하고 결과를 이 파일에 덧붙인다:

- [ ] 라이브 `RawData` 시트 헤더 21→24열 마이그레이션(MCDP를 MB 뒤, CD2를 CD 뒤 삽입, 펌웨어 끝에 추가). *헤더 가드가 코드로 강제하므로, 미마이그레이션 시 스크립트가 실행을 거부한다 — 데이터 오염 방지.*
- [ ] `init.yml` 수동 실행(작은 `since`로 스모크) → 완료 통지 수신·이상/오프라인 라인 없음·해당 창 행만 적재.
- [ ] 미등록 시리얼 → `장비설정`에 시리얼+영문명 행 생성(스펙/한글 빈칸), 그 실행 RawData는 원시값만(사용량 이연).
- [ ] cron 한 사이클 정상(일일 요약·오프라인 판정).

> 근거: 헤더 가드(RL-2)가 마이그레이션 순서 오류를 코드로 막고, 결정 로직·복구·부분실패 판정은 순수함수로 결정적으로 증명됨. 남은 것은 실계정 배선 확인뿐이라 `/landing` 직전 운영자 작업으로 이연(사용자 승인 2026-07-15).
