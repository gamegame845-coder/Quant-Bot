# Student Quantbot

코인과 주식/ETF를 모두 연습해볼 수 있는 안전 우선 자동 매매 스타터입니다.  
목표는 바로 실거래로 돈을 거는 봇이 아니라, **가격 자료 가져오기 -> 매매 방법 판단 -> 과거 데이터로 시험 -> 돈 지키기 설정 -> 모의 주문 -> 제한적 실거래 연결부**까지 이어지는 연습 플랫폼입니다.

> 투자 조언이 아닙니다. 실거래 전에는 반드시 모의 주문, 소액 검증, 세금/규정/거래소 약관 확인이 필요합니다.

## 포함된 것

- 코인/주식/ETF 공통 OHLCV 데이터 모델
- 표준 라이브러리만으로 실행되는 백테스터
- `ccxt`, `yfinance`, `pandas`, `numpy` 선택 의존성 설계
- 거래 비용, 주문 가격 여유, 손실/이익 기준, 투자 비율 제한, 긴급 정지
- 코인용 CCXT 데이터/브로커 어댑터
- 주식/ETF용 Yahoo Finance 데이터 어댑터
- Interactive Brokers 실거래 스캐폴드
- 전체 시장 유니버스 동기화 뼈대
- 가격 검증, 기업 이벤트/액면분할 보정, 배당 이벤트 처리
- 팩터 모델, 기본 ML 예측 전략, 파라미터 탐색, 워크포워드 테스트
- 평균-분산, 리스크 패리티, CVaR 포트폴리오 최적화
- TWAP/VWAP, 거래량 제한, 호가창 기반 지정가 후보, 주문 상태 관리
- SQLite 저장, 텔레그램/디스코드/이메일 알림, 환율/세금/계좌 원장
- CLI, TOML 설정, JSON/CSV/HTML 리포트
- `unittest` 기반 테스트

## 매매 방법 목록

흐름을 따라가는 방법:

- `buy_and_hold`: 사서 기다리기
- `sma_crossover`: 흐름 좋아지면 사기
- `ema_crossover`: 빠른 흐름 따라가기
- `macd_trend`: 상승 신호 따라가기
- `donchian_breakout`: 새 고점 돌파 따라가기
- `volatility_breakout`: 크게 움직이면 따라가기
- `trend_following`: 큰 상승 흐름만 타기
- `momentum_rotation`: 요즘 강한 종목 고르기
- `vol_scaled_momentum`: 강한 종목, 위험하면 줄이기
- `factor_blend`: 여러 점수로 좋은 종목 고르기
- `ml_forecast`: 가격 특징으로 다음 흐름 예측하기

되돌림을 노리는 방법:

- `rsi_mean_reversion`: 많이 빠졌을 때 사기
- `bollinger_mean_reversion`: 평소보다 싸지면 사기
- `zscore_mean_reversion`: 평균에서 멀어지면 되돌림 노리기
- `pairs_trading`: 서로 닮은 두 종목 차이 노리기
- `grid_trading`: 가격 구간마다 나눠 사팔기

돈을 나눠 담는 방법:

- `equal_weight_rebalance`: 똑같이 나눠 담기
- `inverse_volatility`: 덜 흔들리는 종목 더 담기
- `composite`: 여러 방법 섞기

## 대학생 기준 돈 지키기 기본값

기본값은 `RiskConfig.student_default()`에 있습니다.

- 실거래 기본 비활성화
- 가격 하락에 거는 방식/레버리지 기본 금지
- 종목당 최대 25%
- 전체 투자 비율 최대 80%
- 현금 최소 20%
- 하루 손실 -2%에서 긴급 정지
- 최고점 대비 -10%에서 긴급 정지
- 5% 손실이면 멈춤
- 15% 이익이면 챙김
- 많이 흔들리면 살 비율 축소

초기 돈이 작을수록 수익률보다 오래 살아남기와 기록이 중요합니다.

## 실행

설치 없이 현재 저장소에서 실행:

```powershell
python dashboard.py
$env:PYTHONPATH="src"
python -m quantbot list-strategies
python -m quantbot web
python -m quantbot backtest --source synthetic --symbols BTC/USDT ETH/USDT --strategy sma_crossover --capital 1000
python -m quantbot run-config configs/backtest_crypto.toml --out reports/crypto_momentum
python -m quantbot run-config configs/backtest_etf.toml --out reports/etf_inverse_vol
python -m quantbot paper-plan configs/paper_crypto.toml
```

웹 대시보드는 기본적으로 `http://127.0.0.1:8765`에서 열립니다.

대시보드에서 할 수 있는 일:

- 초보 모드로 추천값 적용
- 한 가지 매매 방법을 과거 데이터로 시험
- 여러 매매 방법을 한 번에 비교
- 추천 점수, 번 돈 비율, 가장 많이 빠진 때, 주문 횟수 확인
- 모의 주문 계산
- 실제 돈 없이 자동 연습 실행
- JSON/CSV/HTML 저장 기록 생성

처음 쓰는 순서:

1. `추천값 적용`
2. `추천 방법 비교`
3. 방법 비교 표에서 `추천 점수`, `번 돈 비율`, `가장 많이 빠진 때` 확인
4. 마음에 드는 방법을 `한 방법 결과`에서 실행
5. 실거래 전에는 `모의 주문 계산`
6. 자동으로 반복 판단하는 흐름은 `자동 연습` 탭에서 `지금 확인` 또는 `자동 연습 시작`

자동 연습 v1은 실거래를 하지 않습니다. 후보 종목에 관심 점수를 매기고, 살 비율을 정한 뒤 모의 주문 기록에만 남깁니다.

선택 의존성 설치 후 실제 시장 데이터 사용:

```powershell
pip install -e ".[market,report]"
$env:PYTHONPATH="src"
python -m quantbot backtest --source yahoo --symbols SPY QQQ TLT --strategy inverse_volatility
python -m quantbot backtest --source ccxt --symbols BTC/USDT ETH/USDT --strategy momentum_rotation
```

## CSV 데이터 형식

```csv
timestamp,symbol,open,high,low,close,volume
2024-01-01,BTC/USDT,42000,43000,41000,42500,1000
```

실행:

```powershell
$env:PYTHONPATH="src"
python -m quantbot backtest --source csv --csv-path data/prices.csv --symbols BTC/USDT --strategy rsi_mean_reversion
```

## 실거래 안전장치

실거래는 기본적으로 막혀 있습니다.

1. 과거 데이터 시험에서 매매 방법/거래 비용/주문 가격 여유 확인
2. 모의 주문으로 주문 개수와 기록 확인
3. 거래소 테스트넷 또는 IBKR paper account 확인
4. 환경변수 `TRADING_LIVE_ENABLED=true`
5. 코드에서 `RiskConfig.live_trading_enabled=True`
6. 아주 작은 금액으로 시작

이 프로젝트의 CCXT 브로커도 `dry_run=True`가 기본입니다.

## 실전 연동 환경변수

필요한 기능만 골라 환경변수를 넣으면 됩니다. 값이 없으면 안전한 모의/로컬 모드로 동작합니다.

- `QUANTBOT_UNIVERSE_SYMBOLS`: 쉼표로 구분한 직접 종목 목록
- `QUANTBOT_UNIVERSE_CSV`: `symbol,asset_class,route` 열을 가진 종목 CSV
- `FMP_API_KEY`: Financial Modeling Prep 주식 유니버스 수집
- `CCXT_API_KEY`, `CCXT_API_SECRET`: 거래소 계정 연결
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`: 텔레그램 알림
- `DISCORD_WEBHOOK_URL`: 디스코드 알림
- `ALERT_WEBHOOK_URL`: 일반 웹훅 알림
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `ALERT_EMAIL_TO`: 이메일 알림
- `TRADING_LIVE_ENABLED=true`: 실거래 잠금 해제용 최종 안전장치

## 아직 조심해야 할 부분

- 실거래 주문은 API 키만 넣는다고 바로 켜지지 않습니다. `TRADING_LIVE_ENABLED=true`와 리스크 설정의 live 허용이 함께 필요합니다.
- 전체 시장 자동 수집은 제공자별 이용 약관, 호출 제한, 심볼 표기 차이를 확인해야 합니다.
- 세금/규정은 국가와 계좌 유형마다 달라서 실제 신고 전에는 별도 확인이 필요합니다.
