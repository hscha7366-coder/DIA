# Conductor — ingest-init-equipment

Feature: 메일→시트 수집 파이프라인 재구조화 (init 백필 / cron 분리 / RawData→장비설정 시리얼 dedup)
Branch: feat/ingest-init-equipment  · Base: main  · Tracker: local .scratch  · Domain: single-context

## Log
stage 0 (preflight): done — setup-matt-pocock-skills 완료(AGENTS.md/CLAUDE.md/docs/agents, 로컬 md 트래커·single-context). 브랜치 생성. 기존 미커밋 WIP(RawData 탭·컬럼 확장·name 파싱)이 피처와 겹쳐 브랜치로 편입.
stage 1 (align/grilling): done — 설계 6결정 확정(init 범위=전체+since / init 알림 억제 / init 사용량 cron동일 / run.yml→cron.yml+init.yml / 장비설정 자동추가=시리얼+영문명 / 사용량 이연). 라이브 시트 구21열→헤더 마이그레이션 선행조건. CONTEXT.md + ADR 0001/0002 작성.
stage 2 (PRD): published — spec.md 트래커 발행(Status: ready-for-agent), docs/reviews/ingest-init-equipment/prd.md 게이트용 복사(미커밋). 하우스키핑+WIP 기반작업 2커밋(3e1c79c, 059427b). plan 게이트 r1 백그라운드 실행(task b780wo2c5).
plan gate r1: needs-attention (3 findings) — R-1(재시도 구멍)·R-2(동시성)·R-3(배선 검증) 전부 accept. PRD/ADR 0001·0002 반영: reconciliation(RawData union 도출), 공유 concurrency group dia-collect, parse_cli 순수함수+검증 매트릭스. decisions.md 기록. r2 재리뷰 착수(task b4z806v57).
plan gate r2: needs-attention (R-1·R-2 resolved 확인, R-3′ MEDIUM 잔존). 옵션 B — 매트릭스를 결정적 순수함수 단언으로 재구성(복구 속성 포함), 라운드3 대신 사용자 waiver 기록. GATE PASS (waiver). prd.md/spec.md/ADR/plan-r1·r2.json/decisions.md 커밋.
stage 3 (slice): done — 3 수직 슬라이스 발행. #01 init 모드 골격(walking skeleton, blocker 없음) → {#02 워크플로우 분리·동시성, #03 장비설정 reconciliation} (둘 다 #01 의존, 서로 독립). Status: ready-for-agent.
