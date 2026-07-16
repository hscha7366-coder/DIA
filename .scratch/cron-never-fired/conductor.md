# conductor — cron-never-fired

증상(사용자 보고): "cron 워크플로우가 도는 상태인데 메일 파싱을 못해서 구글시트에 데이터가 안 쌓임"

diagnose: done — 사용자 전제(파싱 실패)는 **반증됨**. 파싱·수집 경로는 정상이고,
cron 워크플로우가 **한 번도 실행된 적이 없는 것**이 근본 원인. 상세 증거는 아래.

## 증거

- 시트 RawData: 895행 = 헤더 1 + init 백필 894행. init 이후 **단 한 줄도 추가 안 됨**.
- `gh api .../actions/runs` → `total_count: 1` — 유일한 실행은 init(workflow_dispatch, success).
  cron.yml은 **예약 실행 0회**.
- cron.yml은 origin/main에 존재, `state: active`, 스케줄 `37 0 * * *`(00:37 UTC) 정상.
- 저장소 생성 2026-07-15T04:35Z, 최초 push 2026-07-15T12:14Z. cron.yml은 그 시점에
  run.yml → cron.yml **rename**(R091)으로 GitHub에 신규 워크플로우로 등록(created 12:14:34Z).
- 유일한 예약 슬롯 2026-07-16 00:37 UTC를 놓침(현재 07-16 08:00 UTC, 7.5시간 초과).
- 로컬 dry-run(append 가로채기, 시트 미기록)으로 cron 경로 실행 → **93행 append 예정**.
  MB·시리얼·거래처명·펌웨어 모두 정상 파싱. `python3 tests.py` 전부 통과.
- Date 헤더에 TZ 없음('16 Jul 2026 00:00:05')이나 실제 도착 09:01:19 KST와 일치 →
  UTC 가정은 **정확함**. 타임존 버그 아님.

## 근본 원인

GitHub이 이 신규 등록 워크플로우의 예약을 아직 발화시키지 않음(첫 예약 실행 누락).
공식 문서: 고부하 시 schedule 이벤트는 지연·드롭될 수 있음. 커뮤니티 다수 보고:
신규/rename된 예약 워크플로우의 첫 실행이 발화하지 않는 사례.
→ 코드 결함 아님. 파싱 수정할 것 없음.

## 부수 관찰(이번 스코프 아님)

- 무알림 실패 모드: 워크플로우가 **아예 안 돌면** failure() 알림도, dia.py 알림도 안 나감.
  하루치 유실이 조용히 발생. 감시 수단은 '실행상태' 탭뿐(사람이 봐야 함).
- 장비 1945C61 시계가 하루 앞섬(Date '17 Jul 2026', 실제 도착 07-16 12:00 KST)
  → 미래 날짜 행 적재. 기존부터 있던 데이터 품질 이슈.

## 게이트 1 — 사용자 확인 완료 (옵션 3 선택: 즉시 복구 + 알림 분리)

recover: done — 2026-07-16 08:11 UTC `gh workflow run cron.yml --ref main` 수동 dispatch.
run [29482544596](https://github.com/hscha7366-coder/DIA/actions/runs/29482544596) → success.
로그 "🚀 총 93건 업데이트 완료!" · 시트 검증 **RawData 895 → 988행(+93)**,
07-16이 6행 → 96행. '실행상태' = 2026-07-16 17:11. **파싱 수정 없음 — 코드 무변경.**

resync+dedup 검증: done — 2026-07-16 f87f182를 main에 푸시(예약 재동기화 워크어라운드),
직후 cron 재실행 [29483254358](https://github.com/hscha7366-coder/DIA/actions/runs/29483254358) → success,
로그 "📭 새로 기록할 메일이 없습니다". 시트 **988행 그대로**, MessageID 987개 전부 고유(중복 0).
→ 내일 예약 실행이 오늘 적재분을 중복 기록하지 않음이 증명됨(dedup 정상).

split: done — 무알림 실패 모드는 별도 피처로 분리:
[collection-liveness-watchdog/spec.md](../collection-liveness-watchdog/spec.md) (Status: draft).
새 동작 추가라 bugfix 단일 전환 범위 밖 → `/feature` plan 게이트 필요.

## 종료 상태

**stage 2~4(tdd·adversarial review·commit) 해당 없음** — 프로덕션 코드가 한 줄도 안 바뀌었다.
회귀 테스트를 붙일 동작 전환이 없고(근본 원인이 GitHub 스케줄러 측), 리뷰할 diff도 없다.
이 저장소 변경분은 문서(.scratch/) 뿐 — AGENTS.md 관례상 .scratch는 추적 대상이라 커밋한다.

미해결(별도 티켓 후보): 장비 시계 오차로 인한 미래 날짜 적재(현재 07-17 3행).
