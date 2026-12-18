# 카페 방송 공지 · 검증형 AI 보조 분석

기본 동작은 **기존 규칙 분석만 사용**합니다. AI 연동은 기본 비활성화되어 있으며, 기존 카페 알림·X 알림·중복 방지·배너/허브·데이터 저장은 외부 AI와 무관하게 동작합니다.

## 동작

1. 카페 공개 방송 공지가 도착하면 기존 규칙 분석 결과로 **원래 알림을 먼저 전송**하고 일정을 저장합니다.
2. 규칙 분석에서 공지의 날짜·휴방·스페이스 일부가 빠졌을 가능성이 있으며 아래 설정이 활성화된 경우에만 AI 분석을 별도 비동기 큐에 넣습니다.
3. 모델은 게시 시각(KST), 제목, 공개 본문을 읽고 JSON 스키마로 일정과 **원문에서 그대로 인용한 근거 문구**를 제안합니다.
4. 독립적인 코드가 원문 일치 여부, 날짜 표현, 방송/휴방/스페이스 동사, 시각 확정 여부, 기존 일정·출처 충돌을 확인합니다.
5. 검증된 **추가 일정만** 기존 일정 파일에 기록하고 기존 커뮤니티 허브 원본 메시지를 강제로 갱신합니다. **새 Discord 알림은 추가로 보내지 않습니다.**

원문에 `7시`라고만 적힌 경우 오전·오후를 확정하지 않습니다. 인증 오류·429·타임아웃·잘못된 JSON·내용 충돌은 AI 기능만 중단하며 일반 알림은 계속 동작합니다. Discord 갱신 실패는 기존 허브 재시도 기능이 처리합니다.

## 선택적 운영 설정

현재 지원 모델은 Groq의 `qwen/qwen3.8-27b`, 엔드포인트는 `https://api.groq.com/openai/v1/chat/completions`입니다. 운영 서버의 비공개 `.env`에 다음 값을 설정한 경우에만 AI 요청을 보냅니다.

```dotenv
NOTICE_AI_ENABLED=1
GROQ_API_KEY=<개인 API 키>
```

무료 서비스 이용 한도는 변동될 수 있으므로 운영 한도를 확인해야 합니다. 어비스봇은 자체적으로 하루 **최대 20회**, 동시 분석 **1회**, 대기 작업 **8개**, 연결 2초·응답 5초 제한을 적용합니다. API 실패를 무한 재시도하지 않으며 인증·권한·429 오류 뒤에는 1시간 동안 재요청하지 않습니다. 요청 횟수 관리는 `notice_ai_usage.json`에 해시와 날짜만 저장합니다.

**개인정보 및 비용:** 활성화하면 **공개 카페 게시글의 제목·본문·게시 시각만** 외부 Groq API에 전송됩니다. 디스코드 토큰, 로그인 정보, 카페 쿠키, 개인 비공개 메시지, 서버 내부 데이터는 전송하지 않습니다. 키를 GitHub 코드/로그에 넣지 마세요. 기본 비활성화를 유지하면 외부 전송과 AI 비용이 발생하지 않습니다.

## GitHub Secret으로 안전하게 활성화 (권장)

기존 어비스봇 자동 배포는 GitHub Actions에서 Ubuntu 서버에 SSH 접속할 수 있으므로, Groq 키를 채팅이나 코드에 적을 필요가 없습니다.

1. [어비스봇 Actions Secrets](https://github.com/114130lena/abyss-bot/settings/secrets/actions)에서 **New repository secret**을 선택합니다.
2. **Name:** `GROQ_API_KEY` / **Secret:** Groq 콘솔에서 발급받은 전체 API 키를 붙여넣고 저장합니다.
3. [운영 · 어비스봇 자동배포](https://github.com/114130lena/abyss-bot/actions/workflows/deploy.yml)에서 **Run workflow → main → Run workflow**를 실행합니다.
4. 배포 과정에서 API 키를 노출하지 않고 Groq 모델 목록 API로 인증을 확인한 후, Ubuntu 서버의 `.env`에 `NOTICE_AI_ENABLED=1`과 `GROQ_API_KEY`를 반영하고 봇을 재시작합니다.
5. 배포 로그의 `GROQ_AUTH_CHECK_OK`와 `GROQ_CONFIGURED`를 확인합니다. 실제 공지 AI 분석은 다음 모호한 공개 카페 방송 공지가 발생했을 때만 수행됩니다.

Secret이 등록되지 않은 경우 자동 배포는 `GROQ_SETUP skipped=secret_not_configured`로 기존 기능을 유지합니다. 키가 잘못된 경우에는 인증 단계에서 배포를 중단하고 키 자체는 출력하지 않습니다. 재배포해도 기존 Discord 알림·허브 메시지는 새로 생성하지 않습니다.

## 검증 및 장애 시

```bash
python -m unittest discover -s tests -p 'test_notice_ai.py' -v
```

주요 진단 로그: `NOTICE_AI_UNAVAILABLE`, `NOTICE_AI_NO_ADDITIONS`, `NOTICE_AI_HUB_SYNC`, `NOTICE_AI_HUB_SYNC_FAILED`. 모델 응답 원문과 API 키는 로그에 기록하지 않습니다. 기존 공지 재분석은 주기적으로 복구를 수행하며 유효한 추가 일정은 허브에 즉시 반영됩니다.

AI 사용 여부와 관계없이 일정 정정의 성공 기준은 **실제 기존 Discord 허브 메시지 반영 확인**입니다.
