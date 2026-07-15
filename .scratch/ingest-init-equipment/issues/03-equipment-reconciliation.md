# 03 — 장비설정 reconciliation 자동 채움

Status: ready-for-agent
Parent: ../spec.md · 관련: [ADR 0002](../../../docs/adr/0002-equipment-settings-auto-population.md)

## What to build

수집 후 `RawData`에 있는 시리얼 중 `장비설정`에 없는 것을 자동으로 `장비설정`에 등록한다. 누락 장비를 *이번에 처리한
메일*이 아니라 **`RawData` 전체 시리얼(실행 시작에 읽는 기존 행 ∪ 이번 실행 처리분) 중 `spec_map`에 없는 것**에서
도출(reconciliation)하는 것이 핵심 — 이 union 도출이 자가복구·멱등을 준다: `RawData` 쓰기 성공 + 장비설정 쓰기
실패 후 재실행해도 기존 `RawData`에서 그 시리얼을 다시 발견해 재등록한다(메일 dedup과 무관).

새 행은 `장비설정` 헤더 순서에 맞춰: `시리얼번호`=시리얼, `거래처명`=영문명(`name_map`), `장비스펙`·`거래처명 (한글)`=빈칸.
실행 끝에 배치 append. cron·init 두 경로 공통. 미등록 시리얼의 그 실행 `RawData` 행은 원시값만(사용량 이연) —
인메모리 `spec_map`을 실행 중 갱신하지 않는다.

순수 함수: `equipment_rows_to_add(rawdata_serials, spec_map_keys, name_map, header)`.

## Acceptance criteria

- [ ] `equipment_rows_to_add`: `rawdata_serials − spec_map_keys`만 행 생성 / 시리얼+영문명(name_map) 채움·스펙/한글 빈칸 / 중복 시리얼 1회 / 헤더 순서 정렬 / 영문명 없음·`미등록`→빈칸 / 누락 없으면 빈 목록. (tests.py)
- [ ] **복구 속성(결정적, tests.py)**: 직전 실행에서 장비설정 append가 실패했던 시리얼이 든 `rawdata_serials`를 입력하면 그 행이 여전히 반환됨.
- [ ] `name_map`(시리얼→영문명): 이번 실행 파싱 영문명 우선, 없으면 기존 `RawData` 행의 거래처명(`미등록`은 빈칸으로 정규화).
- [ ] 배선: `process_emails`가 실행 시작에 읽는 기존 `RawData` 시리얼 ∪ 이번 실행 시리얼로 `rawdata_serials` 구성, 실행 끝에 `장비설정` 헤더를 읽어 배치 append. cron·init 공통.
- [ ] 이미 `장비설정`에 있는 시리얼은 추가되지 않음.
- [ ] 미등록 시리얼의 그 실행 `RawData` 행은 원시값만(가동시간/실사용량/이론사용량 빈칸) — 기존 동작 유지.
- [ ] 구 21열 `RawData` 행도 legacy(날짜+시리얼) dedup으로 중복 재적재 안 됨(회귀 확인).
- [ ] `python3 tests.py` 그린.
- [ ] I/O 스모크(`/verify`): 미등록 시리얼 실행 후 `장비설정`에 시리얼+영문명 행 생성(스펙/한글 빈칸) 확인.

## Blocked by

- #1 (`process_emails(mode)` 골격 위에 얹음. #2와는 독립 — 병렬 가능)
