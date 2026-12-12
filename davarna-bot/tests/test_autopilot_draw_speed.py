from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from bot.routers.admin_games import admin_autopilot_draw_speed


class BotDrawSpeedTests(IsolatedAsyncioTestCase):
    async def test_only_game_admin_can_save_one_lane(self):
        callback = Mock(data="admin:games:autospeed:MEDIUM:1", answer=AsyncMock())
        api = Mock(
            admin_get_autopilot_config=AsyncMock(return_value={
                "items": [{"level": "MEDIUM", "draw_interval_seconds": 10,
                           "allowed_draw_intervals": [*range(1, 11), 15]}],
            }),
            admin_set_autopilot_draw_interval=AsyncMock(return_value={"item": {"draw_interval_seconds": 1}}),
        )
        with patch("bot.routers.admin_games.safe_edit_or_send", new_callable=AsyncMock):
            await admin_autopilot_draw_speed(callback, api, is_game_admin=False)
            api.admin_get_autopilot_config.assert_not_awaited()
            api.admin_set_autopilot_draw_interval.assert_not_awaited()

            await admin_autopilot_draw_speed(callback, api, is_game_admin=True)
            api.admin_set_autopilot_draw_interval.assert_awaited_once_with("MEDIUM", 1)

            callback.data = "admin:games:autospeed:MEDIUM:11"
            await admin_autopilot_draw_speed(callback, api, is_game_admin=True)
            self.assertEqual(api.admin_set_autopilot_draw_interval.await_count, 1)
