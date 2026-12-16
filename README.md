# assetmaster-news — 에셋마스터 텔레그램 뉴스 자동 발송

RSS에서 새 기사 **제목 + 관련종목 + 원문 링크**만 골라 텔레그램 그룹
`■ 에셋마스터 돌고래차트 주식공부방 ■` (`@asset_master2`, chat id `-1002159660012`)에
자동 발송합니다. AI 요약은 하지 않습니다(사용량 0).

## 구성

- `scripts/news_bot.py` — 수집·중복 제거·전송
- `.github/workflows/news.yml` — 10분 간격 실행 + 수동 실행(workflow_dispatch)
- `state/seen.json` — 최근 발행 기록(중복 판정·재발송 방지용). 워크플로가 실행 후 자동 커밋합니다.

## RSS 피드

| 피드 | 섹션 |
|---|---|
| `https://www.yna.co.kr/rss/market.xml` | 연합뉴스 마켓+ (증권) |
| `https://www.asiae.co.kr/rss/stock.htm` | 아시아경제 증권 |
| `https://www.yna.co.kr/rss/economy.xml` | 연합뉴스 경제 |
| `https://www.mk.co.kr/rss/30100041/` | 매일경제 경제 |
| `https://rss.donga.com/economy.xml` | 동아일보 경제 |
| `https://www.chosun.com/arc/outboundfeeds/rss/category/economy/?outputType=xml` | 조선일보 경제 |

막힌 피드(사용하지 않음): 한국경제 `hankyung.com/feed/*`(403), 서울경제(sedaily, 404),
이데일리 `edaily.co.kr/rss/stock.xml`(302), 머니투데이 `mt_stock.xml`(410), 헤럴드경제(301).

## 발행 규칙

- **평일(월~금) 07:00~17:00 KST** 에만 발행. 주말·야간에는 아무 것도 올리지 않습니다(스크립트가 KST 기준으로 즉시 종료).
- 발행 시각 기준 **30분이 지난 기사는 건너뜁니다**(신선도).
- 한 실행에서 최대 **5건**(`MAX_MESSAGES_PER_RUN`), 여러 건이면 **1분 간격**으로 전송.
- 형식:
  ```
  제목 한 줄
  관련종목: 삼성전자, SK하이닉스
  https://원문링크
  ```
  제목에 회사명이 없으면 `관련종목` 줄은 생략합니다. 링크 미리보기 카드는 켜 둡니다.

## 중복 방지

1. **1차 기준 — 제목**: 제목에서 `[속보] [단독] [종합]` 같은 머리표, 공백·특수문자를 제거하고
   회사명 표기(삼전→삼성전자, LG엔솔→LG에너지솔루션 등)를 통일한 뒤, **최근 24시간 발행분**과
   유사도를 비교합니다. `0.8` 이상이면 같은 기사로 보고 건너뜁니다. 제목이 사실상 같으면 링크가 달라도 올리지 않습니다.
2. **보조 — 링크 해시**: 같은 링크는 다시 올리지 않습니다.
3. 같은 실행 안에서 여러 피드가 같은 기사를 물어온 경우도 제목 유사도로 걸러냅니다.

최근 500건을 `state/seen.json`에 보관합니다.

## 수동 실행

GitHub → Actions → `news` → **Run workflow** (한 번 누르면 최대 5건 발송).

```bash
gh workflow run news.yml --repo jaejuniya-cell/Public
gh run list --repo jaejuniya-cell/Public --limit 3
gh run view <run_id> --repo jaejuniya-cell/Public --log
```

실제 전송 없이 로그만 보려면 로컬에서 `DRY_RUN=1 python3 scripts/news_bot.py`.

> 참고: `.github/workflows/news.yml`은 저장소 소유자 계정으로 웹에서 만들어졌고,
> 이 자동화 도구의 GitHub 연결에는 workflow 파일 쓰기 권한이 없어 스크립트로는 수정할 수 없습니다.
> 워크플로 자체(cron 주기, 실행 조건)를 바꾸려면 GitHub 웹에서 그 파일을 직접 고쳐 주세요.
> 피드 목록·발행 창·건수 제한 같은 동작은 `scripts/news_bot.py`와 `state/`로 관리되므로 그대로 커밋하면 됩니다.

## 토큰 로테이션(간단히)

1. 텔레그램 `@BotFather` → `/mybots` → `@asset_master_bot` → **API Token** → **Revoke current token**
2. 새 토큰을 저장소 시크릿에 교체: `gh secret set TELEGRAM_BOT_TOKEN --repo jaejuniya-cell/Public` (또는 저장소 Settings → Secrets and variables → Actions에서 Update)
   (볼트의 named secret `TELEGRAM_BOT_TOKEN`도 같은 값으로 갱신)
3. Actions에서 수동 실행해 1건 발송되는지 확인

토큰은 저장소 시크릿으로만 쓰고 코드·파일·로그에 남기지 않습니다.
