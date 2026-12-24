"""The X402-gated business endpoints."""

from fastapi import APIRouter, HTTPException

from services.market import MarketDataError, market

router = APIRouter(prefix="/api")


async def _or_503(call):
    try:
        return await call
    except MarketDataError as e:
        raise HTTPException(503, detail=f"{e}. You were not charged.") from e


@router.get("/market-data")
async def get_market_data():
    return await _or_503(market.prices())


@router.get("/sentiment-analysis")
async def get_sentiment():
    return await _or_503(market.sentiment())


@router.post("/generate-report")
async def generate_report():
    return await _or_503(market.report())
