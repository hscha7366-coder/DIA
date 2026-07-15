# Conductor — ingest-init-equipment

Feature: 메일→시트 수집 파이프라인 재구조화 (init 백필 / cron 분리 / RawData→장비설정 시리얼 dedup)
Branch: feat/ingest-init-equipment  · Base: main  · Tracker: local .scratch  · Domain: single-context

## Log
stage 0 (preflight): done — setup-matt-pocock-skills 완료(AGENTS.md/CLAUDE.md/docs/agents, 로컬 md 트래커·single-context). 브랜치 생성. 기존 미커밋 WIP(RawData 탭·컬럼 확장·name 파싱)이 피처와 겹쳐 브랜치로 편입.
stage 1 (align/grilling): done — 설계 6결정 확정(init 범위=전체+since / init 알림 억제 / init 사용량 cron동일 / run.yml→cron.yml+init.yml / 장비설정 자동추가=시리얼+영문명 / 사용량 이연). 라이브 시트 구21열→헤더 마이그레이션 선행조건. CONTEXT.md + ADR 0001/0002 작성.
