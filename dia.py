import os
import json
import imaplib
import email
import datetime
import time
import sys
import gspread
import re
from oauth2client.service_account import ServiceAccountCredentials
from email.header import decode_header
from email.utils import parsedate_to_datetime

# 0. 대기 로직 (9시 20분까지 대기)
def wait_until_ready():
    """서버가 일찍 켜지면 9시 20분까지 대기 (날짜 역전 방지 로직)"""
    now = datetime.datetime.now()
    
    # 1. 오늘 날짜의 오전 9시 20분(UTC 00:20) 설정
    target_time = now.replace(hour=0, minute=20, second=0, microsecond=0)
    
    # 2. 만약 실행 시점이 '어제 23시'라면 target_time은 '오늘 00시'가 되어야 함
    #    만약 실행 시점이 '오늘 00시'인데 target_time보다 전이라면 기다려야 함
    
    # 한국 9시 20분(UTC 00:20)보다 전인지 체크 (전날 밤 22시~당일 00:20 사이 실행 시)
    # UTC 22:00 ~ 23:59 사이에 실행되었다면, 목표 시간은 '다음 날' 00:20임
    if now.hour >= 22: 
        target_time += datetime.timedelta(days=1)

    if now < target_time:
        wait_seconds = (target_time - now).total_seconds()
        print(f"⏰ 현재 시각(UTC): {now.strftime('%H:%M:%S')}")
        print(f"🚀 목표 시각(UTC): {target_time.strftime('%H:%M:%S')}")
        print(f"⏳ 9시 메일 수집을 위해 {int(wait_seconds)}초(약 {int(wait_seconds//60)}분) 대기합니다...")
        time.sleep(wait_seconds)
        print("✅ 대기 종료! 메일 수집을 시작합니다.")
    else:
        print(f"✅ 현재 시각(UTC): {now.strftime('%H:%M:%S')}, 목표 시각을 지났으므로 바로 시작합니다.")

# 1. 구글 시트 인증
def get_gspread_client():
    # GitHub Actions 환경에서는 보통 secrets를 통해 json을 생성하거나 파일을 포함합니다.
    json_file_path = 'credentials.json'
    if not os.path.exists(json_file_path):
        raise FileNotFoundError("❌ credentials.json 파일이 없습니다.")
    
    scope = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
    creds = ServiceAccountCredentials.from_json_keyfile_name(json_file_path, scope)
    return gspread.authorize(creds)

# 2. 본문 수치 추출 함수
def extract_value(pattern, body):
    match = re.search(pattern, body, re.IGNORECASE)
    if match:
        val = match.group(1).strip()
        val = val.replace(',', '.')  # 0,03 -> 0.03 변환
        try:
            if val.startswith('.'):
                val = '0' + val
            return float(val)
        except:
            return 0.0
    return 0.0

# 3. 메인 프로세스
def process_emails():
    # --- 시트 연결 및 장비스펙 로드 ---
    gc = get_gspread_client()
    doc = gc.open_by_key(os.environ.get('SHEET_ID'))
    
    spec_sheet = doc.worksheet("장비설정")
    spec_data = spec_sheet.get_all_records()
    spec_map = {str(d.get('시리얼번호', '')).strip(): {
        'spec': float(re.sub(r'[^0-9.]', '', str(d.get('장비스펙', '45'))) or 45.0),
        'name': d.get('거래처명', '미등록')
    } for d in spec_data if d.get('시리얼번호')}

    raw_sheet = doc.worksheet("통합RawData")
    existing_rows = raw_sheet.get_all_values()

    # --- 메일 서버 접속 (네이버) ---
    # 네이버 IMAP은 도메인 없는 아이디만 받으므로 @naver.com이 붙어 있으면 떼어낸다.
    naver_id = (os.environ.get('NAVER_ID') or '').strip()
    naver_pw = (os.environ.get('NAVER_PW') or '').strip()
    if '@' in naver_id:
        naver_id = naver_id.split('@')[0]

    if not naver_id or not naver_pw:
        raise RuntimeError("❌ NAVER_ID / NAVER_PW 환경변수가 비어 있습니다. Actions Secrets를 확인하세요.")

    mail = imaplib.IMAP4_SSL('imap.naver.com')
    try:
        mail.login(naver_id, naver_pw)
    except imaplib.IMAP4.error as e:
        raise RuntimeError(
            "❌ 네이버 IMAP 로그인 실패. 다음을 확인하세요:\n"
            "  1) 네이버 메일 > 환경설정 > POP3/IMAP 설정에서 IMAP/SMTP '사용' 상태인지\n"
            "  2) 2단계 인증을 쓴다면 일반 비밀번호가 아니라 '애플리케이션 비밀번호'를 NAVER_PW에 넣었는지\n"
            "  3) NAVER_ID가 도메인 없는 아이디인지 (예: hong@naver.com이 아니라 hong)\n"
            f"  원본 오류: {e}"
        )
    mail.select('inbox')
    
    # 시간 필터링 (넉넉하게 최근 14시간)
    now = datetime.datetime.now()
    cutoff_time = now - datetime.timedelta(hours=14)
    search_date = cutoff_time.strftime("%d-%b-%Y")
    
    result, data = mail.search(None, f'(SINCE {search_date})')
    all_final_data = []
    BASE_TEMP = 15

    print(f"🔎 {cutoff_time.strftime('%Y-%m-%d %H:%M')} 이후 메일 수집 중...")

    if not data[0]:
        print("📭 수집할 메일이 없습니다.")
        mail.logout()
        return

    for m_id in data[0].split():
        _, msg_data = mail.fetch(m_id, '(RFC822)')
        msg = email.message_from_bytes(msg_data[0][1])
        
        mail_date_raw = msg.get('Date')
        mail_dt = parsedate_to_datetime(mail_date_raw)
        if mail_dt.tzinfo:
            mail_dt = mail_dt.astimezone(datetime.timezone(datetime.timedelta(hours=9))).replace(tzinfo=None)
        
        if mail_dt < cutoff_time:
            continue

        raw_subject = msg.get('Subject')
        decoded_segments = decode_header(raw_subject)
        subject = "".join([
            content.decode(charset or 'utf-8', errors='ignore') if isinstance(content, bytes) else str(content)
            for content, charset in decoded_segments
        ])

        if "heartbeat" not in subject.lower():
            continue
            
        serial = subject.split('-')[1].strip() if '-' in subject else "UNKNOWN"
        serial = re.sub(r'\s+', '', serial)
        
        # 메일 본문 추출
        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
                    body = part.get_payload(decode=True).decode(errors='ignore')
                    break
        else:
            body = msg.get_payload(decode=True).decode(errors='ignore')
        
        # 데이터 추출
        curr_mb = extract_value(r'MB\s*[:\s]*(\d*\.?\d*)', body)
        curr_pf = extract_value(r'PF\s*[:\s]*(\d*\.?\d*)', body)
        curr_wt = extract_value(r'WT\s*[:\s]*(\d*\.?\d*)', body)
        evb = extract_value(r'EVB\s*[:\s]*(\d*\.?\d*)', body)
        ro = extract_value(r'RO\s*[:\s]*(\d*\.?\d*)', body)
        hpp = extract_value(r'HPP\s*[:\s]*(\d*\.?\d*)', body)
        ff = extract_value(r'FF\s*[:\s]*(\d*\.?\d*)', body)
        uv = extract_value(r'UV\s*[:\s]*(\d*\.?\d*)', body)
        tot = extract_value(r'TOT\s*[:\s]*(\d*\.?\d*)', body)
        co = extract_value(r'CO\s*[:=\s]*([\d,.]+)', body)
        cd = extract_value(r'CD\s*[:=\s]*([\d,.]+)', body)
        i_nt = extract_value(r'INT\s*[:\s]*(\d*\.?\d*)', body)

        # --- 로직 계산 ---
        device_info = spec_map.get(serial, {'spec': 45.0, 'name': '미등록'})
        last_mb = 0.0
        for row in reversed(existing_rows):
            if len(row) > 3 and row[3] == serial:
                try:
                    last_mb = float(row[8])
                    break
                except: continue
        
        if last_mb > 0:
            if curr_mb < last_mb:
                diff_hours = curr_mb
                theory_mb = diff_hours * device_info['spec']
            else:
                diff_hours = curr_mb - last_mb
                actual_usage = diff_hours * device_info['spec']
                theory_mb = actual_usage * (1 + (curr_wt - BASE_TEMP) * 0.03)
        else:
            diff_hours = curr_mb
            theory_mb = diff_hours * device_info['spec']

        actual_mb_usage = diff_hours * device_info['spec']

        all_final_data.append([
            mail_dt.strftime("%Y-%m-%d"), mail_dt.strftime("%A"), device_info['name'], serial,
            evb, ro, hpp, curr_pf, curr_mb, ff, uv, tot, co, cd, i_nt, curr_wt,
            round(diff_hours, 2), round(actual_mb_usage, 2), 
            round(curr_pf / 250, 4), round(theory_mb, 2)
        ])

    if all_final_data:
        raw_sheet.append_rows(all_final_data, value_input_option='USER_ENTERED')
        print(f"🚀 총 {len(all_final_data)}건 업데이트 완료!")
    
    mail.logout()

# --- 실제 실행부 ---
if __name__ == "__main__":
    wait_until_ready()  # 1. 먼저 기다린다
    process_emails()    # 2. 그 다음 일을 한다
