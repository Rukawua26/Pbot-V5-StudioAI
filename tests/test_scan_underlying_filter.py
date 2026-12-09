"""The scanner considers only the allowed Binance underlying types (crypto by default)."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core import market_intelligence


def _ticker(volume=80_000_000, price=1.0):
    return {
        "quoteVolume": float(volume),
        "last": float(price),
        "percentage": 1.0,
        "bid": float(price) * 0.9999,
        "ask": float(price),
    }


def _market(underlying):
    info = {} if underlying is None else {"underlyingType": underlying}
    return {"info": info}


def _bot(tickers, markets):
    execution = SimpleNamespace(
        fetch_book_tickers=MagicMock(return_value=[]),
        has_markets_loaded=MagicMock(return_value=True),
        load_markets=MagicMock(),
        fetch_tickers=MagicMock(return_value=tickers),
        exchange=SimpleNamespace(markets=markets),
    )
    return SimpleNamespace(execution=execution, weight_tracker=None, log=MagicMock())


TICKERS = {
    "BTC/USDT:USDT": _ticker(),
    "ETH/USDT:USDT": _ticker(),
    "NVDA/USDT:USDT": _ticker(),
    "XAU/USDT:USDT": _ticker(),
    "SKHYNIX/USDT:USDT": _ticker(),
}
MARKETS = {
    "BTC/USDT:USDT": _market("COIN"),
    "ETH/USDT:USDT": _market("COIN"),
    "NVDA/USDT:USDT": _market("EQUITY"),
    "XAU/USDT:USDT": _market("COMMODITY"),
    "SKHYNIX/USDT:USDT": _market("KR_EQUITY"),
}


def _symbols(bot):
    return {
        item["symbol"] for item in market_intelligence.get_active_market_snapshot(bot)
    }


class ScanUnderlyingFilterTest(unittest.TestCase):
    @patch.object(market_intelligence.Config, "SCAN_UNDERLYING_TYPES", "COIN")
    def test_default_keeps_crypto_and_drops_tradfi(self):
        bot = _bot(TICKERS, MARKETS)
        symbols = _symbols(bot)
        self.assertEqual(symbols, {"BTC/USDT", "ETH/USDT"})
        logged = " ".join(str(call.args[0]) for call in bot.log.call_args_list)
        self.assertIn("3 contratos fuera por tipo de subyacente", logged)

    @patch.object(market_intelligence.Config, "SCAN_UNDERLYING_TYPES", "COIN")
    def test_unknown_type_is_kept_and_counted(self):
        markets = dict(MARKETS, **{"ETH/USDT:USDT": _market(None)})
        bot = _bot(TICKERS, markets)
        self.assertIn("ETH/USDT", _symbols(bot))
        logged = " ".join(str(call.args[0]) for call in bot.log.call_args_list)
        self.assertIn("1 sin tipo informado se mantienen", logged)

    @patch.object(market_intelligence.Config, "SCAN_UNDERLYING_TYPES", "ALL")
    def test_all_disables_the_filter(self):
        bot = _bot(TICKERS, MARKETS)
        self.assertEqual(
            _symbols(bot),
            {"BTC/USDT", "ETH/USDT", "NVDA/USDT", "XAU/USDT", "SKHYNIX/USDT"},
        )

    def test_allowed_types_parsing(self):
        with patch.object(
            market_intelligence.Config, "SCAN_UNDERLYING_TYPES", " coin , equity "
        ):
            self.assertEqual(
                market_intelligence.allowed_underlying_types(), {"COIN", "EQUITY"}
            )
        with patch.object(market_intelligence.Config, "SCAN_UNDERLYING_TYPES", ""):
            self.assertEqual(market_intelligence.allowed_underlying_types(), set())


if __name__ == "__main__":
    unittest.main()
