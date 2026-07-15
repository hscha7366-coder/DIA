# Verification — ingest-init-equipment

- Verified at: HEAD `ef805f9bd738b0e4935d2f6a880c573c2821d1db` · tree `aae1b02734fd3e18b493e34df00a74b73f48394b`
- Branch: `feat/ingest-init-equipment` · base `main`
- Issues: #01 init 모드 골격 / #02 워크플로우 분리·동시성 / #03 장비설정 reconciliation — **모두 done**
- Gate 결과: plan ✅(waiver, r2) · structure ✅(r2 approve) · release ⏳(대기)

## 결정적(자동) 검증 — 이 환경에서 실행됨

| 항목 | 명령 | 결과 |
|---|---|---|
| 순수함수 회귀 스위트 | `python3 tests.py` | ✅ 모든 테스트 통과 (153개 `check` assertion) |
| 구문 컴파일 | `python3 -m py_compile dia.py tests.py` | OK |
| 워크플로우 YAML 파싱 | `yaml.safe_load(cron.yml/init.yml)` | OK (둘 다 `concurrency.group: dia-collect` 일치, init.yml=`workflow_dispatch` 전용+`since` 입력) |
| argv 배선 fail-fast | `python3 dia.py --init --since bad` | `❌ 실행 인자 오류: --since 값 'bad'이(가) YYYY-MM-DD 형식이 아닙니다.` · exit 1 |

**스위트가 결정적으로 덮는 것**(시엄 결정: `dia.py` 순수함수 ↔ `tests.py`):
- `parse_cli` — cron/init 판정, `--since` 파싱·무효 fail-fast·부재 None.
- `resolve_window` — cron 48h·SINCE / init+since 그 날부터 / init 전체 ALL·cutoff None.
- `build_run_notice` — init 완료 통지(이상·오프라인 억제) / cron 일일 요약 / **init 부분실패→'백필 중단'(‘완료’ 아님)** [structure S-1].
- `equipment_rows_to_add` — 미등록만 행 생성·시리얼+영문명·스펙/한글 빈칸·헤더 순서·중복 1회·`미등록`→빈칸, 그리고 **복구 속성(결정적): this_run 비어도 existing 쪽 미등록 시리얼이 행이 된다** [plan R-1].
- 기존 파싱·계산·dedup·스키마 회귀 전부 유지.

## 수동 스모크(`/verify`) — 라이브 IMAP+Sheets+Telegram 필요, 이 환경에서 미실행

시엄 결정상 `process_emails` I/O 껍데기는 단위테스트가 아니라 스모크로 확인한다(실계정·테스트 시트 필요 → CI/이 환경에서 결정적 실행 불가). 담당자가 테스트 시트에서 확인할 항목:

- init 범위: `dia.py --init --since <유효>` → 그 날 이후만; `--init`(전체) → SINCE 없이 전 메일 통과.
- 알림 억제: init 완료 통지 텍스트에 임계값/오프라인 라인 부재.
- 장비설정 append: 미등록 시리얼 실행 후 `장비설정`에 시리얼+영문명 행 생성(스펙/한글 빈칸).
- 부분실패 복구: 장비설정 append만 실패시킨 뒤 재실행 → 기존 `RawData`에서 시리얼 재발견·재등록.
- cron·init 직렬화: 동일 `concurrency` group으로 겹쳐 실행돼도 중복 append 없음(Actions에서 확인).

## 운영 선행조건 (배포 전 필수)

- 라이브 `RawData` 시트 헤더를 **구 21열 → 24열**로 수동 마이그레이션(MCDP를 MB 뒤 9번, CD2를 CD 뒤 15번 위치에 열 삽입, 펌웨어 끝에 추가하여 구 데이터 정렬 유지). 구 21열 데이터 행은 legacy(날짜+시리얼) dedup으로 중복 재적재되지 않는다.
- 첫 도입/새 시트: `init.yml`을 수동 실행해 백필. 받은편지함이 크면 `since`로 범위를 좁힐 것.
