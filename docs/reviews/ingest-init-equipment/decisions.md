# Review Decision Log — ingest-init-equipment

### plan r1

R-1 accept — Equipment append failure cannot be repaired by rerunning init (reconciliation: 누락 장비를 RawData 전체 시리얼 union − spec_map에서 도출, 자가복구·멱등)
R-2 accept — Open question: How are concurrent cron and init runs serialized? (cron.yml·init.yml 동일 concurrency group `dia-collect` + cancel-in-progress: false)
R-3 accept — Critical mode wiring has no reproducible acceptance procedure (argv→(mode,since)를 순수 parse_cli로 상향 + 구체 검증 매트릭스; 무거운 IMAP/gspread fakes는 도입 안 함 — 시엄 결정 유지)

### plan r2

R-1 resolved — Equipment append failure not repairable by rerun (r2가 reconciliation 반영 확인)
R-2 resolved — concurrent cron/init serialization (r2가 shared concurrency group 반영 확인)
R-3' accept — 검증 매트릭스를 결정적 순수함수 단언으로 재구성(resolve_window/build_run_notice/equipment_rows_to_add/parse_cli). 부분실패 복구는 equipment_rows_to_add에 복구 시리얼 입력→행 반환으로 결정적 증명. 남은 얇은 I/O 배선만 수동 스모크.
WAIVED by user: 라운드 3 재리뷰 생략. R-3'은 MEDIUM(plan 문서) 수준이고, 결정 로직·복구 속성을 순수함수 단언으로 결정적으로 증명하도록 매트릭스 재구성함. 실계정 없이는 못 닫는 I/O 껍데기 스모크만 잔존 — 무거운 IMAP/gspread 모킹 도입은 확정된 시엄 결정에 반함. 사용자가 옵션 B 선택(2026-07-15).

### structure r1

S-1 accept — Partial init failures emit a success notice before failing (build_run_notice에 partial 파라미터 추가; init+부분실패→'백필 중단'(재실행 안내), '완료' 아님; process_emails가 partial=fetch_error 전달; 순수 회귀 고정). fix: a6a2d93

### structure r2

APPROVE (0 findings) — S-1 해소 확인(init 부분실패→'백필 중단' 통지, 회귀 고정). 수정이 새 결함 없음. structure 게이트 통과.

### release r1

RL-1 accept — Blank auto-created specs become fabricated 45-unit usage (parse_spec 빈칸/무효/0이하→None(미설정), spec None이면 원시값만; DEFAULT_SPEC 제거; 순수 회귀). fix: abce40a
RL-2 accept — Live 21→24-column migration unverified/unguarded (raw_header_matches로 헤더 불일치 시 fail() 실행 거부; README 24열·마이그레이션·자동등록 반영; 순수 테스트). fix: abce40a
RL-3 accept — Skipped message failures still produce "완료" (body_errors + run_incomplete; init 불완전→'중단'+exit1, cron 현행 자기치유; 순수 테스트). fix: abce40a
WAIVED by user: 라이브 I/O 스모크(next_step #4)는 병합 전 운영자 게이트로 이연(옵션 b). 이 환경에 IMAP/Sheets/Telegram 자격증명 없어 결정적 실행 불가 — 헤더 가드가 마이그레이션을 코드로 강제하고, 운영자가 24열 마이그레이션 후 init.yml 수동 실행을 스모크로 삼는다(verification.md 체크리스트). 사용자 승인 2026-07-15.

### release r2

RL-1 resolved — Blank spec fabricated usage (r2가 parse_spec None·spec-None 이연 반영 확인)
RL-2 resolved — Unguarded 21→24 migration (r2가 raw_header_matches 가드 반영 확인)
RL-3' accept — Missing-MB messages bypass incomplete counter (unrecordable(body,mb) 순수함수로 스킵 집계→body_errors, init 완료 오인 방지; 중단 통지 문구 일반화; 순수 회귀). fix: 5261944
WAIVED by user: 라운드 3 재리뷰 생략(옵션 1). RL-3' 수정이 작고, 스킵 조건(unrecordable)·불완전 판정(run_incomplete)이 순수함수로 결정적으로 증명됨 — 남은 한 줄 배선은 라이브 스모크가 덮음. 사용자 승인 2026-07-15. release 게이트 통과.
