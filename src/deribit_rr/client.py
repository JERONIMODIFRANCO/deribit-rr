"""Deribit API client for fetching options data.

Public endpoints only — no auth needed for market data.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx

BASE_URL = "https://www.deribit.com/api/v2"


def parse_instrument_name(name: str) -> dict:
    """Parse instrument name like 'BTC-26MAR27-105000-C' into components."""
    parts = name.split("-")
    currency = parts[0]
    expiry = datetime.strptime(parts[1], "%d%b%y").replace(tzinfo=timezone.utc)
    strike = Decimal(parts[2])
    option_type = "call" if parts[3] == "C" else "put"
    return {
        "currency": currency,
        "expiry": expiry,
        "strike": strike,
        "option_type": option_type,
    }


@dataclass
class OptionQuote:
    """Current market data for an option from get_book_summary_by_currency."""
    instrument_name: str
    kind: str  # "call" | "put"
    strike: Decimal
    expiry: datetime
    mark_iv: float | None
    bid_iv: float | None
    ask_iv: float | None
    underlying_price: Decimal | None
    mark_price: Decimal | None = None  # in BTC (for BTC options)
    underlying_index: str | None = None
    delta: float | None = None


class DeribitClient:
    """Async client for Deribit public API."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    async def get_option_quotes(
        self, currency: str = "BTC",
    ) -> list[OptionQuote]:
        """Get current quotes for all options of a currency.
        
        Uses get_book_summary_by_currency — single API call for all options.

        Args:
            currency: "BTC" or "ETH"
        """
        client = await self._ensure_client()
        r = await client.get(
            f"{BASE_URL}/public/get_book_summary_by_currency",
            params={"currency": currency, "kind": "option"},
        )
        r.raise_for_status()
        data = r.json()
        result = data.get("result", [])

        quotes = []
        for item in result:
            parsed = parse_instrument_name(item["instrument_name"])
            quotes.append(OptionQuote(
                instrument_name=item["instrument_name"],
                kind=parsed["option_type"],
                strike=parsed["strike"],
                expiry=parsed["expiry"],
                mark_iv=item.get("mark_iv"),
                bid_iv=item.get("bid_iv"),
                ask_iv=item.get("ask_iv"),
                mark_price=(
                    Decimal(str(item["mark_price"]))
                    if item.get("mark_price") is not None else None
                ),
                underlying_price=(
                    Decimal(str(item["underlying_price"]))
                    if item.get("underlying_price") else None
                ),
                underlying_index=item.get("underlying_index"),
            ))
        return quotes

    async def get_tradingview_chart_data(
        self, instrument_name: str, start_timestamp: int, *,
        end_timestamp: int | None = None,
        resolution: str = "1D",
    ) -> dict:
        """Fetch historical OHLC for an instrument via TradingView chart data.

        Args:
            instrument_name: e.g. "BTC-24APR26-65000-C"
            start_timestamp: Start of range in ms (UTC)
            end_timestamp: End of range in ms (UTC). Defaults to now.
            resolution: Candle resolution ("1D", "60", etc.)

        Returns:
            dict with keys: ticks, open, high, low, close, volume, status

        Notes:
            - Prices are in BTC (not USD) — must multiply by spot to convert
            - For expired options, end_timestamp MUST be ``now_ms``
              (past timestamps return no_data)
            - Resolution "1D" returns one OHLC per day at 00:00 UTC
        """
        import time
        client = await self._ensure_client()
        params: dict[str, str | int] = {
            "instrument_name": instrument_name,
            "start_timestamp": start_timestamp,
            "resolution": resolution,
        }
        if end_timestamp is not None:
            params["end_timestamp"] = end_timestamp
        r = await client.get(
            f"{BASE_URL}/public/get_tradingview_chart_data",
            params=params,
        )
        r.raise_for_status()
        return r.json()

    async def get_instruments(
        self, currency: str = "BTC", expired: bool = True,
    ) -> list[dict]:
        """List all option instruments for a currency.

        Args:
            currency: "BTC" or "ETH"
            expired: Include expired instruments (must be True for historical)

        Returns:
            List of dicts with keys: instrument_name, option_type, strike,
            expiration_timestamp, creation_timestamp
        """
        client = await self._ensure_client()
        r = await client.get(
            f"{BASE_URL}/public/get_instruments",
            params={"currency": currency, "kind": "option", "expired": str(expired).lower()},
        )
        r.raise_for_status()
        data = r.json()
        return data.get("result", [])

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
