import os
import re
import sys
import json
import html as html_lib
import email
import imaplib
import datetime
import urllib.request
import urllib.parse
import gspread
from email.header import decode_header
from email.utils import parsedate_to_datetime

# ─── 도메인 상수 (계산 계수는 여기서만 수정) ───
KST = datetime.timezone(datetime.timedelta(hours=9))
BASE_TEMP = 15        # 온도 보정 기준온도(도)
TEMP_COEF = 0.03      # 온도 보정계수(도당 3%)
PF_DIVISOR = 250      # PF 환산 상수
DEFAULT_SPEC = 45.0   # 장비스펙 셀이 비어 있거나 해석 불가일 때 기본값
WINDOW_HOURS = 48     # 수집 창(시간). 하루 실행이 실패해도 다음 날 자동으로 메꿔지도록 이틀치.

# 통합RawData 열 순서. 시트의 열 구조와 이 목록은 항상 함께 바뀌어야 한다.
COLUMNS = [
    '날짜', '요일', '거래처명', '시리얼번호',
    'EVB', 'RO', 'HPP', 'PF', 'MB', 'FF', 'UV', 'TOT', 'CO', 'CD', 'INT', 'WT',
    '가동시간', '실사용량', 'PF환산', '이론사용량', 'MessageID',
]
COL_SERIAL = COLUMNS.index('시리얼번호')
COL_MB = COLUMNS.index('MB')
COL_MSGID = COLUMNS.index('MessageID')

# 본문 수치 추출 패턴. \b 단어 경계로 PRINT 속 INT, CO2 속 CO 같은 오매치를 막는다.
# 숫자부는 소수점 콤마 표기(0,03)를 허용하되 최소 한 자리 숫자를 요구한다(빈 매치 금지).
NUM = r'(\d+(?:[.,]\d+)*|[.,]\d+)'
FIELDS = {
    name: rf'\b{name}\b\s*[:=]?\s*{NUM}'
    for name in ('EVB', 'RO', 'HPP', 'PF', 'MB', 'FF', 'UV', 'TOT', 'CO', 'CD', 'INT', 'WT')
}

# =========================================================
#  텔레그램 알림 설정
# =========================================================
# 알림을 걸 수치 임계값 목록. (필드, 비교, 기준값, 설명)
#   비교 '>=' : 값이 기준값 이상이면 알림
#   비교 '<=' : 값이 기준값 이하이면 알림
# 필드로 쓸 수 있는 이름: evb, ro, hpp, pf, mb, ff, uv, tot, co, cd, int, wt
#
# 메일 본문에서 값을 못 찾은 필드는 판정하지 않습니다('값 없음'이 0으로 오탐되지 않음).
THRESHOLDS = [
    ('tot', '>=', 2000, '총 가동시간 2000시간 경과'),
    # 아래는 예시입니다. 원하는 항목만 주석(#)을 풀고 기준값을 채우세요.
    # ('wt', '>=', 40,  '온도 40도 이상'),
    # ('co', '>=', 5,   'CO 이상치'),
    # ('cd', '>=', 5,   'CD 이상치'),
]


def send_telegram(text):
    """텔레그램 봇으로 메시지를 보낸다. 토큰/chat_id가 없으면 조용히 건너뛴다."""
    token = (os.environ.get('TG_BOT_TOKEN') or '').strip()
    chat_id = (os.environ.get('TG_CHAT_ID') or '').strip()
    if not token or not chat_id:
        print("⚠️ TG_BOT_TOKEN / TG_CHAT_ID 미설정 → 텔레그램 알림 건너뜀")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({
        'chat_id': chat_id,
        'text': text,
        'parse_mode': 'HTML',
        'disable_web_page_preview': 'true',
    }).encode()
    try:
        req = urllib.request.Request(url, data=payload)
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
        print("📨 텔레그램 알림 전송 완료")
    except Exception as e:
        print(f"⚠️ 텔레그램 전송 실패: {e}")


def check_thresholds(metrics):
    """metrics(dict)를 THRESHOLDS와 비교해 걸린 조건 목록을 돌려준다. 값이 None인 필드는 건너뛴다."""
    hits = []
    for field, op, limit, desc in THRESHOLDS:
        val = metrics.get(field)
        if val is None:
            continue  # 본문에서 값을 못 찾은 필드 — 가짜 0으로 오탐하지 않음
        if op == '>=' and val >= limit:
            hits.append((desc, field.upper(), val))
        elif op == '<=' and val <= limit:
            hits.append((desc, field.upper(), val))
    return hits


# ─── 순수 함수 (tests.py에서 검증) ───
def extract_value(pattern, body):
    """본문에서 수치 하나를 추출. 못 찾거나 숫자로 해석 불가면 None (값 0과 '못 찾음'을 구분)."""
    match = re.search(pattern, body, re.IGNORECASE)
    if not match:
        return None
    val = match.group(1).replace(',', '.')  # 장비 메일의 콤마는 소수점 표기 (0,03 -> 0.03)
    if val.startswith('.'):
        val = '0' + val
    try:
        return float(val)
    except ValueError:
        return None  # '1,234.56'처럼 규약이 섞인 값은 조용히 틀리게 적느니 건너뛴다


def parse_fields(body):
    """본문에서 12개 필드를 한 번에 추출."""
    return {name: extract_value(pattern, body) for name, pattern in FIELDS.items()}


def parse_serial(subject):
    """제목에서 시리얼번호 추출. 기본 형식은 '접두어-시리얼-heartbeat'. 실패하면 None."""
    m = re.search(r'-\s*([A-Za-z0-9-]+?)\s*-?\s*heartbeat', subject, re.IGNORECASE)
    if m:
        return m.group(1).strip('-') or None
    if '-' in subject:  # 형식이 조금 어긋난 제목 대비 예비 경로
        cand = re.sub(r'heartbeat.*', '', subject.split('-', 1)[1], flags=re.IGNORECASE).strip()
        tokens = cand.split()
        if tokens:
            return tokens[0].strip('-') or None
    return None


def html_to_text(raw):
    """HTML 본문에서 태그를 걷어내 라벨-값 사이에 태그가 끼어도 수치를 찾을 수 있게 한다."""
    return html_lib.unescape(re.sub(r'<[^>]+>', ' ', raw))


def get_body(msg):
    """메일 본문 추출. text/plain 우선, 없으면 text/html을 텍스트로 변환."""
    if msg.is_multipart():
        html_body = ''
        for part in msg.walk():
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            if ctype == 'text/plain':
                return payload.decode(errors='ignore')
            if ctype == 'text/html' and not html_body:
                html_body = html_to_text(payload.decode(errors='ignore'))
        return html_body
    payload = msg.get_payload(decode=True)
    text = payload.decode(errors='ignore') if payload is not None else ''
    if msg.get_content_type() == 'text/html':
        return html_to_text(text)
    return text


def compute_usage(curr_mb, last_mb, curr_wt, spec):
    """(가동시간, 실사용량, 이론사용량) 계산.

    직전 MB보다 작아졌으면 계수기 리셋으로 보고 이번 값을 그대로 가동시간으로 쓴다.
    이론사용량은 수온(WT)이 기준온도에서 1도 벗어날 때마다 TEMP_COEF만큼 보정한다.
    WT를 못 찾은 메일은 보정 없이 계산한다(예전처럼 0도로 간주하면 45%나 깎였다).
    """
    if last_mb and last_mb > 0 and curr_mb >= last_mb:
        diff_hours = curr_mb - last_mb
        wt = curr_wt if curr_wt is not None else BASE_TEMP
        theory = diff_hours * spec * (1 + (wt - BASE_TEMP) * TEMP_COEF)
    else:
        diff_hours = curr_mb  # 첫 기록 또는 계수기 리셋
        theory = diff_hours * spec
    return round(diff_hours, 2), round(diff_hours * spec, 2), round(theory, 2)


def parse_spec(cell, serial):
    """장비설정 시트의 장비스펙 셀 해석. 오타가 전체 실행을 죽이지 않게 기본값으로 대체."""
    s = re.sub(r'[^0-9.]', '', str(cell).replace(',', '.'))
    if not s:
        return DEFAULT_SPEC
    try:
        return float(s)
    except ValueError:
        print(f"⚠️ 시리얼 {serial}의 장비스펙 값 {cell!r}을 해석하지 못해 기본값 {DEFAULT_SPEC}을 사용합니다.")
        return DEFAULT_SPEC


def decode_subject(raw_subject):
    if not raw_subject:
        return ''
    return ''.join(
        content.decode(charset or 'utf-8', errors='ignore') if isinstance(content, bytes) else str(content)
        for content, charset in decode_header(raw_subject)
    )


def parse_mail_dt(raw_date):
    """Date 헤더를 KST aware datetime으로. 시간대 없는 헤더는 UTC로 간주. 실패하면 None."""
    if not raw_date:
        return None
    try:
        dt = parsedate_to_datetime(raw_date)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(KST)


# ─── 환경/인증 ───
def require_env(*names):
    missing = [n for n in names if not (os.environ.get(n) or '').strip()]
    if missing:
        for n in missing:
            print(f"❌ GitHub Secrets에 {n} 값이 비어 있습니다. 저장소 Settings → Secrets에서 등록했는지 확인하세요.")
        sys.exit(1)


def get_gspread_client():
    path = 'credentials.json'
    if not os.path.exists(path):
        print("❌ credentials.json 파일이 없습니다. GCP_JSON 비밀값이 등록됐는지 확인하세요.")
        sys.exit(1)
    try:
        with open(path) as f:
            json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        print("❌ GCP_JSON 비밀값이 비어 있거나 잘못 붙여넣어졌습니다. 열쇠 파일 내용을 처음 {부터 마지막 }까지 통째로 다시 붙여넣으세요.")
        sys.exit(1)
    # BackOffHTTPClient: 구글 API가 일시적으로 실패(429/5xx)해도 자동 재시도
    return gspread.service_account(filename=path, http_client=gspread.BackOffHTTPClient)


def open_doc(gc):
    try:
        return gc.open_by_key(os.environ['SHEET_ID'].strip())
    except gspread.exceptions.SpreadsheetNotFound:
        print("❌ SHEET_ID로 시트를 찾을 수 없습니다. 시트 주소의 /d/와 /edit 사이 문자열을 다시 복사하세요.")
    except PermissionError:
        print("❌ 시트에 접근할 권한이 없습니다. 서비스 계정(로봇 이메일)을 시트에 '편집자'로 공유했는지 확인하세요.")
    sys.exit(1)


def imap_login():
    """네이버 IMAP 접속. 도메인 없는 아이디만 받으므로 @naver.com이 붙어 있으면 떼어낸다."""
    naver_id = os.environ['NAVER_ID'].strip()
    naver_pw = os.environ['NAVER_PW'].strip()
    if '@' in naver_id:
        naver_id = naver_id.split('@')[0]

    mail = imaplib.IMAP4_SSL('imap.naver.com', timeout=60)
    try:
        mail.login(naver_id, naver_pw)
    except imaplib.IMAP4.error as e:
        print(
            "❌ 네이버 IMAP 로그인 실패. 다음을 확인하세요:\n"
            "  1) 네이버 메일 > 환경설정 > POP3/IMAP 설정에서 IMAP/SMTP '사용' 상태인지\n"
            "  2) 일반 비밀번호가 아니라 '애플리케이션 비밀번호'를 NAVER_PW에 넣었는지 (2단계 인증 필수)\n"
            "  3) NAVER_ID가 도메인 없는 아이디인지 (예: hong@naver.com이 아니라 hong)\n"
            f"  원본 오류: {e}"
        )
        sys.exit(1)
    return mail


def record_last_run(doc, now):
    """'실행상태' 탭에 마지막 실행 시각을 남긴다. 시트만 봐도 수집이 멈췄는지 알 수 있게."""
    try:
        try:
            ws = doc.worksheet('실행상태')
        except gspread.exceptions.WorksheetNotFound:
            ws = doc.add_worksheet('실행상태', rows=2, cols=2)
        ws.update_acell('A1', '마지막 실행(한국시간)')
        ws.update_acell('B1', now.strftime('%Y-%m-%d %H:%M'))
    except Exception as e:
        print(f"⚠️ 실행상태 기록 실패(수집에는 영향 없음): {e}")


# ─── 메인 프로세스 ───
def process_emails():
    # --- 시트 연결 및 장비스펙 로드 ---
    gc = get_gspread_client()
    doc = open_doc(gc)
    try:
        spec_sheet = doc.worksheet('장비설정')
        raw_sheet = doc.worksheet('통합RawData')
    except gspread.exceptions.WorksheetNotFound as e:
        print(f"❌ 시트에서 탭을 찾지 못했습니다: {e}. 탭 이름이 '장비설정', '통합RawData'인지 확인하세요.")
        sys.exit(1)

    spec_map = {}
    for d in spec_sheet.get_all_records():
        sn = str(d.get('시리얼번호', '')).strip()
        if sn:
            spec_map[sn] = {'spec': parse_spec(d.get('장비스펙', ''), sn), 'name': d.get('거래처명', '미등록')}

    existing_rows = raw_sheet.get_all_values()
    if not existing_rows:
        raw_sheet.append_row(COLUMNS, value_input_option='RAW')

    # 기존 행에서 (1) 이미 기록한 메일의 Message-ID, (2) 장비별 마지막 MB 값을 한 번에 수집
    seen_ids = set()
    last_mb_map = {}
    for row in existing_rows:
        if len(row) > COL_MSGID and row[COL_MSGID].strip():
            seen_ids.add(row[COL_MSGID].strip())
        if len(row) > COL_MB:
            serial = row[COL_SERIAL].strip()
            if serial and serial != 'UNKNOWN':
                try:
                    mb = float(row[COL_MB].replace(',', ''))  # 시트 표시값의 콤마는 천단위 구분
                except ValueError:
                    continue  # 헤더 행, 빈 칸 등
                if mb > 0:
                    last_mb_map[serial] = mb

    # --- 메일 서버 접속 (네이버) ---
    mail = imap_login()
    mail.select('inbox')

    now = datetime.datetime.now(KST)
    cutoff_time = now - datetime.timedelta(hours=WINDOW_HOURS)
    # IMAP SINCE는 날짜 단위 필터라 정밀 필터는 아래 mail_dt 비교가 담당. 시간대 오차 대비 하루 여유.
    search_date = (cutoff_time - datetime.timedelta(days=1)).strftime('%d-%b-%Y')
    _, data = mail.search(None, f'(SINCE {search_date})')

    print(f"🔎 {cutoff_time.strftime('%Y-%m-%d %H:%M')}(한국시간) 이후 heartbeat 메일 수집 중...")

    # 1차: 헤더만 훑어서 대상 메일 선별 (BODY.PEEK: 다른 메일의 읽음 표시를 건드리지 않음)
    candidates = []
    seen_serials = set()   # 오늘(한국시간) heartbeat가 온 시리얼 — 오프라인 감지용
    msg_ids = data[0].split() if data[0] else []
    for m_id in msg_ids:
        try:
            _, hdr_data = mail.fetch(m_id, '(BODY.PEEK[HEADER.FIELDS (SUBJECT DATE MESSAGE-ID)])')
            hdr = email.message_from_bytes(hdr_data[0][1])
            subject = decode_subject(hdr.get('Subject'))
            if 'heartbeat' not in subject.lower():
                continue
            mail_dt = parse_mail_dt(hdr.get('Date'))
            if mail_dt is None or mail_dt < cutoff_time:
                continue
            if mail_dt.date() == now.date():
                s = parse_serial(subject)
                if s:
                    seen_serials.add(s)  # 중복 여부와 무관하게 '오늘 살아있음'은 기록
            msg_id = (hdr.get('Message-ID') or '').strip()
            if msg_id and msg_id in seen_ids:
                continue  # 이미 시트에 있는 메일 — 수동 실행·재실행이 겹쳐도 중복 기록 없음
            candidates.append((mail_dt, m_id, subject, msg_id))
        except Exception as e:
            print(f"⚠️ 메일 헤더 처리 실패, 건너뜁니다: {e}")

    # 2차: 시간순으로 본문을 읽어 계산 (같은 장비 메일이 여러 통이어도 diff가 순서대로 이어지게)
    candidates.sort(key=lambda c: c[0])
    all_final_data = []
    alert_lines = []
    run_seen_ids = set()

    for mail_dt, m_id, subject, msg_id in candidates:
        try:
            if msg_id and msg_id in run_seen_ids:
                continue
            _, msg_data = mail.fetch(m_id, '(BODY.PEEK[])')
            msg = email.message_from_bytes(msg_data[0][1])
            body = get_body(msg)
            values = parse_fields(body)

            if not body.strip() or values['MB'] is None:
                print(f"⚠️ 본문에서 MB 값을 찾지 못해 건너뜁니다 (제목: {subject})")
                continue  # 0.0으로 잘못 기록하면 다음 날 사용량 계산까지 오염되므로 누락이 낫다

            serial = parse_serial(subject) or 'UNKNOWN'
            curr_mb = values['MB']
            device = spec_map.get(serial)

            if device is None:
                # 미등록/식별 실패 장비: 원시값만 기록. 장비설정에 등록하면 다음 실행부터 계산됨.
                print(f"⚠️ 장비설정에 없는 시리얼: {serial} (제목: {subject}) — 원시값만 기록합니다.")
                name = '미등록'
                diff_hours = actual_usage = pf_conv = theory = ''
            else:
                name = device['name']
                diff_hours, actual_usage, theory = compute_usage(
                    curr_mb, last_mb_map.get(serial), values['WT'], device['spec'])
                pf_conv = round(values['PF'] / PF_DIVISOR, 4) if values['PF'] is not None else ''

            if serial != 'UNKNOWN' and curr_mb > 0:
                last_mb_map[serial] = curr_mb  # 같은 실행 안의 다음 메일도 올바른 직전값을 보게

            # 임계값 알림 판정
            metrics = {k.lower(): v for k, v in values.items()}
            for desc, label, val in check_thresholds(metrics):
                alert_lines.append(
                    f"• [{html_lib.escape(str(name))}] {html_lib.escape(serial)} — {desc} ({label}={val})")

            def cell(v):
                return v if v is not None else ''  # 못 찾은 값은 가짜 0 대신 빈칸으로

            all_final_data.append([
                mail_dt.strftime('%Y-%m-%d'), mail_dt.strftime('%A'), name, serial,
                cell(values['EVB']), cell(values['RO']), cell(values['HPP']), cell(values['PF']),
                curr_mb, cell(values['FF']), cell(values['UV']), cell(values['TOT']),
                cell(values['CO']), cell(values['CD']), cell(values['INT']), cell(values['WT']),
                diff_hours, actual_usage, pf_conv, theory, msg_id,
            ])
            if msg_id:
                run_seen_ids.add(msg_id)
        except Exception as e:
            print(f"⚠️ 메일 처리 실패, 건너뜁니다 (제목: {subject}): {e}")

    mail.logout()

    if all_final_data:
        # RAW: 시리얼번호가 숫자여도 문자열 그대로 저장되어 다음 실행의 직전값 조회가 어긋나지 않음
        raw_sheet.append_rows(all_final_data, value_input_option='RAW')
        print(f"🚀 총 {len(all_final_data)}건 업데이트 완료!")
    else:
        print("📭 새로 기록할 메일이 없습니다.")

    # --- 오프라인 감지: 등록된 시리얼인데 오늘 heartbeat가 안 온 장비 ---
    # 아침 heartbeat(9시께)가 도착하기 전에 수동 실행하면 전 장비가 오프라인으로 오탐되므로
    # 9시 30분(한국시간) 이후 실행에서만 판정한다.
    if now.timetz().replace(tzinfo=None) >= datetime.time(9, 30):
        offline = sorted(set(spec_map.keys()) - seen_serials)
    else:
        offline = []
        print("ℹ️ 오전 9시 30분 이전 실행 — 오프라인 판정은 건너뜁니다.")
    offline_lines = [f"• [{html_lib.escape(str(spec_map[s]['name']))}] {html_lib.escape(s)}" for s in offline]

    # --- 텔레그램 일일 요약 전송 ---
    summary = [
        f"📊 <b>DIA 일일 수집</b> ({now.strftime('%Y-%m-%d')})",
        f"수집 {len(all_final_data)}건 · 이상 {len(alert_lines)}건 · 오프라인 {len(offline_lines)}건",
    ]
    if alert_lines:
        summary.append("\n⚠️ <b>이상 감지</b>")
        summary.extend(alert_lines)
    if offline_lines:
        summary.append("\n🔌 <b>오프라인 (오늘 heartbeat 없음)</b>")
        summary.extend(offline_lines)
    send_telegram("\n".join(summary))

    record_last_run(doc, now)


# --- 실제 실행부 ---
if __name__ == '__main__':
    require_env('NAVER_ID', 'NAVER_PW', 'SHEET_ID')
    try:
        process_emails()
    except SystemExit:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        # 스크립트가 제대로 못 돌면 텔레그램으로도 알린다
        send_telegram(
            "🚨 <b>DIA 스크립트 오류</b>\n"
            f"<code>{html_lib.escape(str(e)[:800])}</code>"
        )
        sys.exit(1)
