"""
K-Stock 백엔드 서버 (FastAPI + yfinance)
----------------------------------------
실행 전 필수 패키지 설치:
    pip install fastapi uvicorn yfinance

일반 실행 명령어:
    py server.py
    (또는 uvicorn server:app --reload --port 8000)
"""

import os
import sys
import time
from typing import Dict, List, Optional, Tuple
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
import uvicorn
import yfinance as yf

# FastAPI 앱 초기화
app = FastAPI(
    title="K-Stock API Server",
    description="국내 주식(KOSPI/KOSDAQ) 시세 및 주요 지수 조회 API",
    version="1.0.0",
)

# 브라우저(프론트엔드 HTML)에서 로컬 백엔드에 접근할 수 있도록 CORS 허용
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 주요 국내 종목 마스터 테이블 (종목명 및 시장 구분 매핑용)
# 여기에 없는 6자리 종목코드도 자동으로 KOSPI(.KS) -> KOSDAQ(.KQ) 순으로 조회합니다.
KNOWN_STOCKS: Dict[str, Dict[str, str]] = {
    "005930": {"name": "삼성전자", "market": "KOSPI"},
    "000660": {"name": "SK하이닉스", "market": "KOSPI"},
    "035420": {"name": "NAVER", "market": "KOSPI"},
    "035720": {"name": "카카오", "market": "KOSPI"},
    "005380": {"name": "현대차", "market": "KOSPI"},
    "000270": {"name": "기아", "market": "KOSPI"},
    "373220": {"name": "LG에너지솔루션", "market": "KOSPI"},
    "068270": {"name": "셀트리온", "market": "KOSPI"},
    "105560": {"name": "KB금융", "market": "KOSPI"},
    "005490": {"name": "POSCO홀딩스", "market": "KOSPI"},
    "051910": {"name": "LG화학", "market": "KOSPI"},
    "006400": {"name": "삼성SDI", "market": "KOSPI"},
    "207940": {"name": "삼성바이오로직스", "market": "KOSPI"},
    "055550": {"name": "신한지주", "market": "KOSPI"},
    "012330": {"name": "현대모비스", "market": "KOSPI"},
    "066570": {"name": "LG전자", "market": "KOSPI"},
    "247540": {"name": "에코프로비엠", "market": "KOSDAQ"},
    "086520": {"name": "에코프로", "market": "KOSDAQ"},
    "196170": {"name": "알테오젠", "market": "KOSDAQ"},
    "028300": {"name": "HLB", "market": "KOSDAQ"},
    "058470": {"name": "리노공업", "market": "KOSDAQ"},
}

# 과도한 외부 API 호출 방지를 위한 간단한 메모리 캐시 (TTL: 5초)
CACHE_TTL_SECONDS = 5
_cache: Dict[str, Tuple[float, dict]] = {}


def get_cached(key: str) -> Optional[dict]:
    """캐시가 유효하면 저장된 데이터를 반환합니다."""
    entry = _cache.get(key)
    if entry and (time.time() - entry[0] < CACHE_TTL_SECONDS):
        return entry[1]
    return None


def set_cached(key: str, data: dict) -> None:
    """데이터를 현재 시각과 함께 캐시에 저장합니다."""
    _cache[key] = (time.time(), data)


def format_market_cap_krw(market_cap: Optional[float]) -> str:
    """시가총액(원)을 한국 표기(조/억)로 변환합니다."""
    if not market_cap or market_cap <= 0:
        return "-"
    jo = market_cap / 1_000_000_000_000  # 1조
    if jo >= 1:
        return f"{jo:.1f}조"
    eok = market_cap / 100_000_000  # 1억
    return f"{int(round(eok)):,}억"


def resolve_ticker_candidates(code: str) -> List[Tuple[str, str]]:
    """
    6자리 종목코드에 대해 시도할 Yahoo Finance 심볼 목록을 반환합니다.
    KOSPI는 .KS, KOSDAQ은 .KQ 접미사를 사용합니다.
    """
    if code in KNOWN_STOCKS:
        market = KNOWN_STOCKS[code]["market"]
        primary = f"{code}.KS" if market == "KOSPI" else f"{code}.KQ"
        secondary = f"{code}.KQ" if market == "KOSPI" else f"{code}.KS"
        return [(primary, market), (secondary, "KOSDAQ" if market == "KOSPI" else "KOSPI")]
    return [(f"{code}.KS", "KOSPI"), (f"{code}.KQ", "KOSDAQ")]


def fetch_stock_from_yfinance(code: str) -> dict:
    """yfinance를 통해 국내 개별 종목의 최신 시세 및 당일 차트 데이터를 조회합니다."""
    cache_key = f"stock:{code}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    candidates = resolve_ticker_candidates(code)
    last_error = None

    for symbol, market in candidates:
        try:
            ticker = yf.Ticker(symbol)
            # 주말/장 마감 시간에도 안전하게 종가를 얻기 위해 최근 5일치 일봉 조회
            hist_5d = ticker.history(period="5d")
            if hist_5d is None or hist_5d.empty:
                continue

            latest = hist_5d.iloc[-1]
            price = int(round(float(latest["Close"])))
            open_price = int(round(float(latest["Open"])))
            high_price = int(round(float(latest["High"])))
            low_price = int(round(float(latest["Low"])))
            volume = int(latest["Volume"]) if latest["Volume"] == latest["Volume"] else 0

            # 전일 종가 계산
            if len(hist_5d) >= 2:
                prev_close = int(round(float(hist_5d.iloc[-2]["Close"])))
            else:
                prev_close = open_price

            # 당일 15분봉 미니 차트 데이터 조회 (데이터가 부족하면 5일 종가로 대체)
            history_points: List[int] = []
            try:
                intraday = ticker.history(period="1d", interval="15m")
                if intraday is not None and len(intraday) >= 2:
                    history_points = [
                        int(round(float(v)))
                        for v in intraday["Close"].dropna().tolist()
                    ]
            except Exception:
                pass

            if len(history_points) < 2:
                history_points = [
                    int(round(float(v)))
                    for v in hist_5d["Close"].dropna().tolist()
                ]
            if len(history_points) < 2:
                history_points = [open_price, price]

            # 시가총액 및 종목명 조회
            market_cap_str = "-"
            stock_name = KNOWN_STOCKS.get(code, {}).get("name")
            try:
                fast_info = ticker.fast_info
                market_cap_str = format_market_cap_krw(getattr(fast_info, "market_cap", None))
            except Exception:
                pass

            if not stock_name:
                try:
                    info = ticker.info
                    stock_name = info.get("shortName") or info.get("longName") or code
                except Exception:
                    stock_name = code

            result = {
                "code": code,
                "name": stock_name,
                "market": market,
                "price": price,
                "prevClose": prev_close,
                "change": price - prev_close,
                "open": open_price,
                "high": high_price,
                "low": low_price,
                "volume": volume,
                "marketCap": market_cap_str,
                "history": history_points,
            }
            set_cached(cache_key, result)
            return result
        except Exception as exc:
            last_error = exc
            continue

    raise HTTPException(
        status_code=404,
        detail=f"종목코드 '{code}'의 시세를 찾을 수 없습니다. ({last_error})",
    )


def fetch_index_from_yfinance(symbol: str) -> dict:
    """코스피(^KS11) 또는 코스닥(^KQ11) 지수를 조회합니다."""
    ticker = yf.Ticker(symbol)
    hist = ticker.history(period="5d")
    if hist is None or hist.empty:
        raise ValueError(f"지수 데이터 없음: {symbol}")

    latest_val = round(float(hist.iloc[-1]["Close"]), 2)
    prev_val = (
        round(float(hist.iloc[-2]["Close"]), 2)
        if len(hist) >= 2
        else round(float(hist.iloc[-1]["Open"]), 2)
    )
    return {"value": latest_val, "prev": prev_val}


@app.get("/")
def serve_web_app():
    """http://localhost:8000/ 접속 시 같은 폴더의 stock_app.html 웹 앱을 바로 표시합니다."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    html_path = os.path.join(base_dir, "stock_app.html")
    if os.path.exists(html_path):
        return FileResponse(html_path)
    return {
        "status": "ok",
        "message": "K-Stock API 서버가 정상 실행 중입니다. (stock_app.html 파일을 같은 폴더에 두면 웹 앱이 열립니다.)",
    }


@app.get("/api/health")
def health_check():
    """서버 상태 확인용 엔드포인트"""
    return {
        "status": "ok",
        "message": "K-Stock API 서버가 정상 실행 중입니다.",
        "endpoints": [
            "/api/stock/{code}",
            "/api/stocks?codes=005930,000660",
            "/api/indices",
        ],
    }


@app.get("/api/indices")
def get_market_indices():
    """코스피 및 코스닥 지수 현재가 반환"""
    cached = get_cached("indices")
    if cached:
        return cached

    try:
        data = {
            "kospi": fetch_index_from_yfinance("^KS11"),
            "kosdaq": fetch_index_from_yfinance("^KQ11"),
        }
        set_cached("indices", data)
        return data
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"지수 조회 실패: {exc}")


@app.get("/api/stock/{code}")
def get_stock(code: str):
    """단일 종목 시세 조회 (6자리 종목코드)"""
    clean_code = code.strip()
    if not clean_code.isdigit() or len(clean_code) != 6:
        raise HTTPException(status_code=400, detail="6자리 숫자 종목코드를 입력해 주세요. (예: 005930)")
    return fetch_stock_from_yfinance(clean_code)


@app.get("/api/stocks")
def get_multiple_stocks(codes: str = Query(..., description="쉼표로 구분된 종목코드 목록")):
    """관심 종목 일괄 시세 조회"""
    code_list = [c.strip() for c in codes.split(",") if c.strip().isdigit() and len(c.strip()) == 6]
    results = {}
    for code in code_list[:15]:  # 한 번에 최대 15개 종목 제한
        try:
            results[code] = fetch_stock_from_yfinance(code)
        except HTTPException:
            continue
    return results


if __name__ == "__main__":
    # 윈도우 백그라운드(창 없음) 실행 시 표준 출력(stdout/stderr)이 없어 발생하는 오류 방지
    base_dir = os.path.dirname(os.path.abspath(__file__))
    log_path = os.path.join(base_dir, "server.log")

    if sys.stdout is None:
        sys.stdout = open(log_path, "a", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(log_path, "a", encoding="utf-8")

    # localhost(IPv4/IPv6) 및 내부 접속이 원활하도록 0.0.0.0으로 바인딩
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")