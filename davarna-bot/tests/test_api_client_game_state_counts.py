"""Regression coverage for the optional game-state counts query."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


class GameStateCountsTest(unittest.IsolatedAsyncioTestCase):
    async def test_optional_counts_preserve_legacy_requests(self):
        # The settings module requires a token even for mocked API calls.
        # No Telegram client is started and no HTTP requests are made.
        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        }):
            from bot.services.api_client import ApiClient

        cases = [
            ({}, {"last_n": 12}),
            ({"last_n": 200}, {"last_n": 200}),
            ({"last_n": 90, "include_counts": True},
             {"last_n": 90, "include_counts": "true"}),
            ({"include_counts": False}, {"last_n": 12}),
        ]
        for kwargs, expected_params in cases:
            with self.subTest(kwargs=kwargs):
                request = AsyncMock(return_value={"ok": True})
                client = SimpleNamespace(_request=request)
                result = await ApiClient.get_game_state(client, 100, **kwargs)
                self.assertEqual(result, {"ok": True})
                request.assert_awaited_once_with(
                    "GET", "/games/100/state", params=expected_params
                )


if __name__ == "__main__":
    unittest.main()
