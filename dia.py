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
import urllib.error
try:
    import gspread
except ImportError:  # 로컬에서 텔레그램 점검(--test-telegram/--chat-id)만 할 땐 gspread 없이도 임포트되게
    gspread = None
from email.header import decode_header
from email.utils import parsedate_to_datetime

# ─── 도메인 상수 (계산 계수는 여기서만 수정) ───
KST = datetime.timezone(datetime.timedelta(hours=9))
BASE_TEMP = 15        # 온도 보정 기준온도(도)
TEMP_COEF = 0.03      # 온도 보정계수(도당 3%)
PF_DIVISOR = 250      # PF 환산 상수
WINDOW_HOURS = int(os.environ.get('WINDOW_HOURS') or 48)  # 수집 창(시간). 기본 이틀치. 재수집 땐 env로 넓힘.
RAW_SHEET_TAB = 'RawData'   # 수집 데이터 탭 이름 (시트 탭명과 반드시 일치)

# 통합RawData 열 순서. 시트의 열 구조와 이 목록은 항상 함께 바뀌어야 한다.
COLUMNS = [
    '날짜', '요일', '거래처명', '시리얼번호',
    'EVB', 'RO', 'HPP', 'PF', 'MB', 'MCDP', 'FF', 'UV', 'TOT',
    'CO', 'CD', 'CD2', 'INT', 'WT',
    '가동시간', '실사용량', 'PF환산', '이론사용량', 'MessageID', '펌웨어',
]
COL_SERIAL = COLUMNS.index('시리얼번호')
COL_NAME = COLUMNS.index('거래처명')
COL_MB = COLUMNS.index('MB')
COL_MSGID = COLUMNS.index('MessageID')

# 본문 수치 추출 패턴. \b 단어 경계로 PRINT 속 INT, CO2 속 CO 같은 오매치를 막는다.
# 장비 메일은 값을 두 가지로 적는다:
#   - 시간 카운터(EVB/RO/HPP/PF/MB/FF/UV/TOT): '210:21 H:M' 처럼 시:분. → 소수 시간(210.35)으로 환산.
#   - 수질/온도(CO/CD/INT/WT): '26,5', '0,09' 처럼 소수(콤마=소수점).
# 숫자부는 최소 한 자리 숫자를 요구한다(빈 매치 금지).
TIME_FIELDS = ('EVB', 'RO', 'HPP', 'PF', 'MB', 'FF', 'UV', 'TOT')  # 시:분 카운터
NUM_FIELDS = ('CO', 'CD', 'CD2', 'INT', 'WT')                      # 소수값 (CD2=2차 처리수 전도도)
HM = r'(\d+:\d+|\d+(?:[.,]\d+)*|[.,]\d+)'   # 시:분 또는 소수
NUM = r'(\d+(?:[.,]\d+)*|[.,]\d+)'          # 소수만
FIELDS = {name: rf'\b{name}\b\s*[:=]?\s*{HM}' for name in TIME_FIELDS}
FIELDS.update({name: rf'\b{name}\b\s*[:=]?\s*{NUM}' for name in NUM_FIELDS})

# 아래 두 값은 수치 환산 없이 원문 그대로 남긴다.
#   MCDP: '00090685' 카운터 — 앞자리 0을 보존하려 문자열로 저장.
#   펌웨어: 'DIA22 V.1.3 08/05/25 (03be6d3d)' 버전 줄 전체.
MCDP_PATTERN = r'\bMCDP\b\s*[:=]?\s*(\d+)'
FW_PATTERN = r'(DIA\d+\s+V\.[\d.]+\s+\d{1,2}/\d{1,2}/\d{2,4}\s+\([0-9A-Fa-f]+\))'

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
    # 시간 카운터(시:분 → 소수 시간). 부품 교체·점검 주기 경보.
    ('ro',  '>=', 3500,  'RO(역삼투) 가동시간 3500h 경과'),
    ('hpp', '>=', 3500,  'HPP(고압펌프) 가동시간 3500h 경과'),
    ('pf',  '>=', 250,   'PF 가동시간 250h 경과'),
    ('uv',  '>=', 17000, 'UV 램프 사용시간 17000h 경과(약 2년)'),
    ('mb',  '>=', 160,   'MB 카운터 160h 이상'),
    ('tot', '>=', 2000,  '총 가동시간 2000h 경과'),   # 이전에 요청한 값 — 필요 없으면 이 줄 삭제
    # 수질(전도도, uS/cm). 높을수록 불순물↑.
    ('co',  '>=', 30,    'CO(공급수 전도도) 30 uS/cm 이상'),
    ('cd',  '>=', 0.1,   'CD(처리수 전도도) 0.1 uS/cm 이상 — 정수 품질 저하'),
]


TG_MSG_LIMIT = 4096  # 텔레그램 sendMessage 텍스트 최대 길이(자). 넘으면 400 too long으로 통째 거부된다.


def telegram_chunks(text, limit=TG_MSG_LIMIT):
    """text를 limit 이하 조각들로 나눈다. 되도록 줄(\\n) 경계에서 자르고,
    한 줄 자체가 limit를 넘으면 그 줄만 강제로 잘라 유실·무한루프를 막는다.

    한도를 넘긴 메시지를 통째 거부당하지 않게 하는 안전망. 빈 문자열은 빈 리스트를 돌려준다.
    """
    chunks = []
    cur = ''
    for line in text.split('\n'):
        while len(line) > limit:            # 한 줄 자체가 한도 초과 → 강제 분할
            if cur:
                chunks.append(cur)
                cur = ''
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = line if not cur else cur + '\n' + line
        if len(candidate) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = candidate
    if cur:
        chunks.append(cur)
    return chunks


def _send_telegram_api(token, chat_id, text):
    """텔레그램 sendMessage 한 통 전송. 성공하면 True. (호출부가 4096자 이하 조각을 넘긴다)"""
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
        return True
    except urllib.error.HTTPError as e:
        # 텔레그램은 실패 사유를 본문에 담아준다 (예: chat not found, message is too long)
        detail = ''
        try:
            detail = e.read().decode(errors='ignore')
        except Exception:
            pass
        print(f"⚠️ 텔레그램 전송 실패(HTTP {e.code}): {detail or e}")
        return False
    except Exception as e:
        print(f"⚠️ 텔레그램 전송 실패: {e}")
        return False


def send_telegram(text):
    """텔레그램 봇으로 메시지를 보낸다. 4096자를 넘으면 줄 경계로 나눠 여러 통 전송한다.

    모든 조각이 성공해야 True. 토큰/chat_id가 없으면 조용히 건너뛴다.
    """
    token = (os.environ.get('TG_BOT_TOKEN') or '').strip()
    chat_id = (os.environ.get('TG_CHAT_ID') or '').strip()
    if not token or not chat_id:
        print("⚠️ TG_BOT_TOKEN / TG_CHAT_ID 미설정 → 텔레그램 알림 건너뜀")
        return False
    chunks = telegram_chunks(text)
    if not chunks:
        return True  # 보낼 내용이 없으면 성공으로 간주(빈 메시지는 애초에 안 보냄)
    ok = True
    for c in chunks:  # all()은 단락 평가라 앞 조각 실패 시 뒤를 안 보낸다 — 전부 시도한다
        if not _send_telegram_api(token, chat_id, c):
            ok = False
    if ok:
        print("📨 텔레그램 알림 전송 완료" + (f" ({len(chunks)}통 분할)" if len(chunks) > 1 else ""))
    return ok


def fail(message):
    """설정 오류 등으로 더 진행할 수 없을 때: 로그 + 텔레그램 알림 + 종료."""
    print(message)
    send_telegram(f"🚨 <b>DIA 수집 중단</b>\n<code>{html_lib.escape(message)}</code>")
    sys.exit(1)


def check_thresholds(metrics, thresholds=None):
    """metrics(dict)를 임계값 목록과 비교해 걸린 조건 목록을 돌려준다. 값이 None인 필드는 건너뛴다."""
    if thresholds is None:
        thresholds = THRESHOLDS
    hits = []
    for field, op, limit, desc in thresholds:
        val = metrics.get(field)
        if val is None:
            continue  # 본문에서 값을 못 찾은 필드 — 가짜 0으로 오탐하지 않음
        if op == '>=' and val >= limit:
            hits.append((desc, field.upper(), val))
        elif op == '<=' and val <= limit:
            hits.append((desc, field.upper(), val))
    return hits


def print_chat_ids():
    """TG_BOT_TOKEN으로 getUpdates를 조회해 최근 대화의 chat_id를 출력한다 (--chat-id).

    봇과의 대화창을 열어 아무 메시지나 한 번 보낸 뒤 실행하면 여기에 chat_id가 뜬다.
    """
    token = (os.environ.get('TG_BOT_TOKEN') or '').strip()
    if not token:
        print("❌ TG_BOT_TOKEN이 없습니다. .env에 봇 토큰을 넣고 `set -a && source .env && set +a` 후 다시 실행하세요.")
        sys.exit(1)
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates", timeout=15) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        print(f"❌ getUpdates 실패(HTTP {e.code}) — 봇 토큰이 맞는지 확인하세요.")
        sys.exit(1)
    except Exception as e:
        print(f"❌ getUpdates 실패: {e}")
        sys.exit(1)
    if not data.get('ok'):
        print(f"❌ 텔레그램 응답 오류: {data}")
        sys.exit(1)
    chats = {}
    for upd in data.get('result', []):
        msg = upd.get('message') or upd.get('channel_post') or {}
        chat = msg.get('chat') or {}
        if 'id' in chat:
            chats[chat['id']] = chat.get('title') or chat.get('username') or chat.get('first_name') or ''
    if not chats:
        print("ℹ️ 최근 업데이트가 없습니다. 봇 대화창에서 아무 메시지나 한 번 보낸 뒤 다시 실행하세요.")
        print("   (그룹으로 받으려면 봇을 그룹에 추가하고 그 그룹에 메시지를 보내세요.)")
        return
    print("✅ 발견된 chat_id (아래 값을 .env의 TG_CHAT_ID에 넣으세요):")
    for cid, name in chats.items():
        print(f"   TG_CHAT_ID={cid}    ← {name}")


def send_test_message():
    """실제 일일 요약과 같은 형식의 샘플 메시지를 보낸다 (--test-telegram)."""
    sample = "\n".join([
        "📊 <b>DIA 일일 수집</b> (테스트)",
        "수집 8건 · 이상 1건 · 오프라인 0건",
        "\n⚠️ <b>이상 감지</b>",
        "• [리더스검진센터] 2130C43 — CD(처리수 전도도) 0.1 uS/cm 이상 (CD=0.12)",
        "\n🔌 <b>오프라인 (오늘 heartbeat 없음)</b>",
        "• [예시거래처] TEST-0000",
        "\n<i>dia.py --test-telegram 테스트 메시지입니다.</i>",
    ])
    return send_telegram(sample)


# ─── 순수 함수 (tests.py에서 검증) ───
def extract_value(pattern, body):
    """본문에서 수치 하나를 추출. 못 찾거나 숫자로 해석 불가면 None (값 0과 '못 찾음'을 구분).

    '210:21'(시:분) 형식은 소수 시간(210.35)으로 환산한다.
    """
    match = re.search(pattern, body, re.IGNORECASE)
    if not match:
        return None
    raw = match.group(1)
    if ':' in raw:  # 시:분 카운터 → 소수 시간
        hours, _, minutes = raw.partition(':')
        try:
            return round(int(hours) + int(minutes) / 60, 4)
        except ValueError:
            return None
    val = raw.replace(',', '.')  # 장비 메일의 콤마는 소수점 표기 (0,03 -> 0.03)
    if val.startswith('.'):
        val = '0' + val
    try:
        return float(val)
    except ValueError:
        return None  # '1,234.56'처럼 규약이 섞인 값은 조용히 틀리게 적느니 건너뛴다


def parse_fields(body):
    """본문에서 수치 필드를 한 번에 추출."""
    return {name: extract_value(pattern, body) for name, pattern in FIELDS.items()}


def extract_raw(pattern, body):
    """본문에서 매치 그룹을 원문 문자열 그대로 반환(환산·형변환 없음). 못 찾으면 None."""
    m = re.search(pattern, body, re.IGNORECASE)
    return m.group(1).strip() if m else None


def parse_name_from_body(body, serial):
    """본문 첫 머리글에서 거래처명(영문)을 뽑는다. 못 찾으면 None.

    머리글은 두 형태가 있다: 'NAME | 날짜 - n' 또는 'NAME_SERIAL | 날짜 - n'.
    파이프(|) 앞을 이름으로 보고, 끝에 '_시리얼'이 붙어 있으면 떼어낸다.
    거래처명은 메일이 스스로 담은 값만 쓴다(장비설정 조회 없음).
    """
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        if '|' not in line:            # 첫 머리글이 파이프 형식이 아니면 이름 없음
            return None
        name = line.split('|', 1)[0].strip()
        if serial and name.endswith('_' + serial):
            name = name[: -(len(serial) + 1)].strip()
        return name or None
    return None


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


def dedup_key(msg_id, subject, mail_dt):
    """중복 방지 키. Message-ID가 없는 메일은 시리얼+수신시각으로 결정적인 합성 키를 만든다.

    장비 펌웨어의 자체 SMTP는 Message-ID를 생략하기도 하는데, 그런 메일이 키 없이 통과하면
    48시간 창 안에서 매 실행마다 중복 기록되고 재실행 시 가짜 계수기 리셋까지 만든다.
    """
    msg_id = (msg_id or '').strip()
    if msg_id:
        return msg_id
    return f"<synthetic:{parse_serial(subject) or 'UNKNOWN'}:{mail_dt.strftime('%Y%m%d%H%M%S')}>"


def parse_sheet_date(cell):
    """시트 날짜 표시값('2026-07-15', '2026. 7. 15' 등)을 date로. 실패하면 None."""
    nums = re.findall(r'\d+', str(cell) if cell is not None else '')
    if len(nums) < 3:
        return None
    try:
        return datetime.date(int(nums[0]), int(nums[1]), int(nums[2]))
    except ValueError:
        return None


def html_to_text(raw):
    """HTML 본문에서 태그를 걷어내 라벨-값 사이에 태그가 끼어도 수치를 찾을 수 있게 한다."""
    return html_lib.unescape(re.sub(r'<[^>]+>', ' ', raw))


def get_body(msg):
    """메일 본문 추출. 내용 있는 text/plain 우선, 없으면 text/html을 텍스트로 변환. 첨부는 제외."""
    if msg.is_multipart():
        html_body = ''
        for part in msg.walk():
            if part.get_content_disposition() == 'attachment':
                continue  # 첨부파일(로그 등)이 본문으로 오인되지 않게
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            if ctype == 'text/plain':
                text = payload.decode(errors='ignore')
                if text.strip():
                    return text  # 빈 plain 파트는 지나쳐야 HTML 폴백이 살아난다
            elif ctype == 'text/html' and not html_body:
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
    """장비설정의 장비스펙 셀 해석. 유효한 양수면 float, 비었거나 해석 불가·0이하면 None(미설정).

    미설정(None)이면 사용량을 계산하지 않고 원시값만 기록한다. 자동 등록된 빈 스펙 행이 추측값으로
    잘못된 사용량을 남기지 않도록, 담당자가 실제 스펙을 채운 다음 실행부터 계산이 시작된다.
    """
    s = re.sub(r'[^0-9.]', '', str(cell).replace(',', '.'))
    if not s:
        return None
    try:
        val = float(s)
    except ValueError:
        print(f"⚠️ 시리얼 {serial}의 장비스펙 값 {cell!r}을 해석하지 못했습니다 — 스펙을 채운 다음 실행부터 사용량이 계산됩니다.")
        return None
    return val if val > 0 else None


# 장비설정 탭의 거래처명 컬럼. 한글 컬럼을 우선 쓰고, 비었으면 영문으로 폴백.
NAME_COL_KR = '거래처명 (한글)'
NAME_COL_EN = '거래처명'


def pick_name(record):
    """장비설정 한 행에서 거래처명을 고른다: 한글 우선 → 영문 → '미등록'."""
    return (str(record.get(NAME_COL_KR, '')).strip()
            or str(record.get(NAME_COL_EN, '')).strip()
            or '미등록')


def build_spec_map(records):
    """장비설정 레코드로 시리얼 → {spec, name} 사전을 만든다.

    같은 시리얼번호가 여러 행에 있으면 '첫 행'만 쓰고 뒤 행은 무시한다.
    """
    spec_map = {}
    for d in records:
        sn = str(d.get('시리얼번호', '')).strip()
        if sn and sn not in spec_map:  # 첫 행 우선
            spec_map[sn] = {'spec': parse_spec(d.get('장비스펙', ''), sn), 'name': pick_name(d)}
    return spec_map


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


def parse_cli(argv):
    """실행 인자에서 (mode, since)를 뽑는다. 무효 since 형식은 ValueError로 즉시 실패.

    mode : '--init'이 있으면 'init', 없으면 'cron'.
    since: '--since YYYY-MM-DD'의 날짜(datetime.date). 없으면 None.
    타이핑 실수(무효 날짜)가 조용히 메일함 전체 스캔으로 번지지 않게 fail-fast 한다.
    """
    mode = 'init' if '--init' in argv else 'cron'
    since = None
    if '--since' in argv:
        i = argv.index('--since')
        if i + 1 >= len(argv):
            raise ValueError("--since 뒤에 날짜(YYYY-MM-DD)가 필요합니다.")
        raw = argv[i + 1]
        try:
            since = datetime.date.fromisoformat(raw)
        except ValueError:
            raise ValueError(f"--since 값 {raw!r}이(가) YYYY-MM-DD 형식이 아닙니다.")
    return mode, since


def resolve_window(mode, since, now):
    """수집 창을 결정해 (IMAP 검색 기준, per-mail cutoff)를 돌려준다.

    - cron       : 최근 WINDOW_HOURS 창. cutoff = now − WINDOW_HOURS, 검색은 (cutoff−1일) SINCE.
    - init+since : 그 날 00:00(KST)부터. 검색은 (since−1일) SINCE.
    - init 전체  : cutoff 없음(모든 메일 통과), 검색은 ALL.
    IMAP SINCE는 날짜 단위라 하루 여유를 두고, 정밀 컷은 호출부의 cutoff 비교가 담당한다.
    cutoff가 None이면 호출부는 시각 필터를 걸지 않는다.
    """
    if mode == 'init' and since is None:
        return 'ALL', None
    if mode == 'init':
        cutoff = datetime.datetime.combine(since, datetime.time.min, tzinfo=KST)
        search_date = (since - datetime.timedelta(days=1)).strftime('%d-%b-%Y')
        return f'(SINCE {search_date})', cutoff
    cutoff = now - datetime.timedelta(hours=WINDOW_HOURS)
    search_date = (cutoff - datetime.timedelta(days=1)).strftime('%d-%b-%Y')
    return f'(SINCE {search_date})', cutoff


def build_init_notice(now, count, window_desc=None, partial=False):
    """init 백필 종료 통지 텍스트 한 통. (이상·오프라인 라인 없음 — 대량 백필의 4096자 폭주 방지)

    partial=True(중간 연결 오류 등 부분 실패)면 '완료' 대신 '중단' 통지를 낸다 —
    미완성 백필이 완료로 오인되어 운영자가 재실행을 놓치지 않게.
    """
    rng = f" (범위: {window_desc})" if window_desc else ""
    if partial:
        return "\n".join([
            f"⚠️ <b>DIA init 백필 중단</b> ({now.strftime('%Y-%m-%d')})",
            f"{count}건 적재 · 일부 메일을 기록하지 못함 — 로그 확인, 일시적 원인이면 재실행 시 채워집니다{rng}",
        ])
    return "\n".join([
        f"🗄️ <b>DIA init 백필 완료</b> ({now.strftime('%Y-%m-%d')})",
        f"신규 적재 {count}건{rng}",
    ])


def build_offline_message(offline_devices, date=''):
    """오프라인 장비를 '거래처명 시리얼' 한 줄씩 담은 통합 메시지(문자열 1개)를 만든다.

    자르지 않는다 — 4096자를 넘으면 send_telegram이 telegram_chunks로 여러 통에 나눠 보낸다.
    offline_devices: (거래처명, 시리얼) 튜플 리스트.
    """
    n = len(offline_devices)
    header = f"🔌 <b>오프라인 (오늘 heartbeat 없음)</b> ({date}) · {n}대"
    body_lines = [f"{html_lib.escape(str(name))} {html_lib.escape(str(serial))}"
                  for name, serial in offline_devices]
    return header + "\n" + "\n".join(body_lines) if body_lines else header


def build_alert_messages(alert_groups, offline_devices=None, now=None, offline_skip=None, thresholds=None):
    """cron 알림을 '임계값 종류별 개별 메시지' 리스트로 만든다. 걸린 것만 담고, 없으면 빈 리스트.

    임계값 8종 중 걸린 종류마다 1통씩(THRESHOLDS 순서 유지) — '3개 걸리면 3통'.
    오프라인은 `거래처명 시리얼`을 모은 통합 메시지(있고 offline_skip이 아닐 때). 임계값·오프라인 어느
    메시지든 4096자를 넘으면 send_telegram이 telegram_chunks로 줄 단위로 나눠 여러 통에 보낸다(자르지 않음).

    - alert_groups: {임계값 설명(desc) → 장비 라인 리스트}. 라인은 이미 HTML 이스케이프됨.
    - offline_devices: (거래처명, 시리얼) 튜플 리스트.
    """
    if thresholds is None:
        thresholds = THRESHOLDS
    alert_groups = alert_groups or {}
    date = now.strftime('%Y-%m-%d') if now else ''
    msgs = []
    emitted = set()
    for _field, _op, _limit, desc in thresholds:
        if desc in emitted:
            continue  # 같은 설명을 쓰는 임계값이 여럿이어도 한 통으로
        emitted.add(desc)
        lines = alert_groups.get(desc)
        if lines:
            msgs.append(f"⚠️ <b>{html_lib.escape(desc)}</b> ({date}) · {len(lines)}대\n"
                        + "\n".join(lines))
    if offline_devices and not offline_skip:
        msgs.append(build_offline_message(offline_devices, date))
    return msgs


def equipment_rows_to_add(existing_serials, this_run_serials, spec_map_keys, name_map, header):
    """장비설정에 없는(=RawData에는 있는) 시리얼의 새 행 목록을 만든다. (reconciliation)

    existing_serials: 기존 RawData 행의 시리얼(직전 실행까지 적재분).
    this_run_serials: 이번 실행이 처리한 시리얼.
    spec_map_keys   : 이미 장비설정에 있는 시리얼(집합).
    name_map        : 시리얼 → 거래처명(영문). 없거나 '미등록'이면 빈칸으로 정규화.
    header          : 장비설정 헤더 행(열 이름 목록). 이 순서에 맞춰 행을 만든다.

    두 원천을 합쳐 spec_map에 없는 것을 도출한다. existing_serials 쪽만으로도 행이 나오므로,
    직전 실행의 장비설정 추가가 실패했어도 다음 실행이 기존 RawData에서 복구한다(자가복구·멱등).
    채우는 열은 시리얼번호 + 거래처명(영문)뿐이고, 장비스펙·거래처명(한글)은 담당자가 채우도록 빈칸으로 둔다.
    """
    registered = set(spec_map_keys)
    rows = []
    seen = set()
    for raw in list(existing_serials) + list(this_run_serials):
        serial = str(raw).strip()
        if not serial or serial == 'UNKNOWN' or serial in registered or serial in seen:
            continue
        seen.add(serial)
        name = str(name_map.get(serial) or '').strip()
        if name == '미등록':
            name = ''
        row = []
        for col in header:
            if col == '시리얼번호':
                row.append(serial)
            elif col == NAME_COL_EN:  # '거래처명'(영문). '거래처명 (한글)'과 정확히 구분된다.
                row.append(name)
            else:
                row.append('')  # 장비스펙·거래처명(한글) 등은 담당자가 직접 입력
        rows.append(row)
    return rows


def raw_header_matches(header):
    """RawData 시트 첫 행(헤더)이 코드의 COLUMNS와 정확히 일치하는지.

    스키마가 어긋난 시트(예: 구 21열)에 24열 행을 append 하면 열이 밀려 데이터가 오염되므로,
    실행 전에 이 검사로 막고 마이그레이션을 요구한다.
    """
    return [str(c).strip() for c in header] == COLUMNS


def run_incomplete(fetch_error, header_errors, body_errors):
    """이번 실행이 불완전한가 — 연결 오류이거나 헤더/본문 처리 중 스킵된 메일이 있으면 True.

    init 백필은 불완전하면 '완료'가 아니라 '중단'을 알리고 실패로 종료해 운영자 재실행을 유도한다.
    """
    return fetch_error is not None or bool(header_errors) or bool(body_errors)


def unrecordable(body, mb):
    """이 메일을 기록할 수 없는가 — 본문이 비었거나 MB 값이 없으면 True.

    MB를 못 찾은 메일을 0.0으로 기록하면 다음 사용량 계산까지 오염되므로 기록하지 않고 건너뛴다.
    이런 스킵도 init에서는 '불완전'으로 세어(run_incomplete), 백필이 완료로 오인되지 않게 한다.
    """
    return not str(body).strip() or mb is None


# ─── 환경/인증 ───
if gspread is not None:
    class LimitedBackOffHTTPClient(gspread.BackOffHTTPClient):
        """재시도 횟수에 상한을 둔 백오프 클라이언트.

        gspread의 BackOffHTTPClient는 종료 조건 결함(wait이 항상 상한 이하)으로 지속 장애 시
        무한 재시도한다. 상한을 넘으면 백오프 없이 한 번만 더 시도해 오류를 그대로 드러내어
        잡이 조용히 매달리는 대신 실패 알림 경로가 동작하게 한다. (6회 재시도 ≈ 누적 2분 대기)
        """
        _MAX_RETRIES = 6

        def request(self, *args, **kwargs):
            if self._NR_BACKOFF > self._MAX_RETRIES:
                self._NR_BACKOFF = 0
                return super(gspread.BackOffHTTPClient, self).request(*args, **kwargs)
            return super().request(*args, **kwargs)


def require_env(*names):
    missing = [n for n in names if not (os.environ.get(n) or '').strip()]
    if missing:
        fail("❌ GitHub Secrets에 다음 값이 비어 있습니다: " + ", ".join(missing)
             + " — 저장소 Settings → Secrets에서 등록했는지 확인하세요.")


def get_gspread_client():
    if gspread is None:
        fail("❌ gspread가 설치돼 있지 않습니다. `pip install -r requirements.txt`로 설치하세요.")
    path = 'credentials.json'
    if not os.path.exists(path):
        fail("❌ credentials.json 파일이 없습니다. GCP_JSON 비밀값이 등록됐는지 확인하세요.")
    try:
        with open(path) as f:
            json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        fail("❌ GCP_JSON 비밀값이 비어 있거나 잘못 붙여넣어졌습니다. 열쇠 파일 내용을 처음 {부터 마지막 }까지 통째로 다시 붙여넣으세요.")
    # 구글 API가 일시적으로 실패(429/5xx)해도 자동 재시도 (상한 있음 — 위 클래스 참조)
    return gspread.service_account(filename=path, http_client=LimitedBackOffHTTPClient)


def open_doc(gc):
    try:
        return gc.open_by_key(os.environ['SHEET_ID'].strip())
    except gspread.exceptions.SpreadsheetNotFound:
        fail("❌ SHEET_ID로 시트를 찾을 수 없습니다. 시트 주소의 /d/와 /edit 사이 문자열을 다시 복사하세요.")
    except PermissionError:
        fail("❌ 시트에 접근할 권한이 없습니다. 서비스 계정(로봇 이메일)을 시트에 '편집자'로 공유했는지 확인하세요.")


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
        fail(
            "❌ 네이버 IMAP 로그인 실패. 다음을 확인하세요:\n"
            "  1) 네이버 메일 > 환경설정 > POP3/IMAP 설정에서 IMAP/SMTP '사용' 상태인지\n"
            "  2) 일반 비밀번호가 아니라 '애플리케이션 비밀번호'를 NAVER_PW에 넣었는지 (2단계 인증 필수)\n"
            "  3) NAVER_ID가 도메인 없는 아이디인지 (예: hong@naver.com이 아니라 hong)\n"
            f"  원본 오류: {e}"
        )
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
def process_emails(mode='cron', since=None):
    # mode: 'cron'(일상 수집) 또는 'init'(백필). since: init의 시작일(date) 또는 None(전체).
    # --- 시트 연결 및 장비스펙 로드 ---
    gc = get_gspread_client()
    doc = open_doc(gc)
    try:
        spec_sheet = doc.worksheet('장비설정')
        raw_sheet = doc.worksheet(RAW_SHEET_TAB)
    except gspread.exceptions.WorksheetNotFound as e:
        fail(f"❌ 시트에서 탭을 찾지 못했습니다: {e}. 탭 이름이 '장비설정', '{RAW_SHEET_TAB}'인지 확인하세요.")

    spec_map = build_spec_map(spec_sheet.get_all_records())

    existing_rows = raw_sheet.get_all_values()
    if not any(existing_rows):  # gspread는 빈 시트에서 [[]]를 돌려주므로 not existing_rows로는 못 잡는다
        raw_sheet.append_row(COLUMNS, value_input_option='RAW')
    elif not raw_header_matches(existing_rows[0]):
        # 헤더가 코드의 열 정의와 다른 시트에 append 하면 열이 밀려 데이터가 오염된다 — 마이그레이션을 요구하고 멈춘다.
        fail("❌ RawData 시트 헤더가 코드의 열 정의(24열)와 다릅니다 — 마이그레이션이 필요합니다.\n"
             "   MCDP를 MB 뒤, CD2를 CD 뒤 위치에 열을 삽입하고 펌웨어를 맨 끝에 추가해 헤더를 맞춘 뒤 다시 실행하세요.\n"
             f"   기대 헤더: {COLUMNS}")

    # 기존 행에서 (1) 이미 기록한 메일의 중복 방지 키, (2) 장비별 최신 (날짜, MB),
    # (3) MessageID 없던 구버전 행의 (날짜, 시리얼) — 업그레이드 직후 이틀치 중복 방지 — 을 한 번에 수집
    seen_ids = set()
    last_mb_map = {}   # serial -> (기록 날짜, MB). 날짜는 지연 도착한 과거 메일의 가짜 리셋 방지용.
    legacy_pairs = set()
    existing_serials = []   # 장비설정 reconciliation용: 기존 RawData에 있는 시리얼(헤더 제외)
    name_map = {}           # 시리얼 → 거래처명(영문). 기존 RawData 이름을 담고, 이번 실행 이름이 우선 덮어쓴다.
    for row in existing_rows:
        if len(row) <= COL_MB:
            continue
        row_date = parse_sheet_date(row[0])
        serial = str(row[COL_SERIAL]).strip()
        msgid = str(row[COL_MSGID]).strip() if len(row) > COL_MSGID else ''
        if msgid:
            seen_ids.add(msgid)
        elif row_date and serial:
            legacy_pairs.add((row_date, serial))
        if row_date is not None and serial and serial != 'UNKNOWN':
            existing_serials.append(serial)   # 헤더 행은 row_date=None이라 자동 제외
            nm = str(row[COL_NAME]).strip() if len(row) > COL_NAME else ''
            if nm and nm != '미등록':
                name_map.setdefault(serial, nm)   # 기존 RawData 이름(recovery 케이스의 이름 출처)
        if serial and serial != 'UNKNOWN' and row_date:
            try:
                mb = float(str(row[COL_MB]).replace(',', ''))  # 시트 표시값의 콤마는 천단위 구분
            except ValueError:
                continue  # 헤더 행, 빈 칸 등
            if mb > 0:
                prev = last_mb_map.get(serial)
                if prev is None or row_date >= prev[0]:  # 같은 날짜면 나중 행 우선
                    last_mb_map[serial] = (row_date, mb)

    # --- 메일 서버 접속 (네이버) ---
    mail = imap_login()
    mail.select('inbox')

    now = datetime.datetime.now(KST)
    # 수집 창은 모드에 따라 결정된다(cron=최근 WINDOW_HOURS / init+since=그 날부터 / init 전체=모든 메일).
    # IMAP SINCE는 날짜 단위 필터라 정밀 필터는 아래 mail_dt 비교(cutoff)가 담당. cutoff=None이면 시각 필터 없음.
    search_criteria, cutoff_time = resolve_window(mode, since, now)
    _, data = mail.search(None, search_criteria)

    if cutoff_time is not None:
        print(f"🔎 {cutoff_time.strftime('%Y-%m-%d %H:%M')}(한국시간) 이후 heartbeat 메일 수집 중...")
    else:
        print("🔎 메일함 전체 heartbeat 수집 중 (init 전체 백필)...")

    # 1차: 헤더만 훑어서 대상 메일 선별 (BODY.PEEK: 다른 메일의 읽음 표시를 건드리지 않음)
    # 연결 수준 오류(abort/타임아웃)는 메일별 except가 삼키면 안 된다 — 남은 메일마다 60초씩
    # 타임아웃을 반복하며 잡이 매달리므로, 바깥에서 잡아 지금까지 수집분만이라도 기록한다.
    candidates = []
    seen_serials = set()   # 오늘(한국시간) heartbeat가 온 시리얼 — 오프라인 감지용
    all_final_data = []
    alert_groups = {}   # 임계값 설명(desc) → 걸린 장비 라인 리스트. cron 종류별 개별 메시지용.
    run_seen_ids = set()
    header_errors = 0
    body_errors = 0
    fetch_error = None

    try:
        msg_ids = data[0].split() if data[0] else []
        for m_id in msg_ids:
            try:
                _, hdr_data = mail.fetch(m_id, '(BODY.PEEK[HEADER.FIELDS (SUBJECT DATE MESSAGE-ID)])')
                hdr = email.message_from_bytes(hdr_data[0][1])
                subject = decode_subject(hdr.get('Subject'))
                if 'heartbeat' not in subject.lower():
                    continue
                mail_dt = parse_mail_dt(hdr.get('Date'))
                if mail_dt is None or (cutoff_time is not None and mail_dt < cutoff_time):
                    continue  # cutoff=None(init 전체)이면 시각 하한 없이 모든 heartbeat 통과
                serial = parse_serial(subject)
                if serial and mail_dt.date() == now.date():
                    seen_serials.add(serial)  # 중복 여부와 무관하게 '오늘 살아있음'은 기록
                msg_id = dedup_key(hdr.get('Message-ID'), subject, mail_dt)
                if msg_id in seen_ids:
                    continue  # 이미 시트에 있는 메일 — 수동 실행·재실행이 겹쳐도 중복 기록 없음
                if serial and (mail_dt.date(), serial) in legacy_pairs:
                    continue  # MessageID 열 도입 전에 기록된 메일 — 업그레이드 직후 재수집 방지
                candidates.append((mail_dt, m_id, subject, msg_id))
            except (imaplib.IMAP4.abort, OSError):
                raise  # 연결이 죽은 것 — 메일별 재시도는 무의미
            except Exception as e:
                header_errors += 1
                print(f"⚠️ 메일 헤더 처리 실패, 건너뜁니다: {e}")

        # 2차: 시간순으로 본문을 읽어 계산 (같은 장비 메일이 여러 통이어도 diff가 순서대로 이어지게)
        candidates.sort(key=lambda c: c[0])

        for mail_dt, m_id, subject, msg_id in candidates:
            try:
                if msg_id in run_seen_ids:
                    continue
                _, msg_data = mail.fetch(m_id, '(BODY.PEEK[])')
                msg = email.message_from_bytes(msg_data[0][1])
                body = get_body(msg)
                values = parse_fields(body)

                if unrecordable(body, values['MB']):
                    body_errors += 1  # 기록 못 한 메일도 스킵으로 집계 — init이 '완료'로 오인하지 않게
                    print(f"⚠️ 본문에서 MB 값을 찾지 못해 건너뜁니다 (제목: {subject})")
                    continue  # 0.0으로 잘못 기록하면 다음 날 사용량 계산까지 오염되므로 누락이 낫다

                serial = parse_serial(subject) or 'UNKNOWN'
                curr_mb = values['MB']
                device = spec_map.get(serial)
                spec = device['spec'] if device else None   # None이면 미등록이거나 장비스펙 미설정
                last = last_mb_map.get(serial)  # (날짜, MB) 또는 None
                name = parse_name_from_body(body, serial) or '미등록'  # 거래처명: 메일 본문에서만(영문)
                mcdp = extract_raw(MCDP_PATTERN, body)
                firmware = extract_raw(FW_PATTERN, body)

                if spec is None:
                    # 미등록이거나 장비스펙 미설정 → 사용량 계산 불가, 원시값만 기록(거래처명은 메일에서 파싱).
                    # 자동 등록된 빈 스펙 행이 추측값(옛 45)으로 잘못된 사용량을 남기지 않게 여기서 이연한다.
                    reason = "장비설정에 없는" if device is None else "장비스펙 미설정인"
                    print(f"⚠️ {reason} 시리얼: {serial} (제목: {subject}) — 사용량 없이 원시값만 기록합니다.")
                    diff_hours = actual_usage = pf_conv = theory = ''
                elif last and mail_dt.date() < last[0]:
                    # 시트에 더 최신 기록이 있는 과거 메일(지연 도착): diff가 가짜 리셋을 만들므로 원시값만.
                    print(f"⚠️ 시트에 더 최신 기록이 있는 과거 메일: {serial} ({mail_dt.strftime('%Y-%m-%d')}) — 원시값만 기록합니다.")
                    diff_hours = actual_usage = pf_conv = theory = ''
                else:
                    diff_hours, actual_usage, theory = compute_usage(
                        curr_mb, last[1] if last else None, values['WT'], spec)
                    pf_conv = round(values['PF'] / PF_DIVISOR, 4) if values['PF'] is not None else ''

                if serial != 'UNKNOWN' and curr_mb > 0 and (not last or mail_dt.date() >= last[0]):
                    last_mb_map[serial] = (mail_dt.date(), curr_mb)  # 같은 실행 안의 다음 메일도 올바른 직전값을 보게

                # 임계값 알림 판정 (cron 전용 — init 대량 백필은 과거 위반이 매 건 쌓여 폭주하므로 억제).
                # 임계값 종류(desc)별로 장비 라인을 모아 종류마다 개별 메시지로 보낸다('3개 걸리면 3통').
                if mode == 'cron':
                    metrics = {k.lower(): v for k, v in values.items()}
                    for desc, label, val in check_thresholds(metrics):
                        alert_groups.setdefault(desc, []).append(
                            f"• [{html_lib.escape(str(name))}] {html_lib.escape(serial)} ({label}={val})")

                def cell(v):
                    return v if v is not None else ''  # 못 찾은 값은 가짜 0 대신 빈칸으로

                all_final_data.append([
                    mail_dt.strftime('%Y-%m-%d'), mail_dt.strftime('%A'), name, serial,
                    cell(values['EVB']), cell(values['RO']), cell(values['HPP']), cell(values['PF']),
                    curr_mb, cell(mcdp), cell(values['FF']), cell(values['UV']), cell(values['TOT']),
                    cell(values['CO']), cell(values['CD']), cell(values['CD2']), cell(values['INT']), cell(values['WT']),
                    diff_hours, actual_usage, pf_conv, theory, msg_id, cell(firmware),
                ])
                run_seen_ids.add(msg_id)
            except (imaplib.IMAP4.abort, OSError):
                raise
            except Exception as e:
                body_errors += 1  # 스킵된 메일 — init은 이걸 '불완전'으로 보고 완료가 아니라 중단을 알린다
                print(f"⚠️ 메일 처리 실패, 건너뜁니다 (제목: {subject}): {e}")
    except (imaplib.IMAP4.abort, OSError) as e:
        fetch_error = e
        print(f"⚠️ 메일 서버 연결 오류 — 지금까지 수집한 것만 기록합니다: {e}")
    finally:
        try:
            mail.logout()  # 이미 죽은 연결이면 logout도 던지므로, 수집분을 지키기 위해 무시
        except Exception:
            pass

    if all_final_data:
        # RAW: 시리얼번호가 숫자여도 문자열 그대로 저장되어 다음 실행의 직전값 조회가 어긋나지 않음
        raw_sheet.append_rows(all_final_data, value_input_option='RAW')
        print(f"🚀 총 {len(all_final_data)}건 업데이트 완료!")
    else:
        print("📭 새로 기록할 메일이 없습니다.")

    # --- 장비설정 reconciliation: RawData 전체 시리얼(기존 ∪ 이번) 중 장비설정에 없는 것을 자동 등록 ---
    # RawData 전체에서 도출하므로, 이전 실행의 장비설정 추가가 실패했어도 다음 실행이 복구한다(자가복구·멱등).
    # cron·init 공통. 미등록 시리얼의 RawData 사용량은 여전히 원시값만(spec_map 미갱신 → 사용량 이연).
    for r in all_final_data:
        s = str(r[COL_SERIAL]).strip()
        nm = str(r[COL_NAME]).strip()
        if s and s != 'UNKNOWN' and nm and nm != '미등록':
            name_map[s] = nm   # 이번 실행 파싱 이름을 우선(기존 RawData 이름 위에 덮어씀)
    run_serials = [str(r[COL_SERIAL]).strip() for r in all_final_data]
    try:
        spec_header = spec_sheet.row_values(1)
        if spec_header:
            new_equip = equipment_rows_to_add(
                existing_serials, run_serials, set(spec_map.keys()), name_map, spec_header)
            if new_equip:
                spec_sheet.append_rows(new_equip, value_input_option='RAW')
                print(f"🆕 장비설정에 신규 시리얼 {len(new_equip)}건 등록(담당자가 스펙·한글명 입력).")
    except Exception as e:
        # 장비설정 등록 실패는 수집을 막지 않는다. RawData에 시리얼이 남아 다음 실행이 복구한다.
        print(f"⚠️ 장비설정 자동 등록 실패(수집에는 영향 없음, 다음 실행이 복구): {e}")

    # --- 오프라인 감지: 등록된 시리얼인데 오늘 heartbeat가 안 온 장비 ---
    # 아침 heartbeat(9시께)가 도착하기 전에 수동 실행하면 전 장비가 오프라인으로 오탐되므로
    # 9시 30분(한국시간) 이후 실행에서만, 그리고 메일 확인이 온전했던 실행에서만 판정한다.
    # init 백필은 과거 데이터라 '오늘' 기준 오프라인 판정이 맥락에 안 맞아 cron에서만 판정한다.
    offline_devices = []   # (거래처명, 시리얼) 튜플 — 오프라인 통합 메시지용
    offline_skip = None
    if mode == 'cron':
        if fetch_error is not None or header_errors:
            offline_skip = f"판정 생략(메일 확인 실패 {header_errors}건)" if fetch_error is None else "판정 생략(연결 오류)"
        elif now.timetz().replace(tzinfo=None) < datetime.time(9, 30):
            offline_skip = "판정 생략(9시 30분 이전 실행)"
        if offline_skip:
            print(f"ℹ️ 오프라인 감지: {offline_skip}")
        else:
            offline_serials = sorted(set(spec_map.keys()) - seen_serials)
            offline_devices = [(spec_map[s]['name'], s) for s in offline_serials]

    # --- 텔레그램 통지 전송 ---
    # init: 완료/중단 통지 한 통(이상·오프라인 억제). cron: 걸린 알람만 임계값 종류별 개별 메시지로.
    # 연결 오류든 헤더/본문 스킵이든 일부 메일을 놓쳤으면 init이 '백필 완료'로 오인되지 않게 '중단'을 보낸다.
    incomplete = run_incomplete(fetch_error, header_errors, body_errors)
    if mode == 'init':
        window_desc = '전체' if since is None else f'{since}~'
        send_telegram(build_init_notice(now, len(all_final_data), window_desc, partial=incomplete))
    else:  # cron: 걸린 알람(임계값 종류별 + 오프라인)만. 없으면 아무것도 안 보낸다(무음).
        messages = build_alert_messages(alert_groups, offline_devices, now, offline_skip)
        for msg in messages:
            send_telegram(msg)
        if not messages:
            print("🔕 걸린 알람이 없어 텔레그램을 보내지 않습니다.")

    record_last_run(doc, now)

    if fetch_error is not None:
        # 수집분은 기록했지만 일부 메일을 처리하지 못했다 — 실패로 표시해 알림 경로를 태운다.
        # 놓친 메일은 다음 실행의 48시간 창이 자동으로 메꾼다.
        print(f"❌ 연결 오류로 일부 메일을 처리하지 못했습니다: {fetch_error}")
        sys.exit(1)
    if mode == 'init' and incomplete:
        # init 백필은 '완료'를 주장하면 안 된다 — 스킵된 메일이 있으면 실패로 표시해 재실행을 유도한다.
        # (성공분은 이미 append 됐고, 재실행은 dedup으로 중복 없이 나머지를 채운다.)
        print(f"❌ init 백필 중 {header_errors + body_errors}건을 건너뛰어 불완전합니다 — 원인 확인 후 재실행하세요.")
        sys.exit(1)


# --- 실제 실행부 ---
if __name__ == '__main__':
    # 로컬 점검용 서브커맨드 (메일 수집 없이 텔레그램만 확인)
    if '--chat-id' in sys.argv:
        print_chat_ids()
        sys.exit(0)
    if '--test-telegram' in sys.argv:
        sys.exit(0 if send_test_message() else 1)

    try:
        run_mode, run_since = parse_cli(sys.argv[1:])
    except ValueError as e:
        fail(f"❌ 실행 인자 오류: {e}")

    require_env('NAVER_ID', 'NAVER_PW', 'SHEET_ID')
    try:
        process_emails(run_mode, run_since)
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
