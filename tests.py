# dia.py 순수 함수 회귀 테스트. 의존성 없이 `python tests.py`로 실행.
# GitHub Actions에서 매 실행 전에 돌아가므로, 파싱·계산 로직이 깨지면 실데이터 기록 전에 막힌다.
import datetime
from email.message import EmailMessage

from dia import (
    BASE_TEMP, COL_MB, COL_MSGID, COL_SERIAL, DEFAULT_SPEC, FIELDS, KST,
    check_thresholds, compute_usage, decode_subject, extract_value, get_body,
    html_to_text, parse_fields, parse_mail_dt, parse_serial, parse_spec,
)

failures = []


def check(desc, actual, expected):
    if actual != expected:
        failures.append(f"{desc}: 기대값 {expected!r}, 실제 {actual!r}")


# ── extract_value: 단어 경계 (오매치 방지) ──
check("PRINT가 INT로 오매치되면 안 됨", extract_value(FIELDS['INT'], "PRINT: 7"), None)
check("PRINT 옆의 진짜 INT", extract_value(FIELDS['INT'], "PRINT ok / INT: 5.2"), 5.2)
check("CO2가 CO로 오매치되면 안 됨", extract_value(FIELDS['CO'], "CO2: 400"), None)
check("eco가 CO로 오매치되면 안 됨", extract_value(FIELDS['CO'], "eco 7"), None)
check("TOTAL이 TOT로 오매치되면 안 됨", extract_value(FIELDS['TOT'], "TOTAL: 99"), None)
check("Embedded가 MB로 오매치되면 안 됨", extract_value(FIELDS['MB'], "Embedded system"), None)

# ── extract_value: 값 해석 ──
check("보통 소수", extract_value(FIELDS['MB'], "MB: 123.4"), 123.4)
check("등호 구분자", extract_value(FIELDS['MB'], "MB=77"), 77.0)
check("소수점 콤마(0,03)", extract_value(FIELDS['WT'], "WT : 0,03"), 0.03)
check("앞자리 없는 소수(.5)", extract_value(FIELDS['UV'], "UV: .5"), 0.5)
check("값 없음은 None (0.0 아님)", extract_value(FIELDS['PF'], "PF:"), None)
check("빈 본문은 None", extract_value(FIELDS['MB'], ""), None)
check("규약 섞인 값(1,234.56)은 None", extract_value(FIELDS['CD'], "CD: 1,234.56"), None)
check("값 0은 0.0으로 (None 아님)", extract_value(FIELDS['MB'], "MB: 0"), 0.0)

# ── parse_fields: 12개 필드 일괄 추출 ──
sample = "EVB: 1.1 RO: 2 HPP: 3 PF: 4.4 MB: 5.5 FF: 6 UV: 7 TOT: 8 CO: 9 CD: 10 INT: 11 WT: 12.5"
parsed = parse_fields(sample)
check("12개 필드 전부 추출", sorted(k for k, v in parsed.items() if v is not None), sorted(FIELDS))
check("MB 값", parsed['MB'], 5.5)
check("WT 값", parsed['WT'], 12.5)

# ── parse_serial ──
check("기본 형식", parse_serial("DIA-A1234-heartbeat"), "A1234")
check("하이픈 포함 시리얼", parse_serial("DIA-AB-12-heartbeat"), "AB-12")
check("공백 구분", parse_serial("DIA-A1234 heartbeat"), "A1234")
check("대소문자 무시", parse_serial("dia-a99-HEARTBEAT ok"), "a99")
check("하이픈 없으면 None", parse_serial("no dash heartbeat"), None)
check("빈 제목", parse_serial(""), None)

# ── compute_usage ──
check("정상 증가 + 온도 보정", compute_usage(100, 90, 25, 45), (10, 450.0, 585.0))
check("기준온도면 보정 없음", compute_usage(100, 90, BASE_TEMP, 45), (10, 450.0, 450.0))
check("계수기 리셋(작아짐)", compute_usage(5, 100, 25, 45), (5, 225.0, 225.0))
check("첫 기록(직전값 없음)", compute_usage(5, None, 25, 45), (5, 225.0, 225.0))
check("직전값 0도 첫 기록 취급", compute_usage(5, 0.0, 25, 45), (5, 225.0, 225.0))
check("WT 없으면 보정 생략", compute_usage(10, 5, None, 45), (5, 225.0, 225.0))

# ── parse_spec ──
check("정상 숫자", parse_spec("60", "S1"), 60.0)
check("유럽식 소수점 콤마", parse_spec("45,5", "S1"), 45.5)
check("단위 붙은 값", parse_spec("45kW", "S1"), 45.0)
check("빈 칸은 기본값", parse_spec("", "S1"), DEFAULT_SPEC)
check("해석 불가 오타는 기본값(크래시 금지)", parse_spec("45.0(v2.1)", "S1"), DEFAULT_SPEC)

# ── check_thresholds ──
check("임계값 초과 감지", [h[0] for h in check_thresholds({'tot': 2500})], ['총 가동시간 2000시간 경과'])
check("임계값 미달", check_thresholds({'tot': 1500}), [])
check("값 없음(None)은 판정 안 함", check_thresholds({'tot': None}), [])

# ── get_body / html_to_text ──
plain = EmailMessage()
plain.set_content("MB: 1.5")
check("text/plain 본문", extract_value(FIELDS['MB'], get_body(plain)), 1.5)

html_only = EmailMessage()
html_only.set_content("<p><b>MB</b>: 2.5</p>", subtype='html')
check("HTML 단일 파트: 태그 제거 후 추출", extract_value(FIELDS['MB'], get_body(html_only)), 2.5)

both = EmailMessage()
both.set_content("placeholder")
both.add_alternative("<div>MB:&nbsp;3.5</div>", subtype='html')
check("멀티파트에서 text/plain 우선", get_body(both).strip(), "placeholder")

html_part_only = EmailMessage()
html_part_only.add_alternative("<div>MB:&nbsp;3.5</div>", subtype='html')
check("text/plain 없는 멀티파트: HTML 폴백", extract_value(FIELDS['MB'], get_body(html_part_only)), 3.5)

check("html_to_text: 태그와 엔티티 처리", extract_value(FIELDS['MB'], html_to_text("<b>MB</b>:&nbsp;4.5")), 4.5)

# ── parse_mail_dt ──
kst_dt = parse_mail_dt("Tue, 14 Jul 2026 00:00:00 +0000")
check("UTC 자정 → KST 09시", (kst_dt.hour, kst_dt.tzinfo), (9, KST))
naive_dt = parse_mail_dt("Tue, 14 Jul 2026 00:00:00 -0000")
check("시간대 없는 헤더는 UTC로 간주", naive_dt.hour, 9)
check("Date 헤더 없음", parse_mail_dt(None), None)
check("깨진 Date 헤더", parse_mail_dt("not a date"), None)

# ── decode_subject ──
check("None 제목", decode_subject(None), "")
check("일반 제목", decode_subject("DIA-A1-heartbeat"), "DIA-A1-heartbeat")

# ── 열 스키마: 기존 시트 배치와의 호환 (바꾸면 과거 데이터 조회가 깨진다) ──
check("시리얼 열 위치(D열)", COL_SERIAL, 3)
check("MB 열 위치(I열)", COL_MB, 8)
check("MessageID는 맨 끝 열", COL_MSGID, 20)

if failures:
    print(f"❌ 테스트 {len(failures)}건 실패:")
    for f in failures:
        print(f"  - {f}")
    raise SystemExit(1)
print("✅ 모든 테스트 통과")
