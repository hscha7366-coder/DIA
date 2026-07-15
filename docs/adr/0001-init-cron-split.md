# ADR 0001 — init 백필과 cron 수집을 별도 워크플로우로 분리

- Status: Accepted (2026-07-15)
- Context 이슈: `.scratch/ingest-init-equipment/`

## Context

`.github/workflows/run.yml` 하나가 cron 스케줄과 수동 실행을 모두 맡아, 매일 최근 48h(`WINDOW_HOURS`)
창만 수집한다. 처음 도입하거나 시트를 새로 만들 때 **메일함 전체를 한 번에 적재**할 경로가 없다.
수집 로직은 이미 `Message-ID`/합성키/legacy dedup으로 "이미 시트에 있는 메일은 건너뜀"을 보장하므로,
창만 넓히면 누락분만 채우는 백필이 성립한다.

다만 일상 수집(cron)에 붙은 부작용 — 오프라인 감지, `THRESHOLDS` 임계값 알림, 일일 요약 텔레그램 —
은 대량 백필에 부적합하다. 누적 카운터 경보가 과거 heartbeat마다 쌓여 텔레그램 4096자 한계를 넘겨
전송이 실패하고, "오늘" 기준 오프라인 판정은 백필 맥락에서 의미가 없다.

## Decision

1. **워크플로우 2분리.** `run.yml` → `cron.yml`(일상 수집: cron + 수동 버튼)로 개명하고,
   `init.yml`(수동 전용, 선택적 `since` 입력)을 신설한다. `cron.yml`의 keep-alive `enable` 경로도 함께 고친다.
2. **코드는 core 공유.** `dia.py`는 수집 core를 재사용하고 `--init [--since YYYY-MM-DD]`로 진입한다.
   init은 수집 창을 메일함 전체(또는 `since` 이후)로 열고, dedup에 기대 **누락분만** 적재한다.
3. **init은 사용량을 cron과 동일 로직으로 계산.** 시리얼별 첫 행만 누적 기준선으로 찍히는 기존 퀴크는
   감수한다(행이 출처와 무관하게 같은 모양이어야 시트 일관성이 유지된다).
4. **init은 일일 리포트 부작용을 억제.** 오프라인 감지·임계값 알림·일일 요약을 끄고, "백필 완료 N건"
   완료 통지만 보낸다. 오류/부분실패 알림은 유지한다.
5. **cron·init 직렬화(plan 게이트 R-2).** 두 워크플로우는 동일 `concurrency` group(`dia-collect`) +
   `cancel-in-progress: false`를 공유해, 겹쳐 트리거돼도 GitHub Actions 수준에서 순차 실행된다. 인메모리
   dedup은 한 실행만 보호하므로 read-then-append 경합을 이 group이 막는다.

## Consequences

- init을 몇 번 돌려도 dedup이 중복을 막아 **멱등**이다. cron·init이 겹쳐도 concurrency group이 직렬화해
  중복 append가 없다.
- 라이브 `RawData` 시트가 구 21열이면, 구 데이터 행은 legacy(날짜+시리얼)로 건너뛰어 중복은 없으나
  새 3열(MCDP/CD2/펌웨어) 라벨을 위해 **헤더를 24열로 맞추는 수동 선행작업**이 필요하다(운영 체크리스트).
- 파일명을 바꾸면 GitHub이 새 워크플로우로 인식해 구 실행 이력·60일 자동중단 타이머가 분리된다(수용).
