# dia.py 순수 함수 회귀 테스트. 의존성 없이 `python tests.py`로 실행.
# GitHub Actions에서 매 실행 전에 돌아가므로, 파싱·계산 로직이 깨지면 실데이터 기록 전에 막힌다.
import datetime
from email.message import EmailMessage

from dia import (
    BASE_TEMP, COL_MB, COL_MSGID, COL_SERIAL, COLUMNS, FIELDS, FW_PATTERN, KST,
    MCDP_PATTERN, THRESHOLDS, TG_MSG_LIMIT, WINDOW_HOURS,
    check_thresholds, compute_usage, decode_subject, dedup_key, extract_raw, extract_value,
    get_body, html_to_text, parse_fields, parse_mail_dt, parse_name_from_body, parse_serial,
    parse_sheet_date, parse_spec, pick_name, build_spec_map,
    parse_cli, resolve_window, build_init_notice, build_alert_messages, build_offline_message,
    telegram_chunks, equipment_rows_to_add, raw_header_matches, run_incomplete, unrecordable,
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

# ── extract_value: 시:분(H:M) → 소수 시간 환산 ──
check("H:M 환산 (210:21 → 210.35)", extract_value(FIELDS['RO'], "RO: 210:21 H:M"), 210.35)
check("H:M 환산 (1696:18 → 1696.3)", extract_value(FIELDS['TOT'], "TOT: 1696:18 H:M"), 1696.3)
check("H:M 환산 (4411:58 → 4411.9667)", extract_value(FIELDS['UV'], "UV: 4411:58 H:M"), 4411.9667)
check("H:M 0:00 → 0.0", extract_value(FIELDS['MB'], "MB: 0:00 H:M"), 0.0)
check("시간 필드도 소수 입력 허용(5.5)", extract_value(FIELDS['MB'], "MB: 5.5"), 5.5)
check("H:M 접미사 뒤 다음 필드로 안 넘어감", extract_value(FIELDS['HPP'], "HPP: 1674:18 H:M\nPF: 0:00"), 1674.3)

# ── parse_fields: 전체 필드 일괄 추출 ──
sample = "EVB: 1.1 RO: 2 HPP: 3 PF: 4.4 MB: 5.5 FF: 6 UV: 7 TOT: 8 CO: 9 CD: 10 CD2: 10.5 INT: 11 WT: 12.5"
parsed = parse_fields(sample)
check("모든 필드 추출", sorted(k for k, v in parsed.items() if v is not None), sorted(FIELDS))
check("MB 값", parsed['MB'], 5.5)
check("WT 값", parsed['WT'], 12.5)
check("CD2 값(CD와 별도)", parsed['CD2'], 10.5)
check("CD가 CD2에 오매치 안 됨", parsed['CD'], 10.0)

# ── parse_fields: 실제 장비 메일 본문(H:M + uS/cm + 잡음 라인) ──
real_body = (
    "EVB: 0:00 H:M\nRO: 210:21 H:M\nHPP: 1674:18 H:M\nPF: 0:00 H:M\n    13 #\n"
    "MB: 0:00 H:M\n    13 #\nMCDP: 00016654 #\nFF: 4412:30 H:M\nUV: 4411:58 H:M\nTOT: 1696:18 H:M\n"
    "CO: 13 uS/cm\nCD: 0,09 uS/cm\nCD2: 0,00 uS/cm\nInT: 31 'C\nWT: 26,5 'C\n"
    "IP: 192.168.10.100 (DHCP)\nPN: 619550\n"
)
rp = parse_fields(real_body)
check("실본문 RO", rp['RO'], 210.35)
check("실본문 HPP", rp['HPP'], 1674.3)
check("실본문 TOT", rp['TOT'], 1696.3)
check("실본문 CO", rp['CO'], 13.0)
check("실본문 CD (CD2에 오매치 안 됨)", rp['CD'], 0.09)
check("실본문 CD2 (별도 필드로 추출)", rp['CD2'], 0.0)
check("실본문 INT (InT 대소문자 무시)", rp['INT'], 31.0)
check("실본문 WT", rp['WT'], 26.5)

# ── extract_raw: MCDP(앞자리 0 보존) / 펌웨어 줄 원문 ──
check("MCDP 원문 문자열(앞자리 0 유지)", extract_raw(MCDP_PATTERN, real_body), "00016654")
check("MCDP 없으면 None", extract_raw(MCDP_PATTERN, "MB: 0:00\nFF: 1:00"), None)
fw_body = "TOT: 1696:18 H:M\nPN: 619550\n\nDIA22 V.1.3 08/05/25 (03be6d3d)\n"
check("펌웨어 줄 전체 추출", extract_raw(FW_PATTERN, fw_body), "DIA22 V.1.3 08/05/25 (03be6d3d)")
check("펌웨어 없으면 None", extract_raw(FW_PATTERN, "no version here"), None)

# ── parse_name_from_body: 본문 머리글에서 거래처명(영문). NAME / NAME_SERIAL 두 형태 ──
check("NAME_SERIAL 형태 → 끝의 _시리얼 제거",
      parse_name_from_body("SCMIZ_Hospital_2314C23 | 15/07/26 - 3\n\nEVB: 0:00 H:M\n", "2314C23"), "SCMIZ_Hospital")
check("NAME 단독 형태(시리얼 없음)",
      parse_name_from_body("GIBBEUM_Hospital | 15/07/26 - 7\nEVB: 0:00\n", "2520C42"), "GIBBEUM_Hospital")
check("공백/밑줄 포함 이름 + 선행 공백 제거",
      parse_name_from_body(" Gupo Sungshim HP_78_c3 | 16/07/26 - 4\nEVB: 0:00\n", "2610C26"), "Gupo Sungshim HP_78_c3")
check("끝의 _시리얼만 제거(중간 밑줄 유지)",
      parse_name_from_body("WJ VIC_Hospital_c3_e4_2424C21 | 15/07/26 - 1\n", "2424C21"), "WJ VIC_Hospital_c3_e4")
check("머리글에 파이프 없으면 None", parse_name_from_body("EVB: 0:00\nMB: 5\n", "2314C23"), None)
check("빈 본문은 None", parse_name_from_body("", "2314C23"), None)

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
check("빈 칸은 None(미설정 → 사용량 이연, 추측 45로 안 찍힘)", parse_spec("", "S1"), None)
check("해석 불가 오타도 None(미설정, 크래시 금지)", parse_spec("45.0(v2.1)", "S1"), None)
check("0 이하 스펙은 None(미설정)", parse_spec("0", "S1"), None)

# ── pick_name: 거래처명 한글 우선 → 영문 → 미등록 ──
check("한글 컬럼 우선", pick_name({'거래처명 (한글)': '리더스검진센터', '거래처명': 'Leaders Healthcare'}), '리더스검진센터')
check("한글 비면 영문 폴백", pick_name({'거래처명 (한글)': '', '거래처명': 'Leaders Healthcare'}), 'Leaders Healthcare')
check("한글 공백만이면 영문 폴백", pick_name({'거래처명 (한글)': '  ', '거래처명': 'Leaders'}), 'Leaders')
check("둘 다 없으면 미등록", pick_name({}), '미등록')
check("한글 컬럼만 있어도 동작", pick_name({'거래처명 (한글)': '중앙의료원'}), '중앙의료원')

# ── build_spec_map: 중복 시리얼은 첫 행 사용 ──
dup_records = [
    {'시리얼번호': '2202C44', '장비스펙': '45', '거래처명 (한글)': '용인명주병원'},
    {'시리얼번호': '2202C44', '장비스펙': '70', '거래처명 (한글)': '한강병원 1'},
    {'시리얼번호': ' 1945C41 ', '장비스펙': '60', '거래처명 (한글)': '이화검진센터'},
    {'시리얼번호': '', '장비스펙': '99', '거래처명 (한글)': '빈시리얼'},  # 무시돼야 함
]
sm = build_spec_map(dup_records)
check("중복 시리얼 첫 행 거래처명", sm['2202C44']['name'], '용인명주병원')
check("중복 시리얼 첫 행 스펙", sm['2202C44']['spec'], 45.0)
check("시리얼 공백 제거 후 등록", sm['1945C41']['name'], '이화검진센터')
check("빈 시리얼은 제외", '' in sm, False)
check("등록 시리얼 수", len(sm), 2)

# ── check_thresholds ──
# 실제 THRESHOLDS는 사용자가 자유롭게 고치는 설정값이므로, 판정 로직은 고정 목록으로 검증한다.
# (설정을 바꿨다고 테스트가 깨져 수집이 멈추면 안 된다.)
TEST_THRESHOLDS = [('ro', '>=', 3500, 'RO 3500h'), ('cd', '>=', 0.1, 'CD 0.1'), ('pf', '<=', 1, 'PF 1 이하')]
check("임계값 초과 감지", [h[1] for h in check_thresholds({'ro': 3600}, TEST_THRESHOLDS)], ['RO'])
check("임계값 미달", check_thresholds({'ro': 3000}, TEST_THRESHOLDS), [])
check("소수 임계값 초과(0.12)", [h[1] for h in check_thresholds({'cd': 0.12}, TEST_THRESHOLDS)], ['CD'])
check("소수 임계값 미달(0.09)", check_thresholds({'cd': 0.09}, TEST_THRESHOLDS), [])
check("이하(<=) 조건 감지", [h[1] for h in check_thresholds({'pf': 0.5}, TEST_THRESHOLDS)], ['PF'])
check("값 없음(None)은 판정 안 함", check_thresholds({'ro': None, 'cd': None, 'pf': None}, TEST_THRESHOLDS), [])

# 실제 THRESHOLDS 설정은 값이 아니라 '형태'만 검증한다 (오타는 잡고, 기준값 변경·항목 삭제는 허용).
for entry in THRESHOLDS:
    ok = (isinstance(entry, tuple) and len(entry) == 4
          and entry[0] in {k.lower() for k in FIELDS}
          and entry[1] in ('>=', '<=')
          and isinstance(entry[2], (int, float)))
    check(f"THRESHOLDS 항목 형태: {entry!r}", ok, True)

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

empty_plain = EmailMessage()
empty_plain.set_content("")  # HTML 전용 발송기가 흔히 붙이는 '빈 plain 파트'
empty_plain.add_alternative("<div>MB:&nbsp;3.5</div>", subtype='html')
check("빈 plain 파트가 HTML 폴백을 막으면 안 됨", extract_value(FIELDS['MB'], get_body(empty_plain)), 3.5)

with_attach = EmailMessage()
with_attach.set_content("MB: 7.5")
with_attach.add_attachment(b"log line", maintype='text', subtype='plain', filename='log.txt')
check("text/plain 첨부는 본문으로 오인하지 않음", extract_value(FIELDS['MB'], get_body(with_attach)), 7.5)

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
check("RFC2047 부분 인코딩 제목", decode_subject("=?utf-8?B?7Iuc7Iqk7YWc?= DIA-A77-heartbeat"), "시스템 DIA-A77-heartbeat")
check("RFC2047 전체 인코딩 제목(heartbeat 포함)",
      decode_subject("=?utf-8?B?7Iuc7Iqk7YWcIERJQS1DOS1oZWFydGJlYXQ=?="), "시스템 DIA-C9-heartbeat")
check("인코딩 제목에서 시리얼 추출",
      parse_serial(decode_subject("=?utf-8?B?7Iuc7Iqk7YWc?= DIA-A77-heartbeat")), "A77")

# ── dedup_key: Message-ID 없는 메일의 중복 방지 키 ──
dt = datetime.datetime(2026, 7, 14, 9, 0, 0, tzinfo=KST)
check("Message-ID가 있으면 그대로", dedup_key("<abc@dev>", "DIA-A1-heartbeat", dt), "<abc@dev>")
check("공백뿐인 Message-ID는 합성 키", dedup_key("  ", "DIA-A1-heartbeat", dt), "<synthetic:A1:20260714090000>")
check("None Message-ID는 합성 키", dedup_key(None, "DIA-A1-heartbeat", dt), "<synthetic:A1:20260714090000>")
check("합성 키는 결정적(재실행에도 동일)", dedup_key(None, "DIA-A1-heartbeat", dt), dedup_key("", "DIA-A1-heartbeat", dt))
check("시리얼 추출 실패 시 UNKNOWN 키", dedup_key(None, "no serial heartbeat", dt), "<synthetic:UNKNOWN:20260714090000>")

# ── parse_sheet_date: 시트 표시 형식과 무관한 날짜 해석 ──
check("ISO 형식", parse_sheet_date("2026-07-15"), datetime.date(2026, 7, 15))
check("한국 로케일 표시 형식", parse_sheet_date("2026. 7. 15"), datetime.date(2026, 7, 15))
check("슬래시 형식", parse_sheet_date("2026/07/15"), datetime.date(2026, 7, 15))
check("헤더 행", parse_sheet_date("날짜"), None)
check("빈 칸", parse_sheet_date(""), None)
check("None", parse_sheet_date(None), None)
check("무효 날짜(13월)", parse_sheet_date("2026-13-40"), None)

# ── 열 스키마: 시트 배치와의 호환 (바꾸면 기존 행 읽기가 깨진다) ──
# 신규 열 추가(MCDP=MB 옆, CD2=CD 옆, 펌웨어=맨 끝)로 MessageID 위치가 20→22로 이동.
check("시리얼 열 위치(D열)", COL_SERIAL, 3)
check("MB 열 위치(I열)", COL_MB, 8)
check("MCDP는 MB 바로 뒤", COLUMNS.index('MCDP'), 9)
check("CD2는 CD 바로 뒤", COLUMNS.index('CD2'), 15)
check("MessageID 열 위치(신규 열 반영 후)", COL_MSGID, 22)
check("펌웨어가 맨 끝 열", COLUMNS.index('펌웨어'), len(COLUMNS) - 1)

# ── parse_cli: argv → (mode, since). 무효 since는 fail-fast(ValueError) ──
def raises_valueerror(fn):
    try:
        fn()
        return False
    except ValueError:
        return True

check("무플래그 → cron", parse_cli([]), ('cron', None))
check("일반 인자만 → cron", parse_cli(['foo', 'bar']), ('cron', None))
check("--init → init(since None)", parse_cli(['--init']), ('init', None))
check("--init --since 파싱", parse_cli(['--init', '--since', '2026-01-01']), ('init', datetime.date(2026, 1, 1)))
check("--since만 있어도 날짜 파싱", parse_cli(['--since', '2026-03-05']), ('cron', datetime.date(2026, 3, 5)))
check("무효 since 형식 → ValueError", raises_valueerror(lambda: parse_cli(['--init', '--since', 'notadate'])), True)
check("13월 since → ValueError", raises_valueerror(lambda: parse_cli(['--init', '--since', '2026-13-40'])), True)
check("--since 값 없음 → ValueError", raises_valueerror(lambda: parse_cli(['--init', '--since'])), True)

# ── resolve_window: (IMAP 검색 기준, per-mail cutoff) ──
rw_now = datetime.datetime(2026, 7, 15, 12, 0, tzinfo=KST)
cron_crit, cron_cut = resolve_window('cron', None, rw_now)
check("cron cutoff = now - WINDOW_HOURS", cron_cut, rw_now - datetime.timedelta(hours=WINDOW_HOURS))
check("cron 검색 = (cutoff-1일) SINCE",
      cron_crit, f"(SINCE {(cron_cut - datetime.timedelta(days=1)).strftime('%d-%b-%Y')})")
init_crit, init_cut = resolve_window('init', datetime.date(2026, 1, 10), rw_now)
check("init+since cutoff = 그 날 00:00 KST", init_cut, datetime.datetime(2026, 1, 10, 0, 0, tzinfo=KST))
check("init+since 검색 = (since-1일) SINCE",
      init_crit, f"(SINCE {datetime.date(2026, 1, 9).strftime('%d-%b-%Y')})")
full_crit, full_cut = resolve_window('init', None, rw_now)
check("init 전체 cutoff None(모든 메일 통과)", full_cut, None)
check("init 전체 검색 = ALL", full_crit, 'ALL')

# ── build_init_notice: init 완료 통지(이상·오프라인 억제) ──
brn_now = datetime.datetime(2026, 7, 15, 10, 0, tzinfo=KST)
init_notice = build_init_notice(brn_now, 342, window_desc='전체')
check("init 통지: 백필 완료 문구", '백필 완료' in init_notice, True)
check("init 통지: 신규 적재 건수", '342건' in init_notice, True)
check("init 통지: 범위 표시", '전체' in init_notice, True)
check("init 통지: 이상 감지 라인 없음(억제)", '이상 감지' in init_notice, False)
check("init 통지: 오프라인 라인 없음(억제)", '오프라인' in init_notice, False)
# 부분 실패(중간 연결 오류) init은 '완료'로 오인되지 않게 '중단' 통지를 낸다 (structure gate S-1)
init_partial = build_init_notice(brn_now, 5, window_desc='전체', partial=True)
check("init 부분실패: '백필 완료' 문구 없음", '백필 완료' in init_partial, False)
check("init 부분실패: 중단 표시", '중단' in init_partial, True)
check("init 부분실패: 재실행 안내", '재실행' in init_partial, True)
check("init 부분실패: 적재 건수 표시", '5건' in init_partial, True)
check("init 성공(partial=False)은 완료 통지",
      '백필 완료' in build_init_notice(brn_now, 5, window_desc='전체', partial=False), True)

# ── build_alert_messages: 걸린 임계값 종류별 개별 메시지(최대 8통) + 오프라인 별도 1통 ──
# 판정 로직처럼 여기도 고정 목록으로 검증한다(실제 THRESHOLDS 값 변경에 테스트가 안 깨지게).
AM_THRESH = [('ro', '>=', 3500, 'RO 3500h'), ('cd', '>=', 0.1, 'CD 0.1'), ('co', '>=', 30, 'CO 30')]
am_now = datetime.datetime(2026, 7, 20, 10, 0, tzinfo=KST)
# 3종 중 2종(CD, RO)만 걸림 → 정확히 2통, THRESHOLDS 순서(RO 먼저) 유지
two = build_alert_messages({'CD 0.1': ['• [A] X (CD=0.12)', '• [B] Y (CD=0.2)'], 'RO 3500h': ['• [C] Z (RO=3600)']},
                           offline_devices=None, now=am_now, thresholds=AM_THRESH)
check("걸린 종류 수만큼 메시지(2종→2통)", len(two), 2)
check("메시지 순서는 THRESHOLDS 순서(RO 먼저)", ('RO 3500h' in two[0], 'CD 0.1' in two[1]), (True, True))
check("종류 메시지에 대수 표기", '· 1대' in two[0] and '· 2대' in two[1], True)
check("해당 종류의 장비 라인 포함", '• [A] X (CD=0.12)' in two[1], True)
check("안 걸린 종류(CO)는 메시지 없음", any('CO 30' in m for m in two), False)
check("걸린 것 없으면 빈 리스트(무음)", build_alert_messages({}, None, am_now, thresholds=AM_THRESH), [])
# 오프라인은 '거래처명 시리얼'을 모은 통합 1통. offline_skip이면 생략.
off = build_alert_messages({}, offline_devices=[('리더스검진센터', '2605C26')], now=am_now, thresholds=AM_THRESH)
check("오프라인만 있으면 1통", len(off), 1)
check("오프라인 통합 메시지: 헤더+대수", '오프라인 (오늘 heartbeat 없음)' in off[0] and '· 1대' in off[0], True)
check("오프라인 통합 메시지: 거래처명+시리얼 포함", '리더스검진센터 2605C26' in off[0], True)
check("offline_skip이면 오프라인 메시지 생략",
      build_alert_messages({}, offline_devices=[('A', 'X')], now=am_now, offline_skip='판정 생략', thresholds=AM_THRESH), [])
# 임계값 3종 + 오프라인 다 걸리면 4통 (오프라인은 여러 대여도 통합 1통)
full = build_alert_messages({'RO 3500h': ['• a'], 'CD 0.1': ['• b'], 'CO 30': ['• c']},
                            offline_devices=[('A', 'X'), ('B', 'Y')], now=am_now, thresholds=AM_THRESH)
check("3종 + 오프라인 → 4통", len(full), 4)
check("오프라인 통은 여러 대를 한 통에", full[3].count('\n') >= 2 and '· 2대' in full[3], True)

# ── build_offline_message: 통합 메시지(자르지 않음). 길이 제한 채널이면 telegram_chunks가 나눈다 ──
small = build_offline_message([('리더스검진센터', '2605C26'), ('용인명주병원', '2618C23')], '2026-07-20')
check("오프라인 통합: 대수 헤더", '· 2대' in small, True)
check("오프라인 통합: 두 장비 모두 한 통에", '리더스검진센터 2605C26' in small and '용인명주병원 2618C23' in small, True)
check("오프라인 통합: 한 통(4096 이하)", len(small) <= TG_MSG_LIMIT, True)
check("오프라인 통합: 청킹 안 됨(1통)", len(telegram_chunks(small)), 1)
# 아주 많아 4096을 넘으면 '자르지 않고' telegram_chunks가 여러 통으로 나눈다 — 전 장비 보존
huge = build_offline_message([('거래처명이조금길수있음병원', '%04dC99' % i) for i in range(600)], '2026-07-20')
check("오프라인 대량: 헤더 대수는 전체(600)", '· 600대' in huge, True)
check("오프라인 대량: 자르지 않음(…외 없음)", '…외' in huge, False)
check("오프라인 대량: 처음·중간·마지막 장비 모두 보존",
      all(('%04dC99' % i) in huge for i in (0, 300, 599)), True)
hc = telegram_chunks(huge)
check("오프라인 대량: 여러 통으로 분할", len(hc) > 1, True)
check("오프라인 대량: 각 통 4096 이하", all(len(c) <= TG_MSG_LIMIT for c in hc), True)
check("오프라인 대량: 분할해도 전 장비 보존(합치면 원본)", "\n".join(hc), huge)
check("빈 오프라인은 헤더만", build_offline_message([], '2026-07-20').endswith('· 0대'), True)

# ── telegram_chunks: 4096자 초과 시 줄 경계 분할(통째 거부 방지 안전망) ──
check("빈 문자열 → 빈 리스트", telegram_chunks(""), [])
check("짧은 메시지는 1통 그대로", telegram_chunks("hello\nworld"), ["hello\nworld"])
check("한도 이하면 안 쪼갬", len(telegram_chunks("x" * TG_MSG_LIMIT)), 1)
# 여러 줄이 한도를 넘으면 여러 통으로, 각 통은 한도 이하
many = "\n".join(["• line %03d" % i for i in range(1000)])  # 충분히 김
mc = telegram_chunks(many)
check("긴 메시지는 여러 통으로", len(mc) > 1, True)
check("각 조각은 한도 이하", all(len(c) <= TG_MSG_LIMIT for c in mc), True)
check("분할해도 내용 보존(줄 합치면 원본)", "\n".join("\n".join(mc).split("\n")), many)
# 한 줄 자체가 한도를 넘으면 그 줄을 강제 분할(무한루프·유실 방지)
long_line = "y" * (TG_MSG_LIMIT * 2 + 5)
lc = telegram_chunks(long_line)
check("초장문 한 줄도 강제 분할", len(lc) >= 2, True)
check("강제 분할 각 조각도 한도 이하", all(len(c) <= TG_MSG_LIMIT for c in lc), True)
check("강제 분할 내용 보존", "".join(lc), long_line)

# ── equipment_rows_to_add: 장비설정 미등록 시리얼 자동 등록 행 (reconciliation) ──
# 두 원천(existing_serials, this_run_serials)을 합쳐 spec_map에 없는 것만 행 생성.
EQ_HEADER = ['시리얼번호', '장비스펙', '거래처명', '거래처명 (한글)']
check("미등록만 행 생성(A1 이미 등록 제외), 시리얼+영문명 채움·스펙/한글 빈칸",
      equipment_rows_to_add([], ['A1', 'B2'], {'A1'}, {'A1': 'AlphaHosp', 'B2': 'BetaHosp'}, EQ_HEADER),
      [['B2', '', 'BetaHosp', '']])
_r = equipment_rows_to_add([], ['C3', 'D4'], set(), {'C3': None, 'D4': '미등록'}, EQ_HEADER)
check("영문명 None → 거래처명 빈칸", _r[0], ['C3', '', '', ''])
check("영문명 '미등록' → 거래처명 빈칸(정규화)", _r[1], ['D4', '', '', ''])
check("두 원천에 걸친 중복 시리얼은 1회만",
      equipment_rows_to_add(['E5'], ['E5', 'E5'], set(), {'E5': 'Eco'}, EQ_HEADER), [['E5', '', 'Eco', '']])
check("모두 등록됨 → 빈 목록", equipment_rows_to_add([], ['A1', 'B2'], {'A1', 'B2'}, {}, EQ_HEADER), [])
check("UNKNOWN·빈 시리얼 제외", equipment_rows_to_add([], ['UNKNOWN', '', '  '], set(), {}, EQ_HEADER), [])
check("헤더 순서가 달라도 그 순서로 정렬",
      equipment_rows_to_add([], ['F6'], set(), {'F6': 'Foxtrot'},
                            ['거래처명 (한글)', '거래처명', '시리얼번호', '장비스펙']),
      [['', 'Foxtrot', 'F6', '']])
# 복구 속성(결정적): this_run이 비어도 existing_serials(기존 RawData) 쪽 미등록 시리얼이 행이 된다.
# → 직전 실행의 장비설정 append 실패가 다음 실행에서 복구됨을 증명. existing를 무시하는 회귀면 여기서 실패.
check("복구: this_run 비어도 existing 쪽 미등록 시리얼이 대상",
      equipment_rows_to_add(['G7'], [], set(), {'G7': 'Golf'}, EQ_HEADER), [['G7', '', 'Golf', '']])
check("existing에 이미 장비설정 등록된 시리얼이면 대상 아님",
      equipment_rows_to_add(['G7'], [], {'G7'}, {'G7': 'Golf'}, EQ_HEADER), [])
check("두 원천 합집합(existing+this_run) 모두 대상",
      equipment_rows_to_add(['X1'], ['Y2'], set(), {'X1': 'Ex', 'Y2': 'Why'}, EQ_HEADER),
      [['X1', '', 'Ex', ''], ['Y2', '', 'Why', '']])
check("거래처명(한글) 열은 영문명과 구분되어 빈칸 유지",
      equipment_rows_to_add([], ['H8'], set(), {'H8': 'Hotel'}, EQ_HEADER)[0][3], '')
check("시리얼 공백 제거 후 비교/출력",
      equipment_rows_to_add([], [' I9 '], set(), {'I9': 'India'}, EQ_HEADER), [['I9', '', 'India', '']])

# ── raw_header_matches: RawData 헤더가 24열 COLUMNS와 정확히 일치 (마이그레이션 가드) ──
check("헤더 정확 일치", raw_header_matches(list(COLUMNS)), True)
check("셀 앞뒤 공백 있어도 일치", raw_header_matches([c + ' ' for c in COLUMNS]), True)
check("구 21열 헤더는 불일치(마이그레이션 필요)",
      raw_header_matches(['날짜', '요일', '거래처명', '시리얼번호', 'EVB', 'RO', 'HPP', 'PF', 'MB',
                          'FF', 'UV', 'TOT', 'CO', 'CD', 'INT', 'WT', '가동시간', '실사용량', 'PF환산',
                          '이론사용량', 'MessageID']),
      False)
check("빈 헤더는 불일치", raw_header_matches([]), False)
check("열 하나만 달라도 불일치", raw_header_matches(list(COLUMNS[:-1]) + ['틀린열']), False)

# ── run_incomplete: 연결오류/헤더/본문 스킵이 있으면 불완전(init은 '중단'으로 종료) ──
check("오류 없음 → 완전(False)", run_incomplete(None, 0, 0), False)
check("본문 스킵 1건 → 불완전(True, init 완료 아님)", run_incomplete(None, 0, 1), True)
check("헤더 오류 → 불완전(True)", run_incomplete(None, 2, 0), True)
check("연결 오류 → 불완전(True)", run_incomplete("conn lost", 0, 0), True)

# ── unrecordable: 본문 없음/MB 없음이면 기록 불가(이 스킵도 body_errors로 집계 → init 불완전) ──
check("빈 본문 → 기록 불가", unrecordable("", 5.0), True)
check("공백뿐 본문 → 기록 불가", unrecordable("   \n\t", 5.0), True)
check("MB 없으면(None) → 기록 불가", unrecordable("MB: ??", None), True)
check("본문+MB 있으면 기록 가능", unrecordable("MB: 5", 5.0), False)
check("MB 0.0도 기록 가능(None 아님)", unrecordable("MB: 0", 0.0), False)

if failures:
    print(f"❌ 테스트 {len(failures)}건 실패:")
    for f in failures:
        print(f"  - {f}")
    raise SystemExit(1)
print("✅ 모든 테스트 통과")
