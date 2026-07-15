# DIA — Agent Guide

네이버 heartbeat 메일을 수집해 구글 시트에 기록하는 자동화(`dia.py`)와 그 스케줄
워크플로우(`.github/workflows/`)를 다루는 저장소다. 에이전트가 작업할 때 따라야 할
규약은 아래 `## Agent skills` 블록과 `docs/agents/*.md`에 정의돼 있다.

## Agent skills

### Issue tracker

이슈와 스펙(PRD)은 저장소 안 `.scratch/<feature-slug>/` 아래 마크다운 파일로 관리한다
(외부 트래커·`gh` 불필요). See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context: 저장소 루트의 `CONTEXT.md` 하나와 `docs/adr/`를 사용한다. See `docs/agents/domain.md`.
