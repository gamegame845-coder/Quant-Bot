# Student Quantbot

코인과 주식/ETF를 모두 연구할 수 있는 안전 우선 퀀트 트레이딩 스타터입니다.  
목표는 바로 실거래로 돈을 거는 봇이 아니라, **데이터 수집 -> 전략 신호 -> 백테스트 -> 리스크 관리 -> 페이퍼 트레이딩 -> 제한적 실거래 어댑터**까지 이어지는 실험 플랫폼입니다.

> 투자 조언이 아닙니다. 실거래 전에는 반드시 페이퍼 트레이딩, 소액 검증, 세금/규정/거래소 약관 확인이 필요합니다.

## 포함된 것

- 코인/주식/ETF 공통 OHLCV 데이터 모델
- 표준 라이브러리만으로 실행되는 백테스터
- `ccxt`, `yfinance`, `pandas`, `numpy` 선택 의존성 설계
- 수수료, 슬리피지, 손절, 익절, 노출 제한, 킬스위치
- 코인용 CCXT 데이터/브로커 어댑터
- 주식/ETF용 Yahoo Finance 데이터 어댑터
- Interactive Brokers 실거래 스캐폴드
- CLI, TOML 설정, JSON/CSV/HTML 리포트
- `unittest` 기반 테스트

## 전략 목록

추세/브레이크아웃:

- `buy_and_hold`
- `sma_crossover`
- `ema_crossover`
- `macd_trend`
- `donchian_breakout`
- `volatility_breakout`
- `trend_following`
- `momentum_rotation`
- `vol_scaled_momentum`

평균회귀/마켓뉴트럴:

- `rsi_mean_reversion`
- `bollinger_mean_reversion`
- `zscore_mean_reversion`
- `pairs_trading`
- `grid_trading`

자산배분/리밸런싱:

- `equal_weight_rebalance`
- `inverse_volatility`
- `composite`

## 대학생 기준 리스크 기본값

기본값은 `RiskConfig.student_default()`에 있습니다.

- 실거래 기본 비활성화
- 공매도/레버리지 기본 금지
- 종목당 최대 25%
- 총 노출 최대 80%
- 현금 최소 20%
- 하루 손실 -2%에서 킬스위치
- 누적 고점 대비 -10%에서 킬스위치
- 손절 5%
- 익절 15%
- 변동성 급등 시 포지션 축소

초기 자본이 작을수록 전략 수익률보다 생존과 기록이 중요합니다.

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
- 단일 전략 백테스트 실행
- 여러 전략을 한 번에 비교
- 안정 점수, 수익, 가장 큰 하락, 거래 수 확인
- 페이퍼 주문 계산
- 페이퍼 자동운용 실행
- JSON/CSV/HTML 리포트 저장

처음 쓰는 순서:

1. `추천값 적용`
2. `추천 비교 실행`
3. 전략 비교 표에서 `안정 점수`, `수익`, `가장 큰 하락` 확인
4. 마음에 드는 전략을 단일 전략으로 실행
5. 실거래 전에는 `페이퍼 주문 계산`
6. 자동으로 반복 판단하는 흐름은 `자동운용` 탭에서 `지금 한 번 분석` 또는 `자동운용 시작`

자동운용 v1은 실거래를 하지 않습니다. 후보 종목을 점수화하고, 목표 비중을 정한 뒤 페이퍼 주문 장부에만 기록합니다.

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

1. 백테스트에서 전략/수수료/슬리피지 확인
2. 페이퍼 트레이딩으로 주문 수량과 로그 확인
3. 거래소 테스트넷 또는 IBKR paper account 확인
4. 환경변수 `TRADING_LIVE_ENABLED=true`
5. 코드에서 `RiskConfig.live_trading_enabled=True`
6. 아주 작은 금액으로 시작

이 프로젝트의 CCXT 브로커도 `dry_run=True`가 기본입니다.

## 다음 개선 후보

- 거래별 실현손익과 승률 계산
- 포트폴리오 최적화 모듈
- Walk-forward validation
- 파라미터 그리드 탐색
- 웹 대시보드
- 알림: Telegram/Discord/Email
- 데이터베이스: SQLite/Postgres
- 스케줄러: cron/APScheduler
