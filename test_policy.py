import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord

from bot import main


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = main.SomtumAIBot()
        self.bot.enabled = True
        self.addAsyncCleanup(self.bot.http_client.aclose)

    @patch.object(main, "ALLOWED_CHANNEL_IDS", {100})
    async def test_disabled_channel_creates_no_thread_or_usage(self):
        with patch.object(self.bot.tree, "sync", new_callable=AsyncMock):
            await self.bot.setup_hook()
        interaction = Mock()
        interaction.channel = Mock(spec=discord.TextChannel, id=101)
        interaction.response.send_message = AsyncMock()
        await self.bot.tree.get_command("ai").callback(interaction, "hello")
        interaction.response.send_message.assert_awaited_once()
        interaction.channel.create_thread.assert_not_called()
        self.assertFalse(self.bot.reply_timestamps)

    @patch.object(main, "MAX_TOKENS_PER_DAY", 100)
    def test_daily_token_budget_applies_to_everyone(self):
        self.bot.usage = Mock()
        self.bot.usage.summary.return_value = {"today": {"total_tokens": 100}}
        for staff in (False, True):
            self.assertFalse(self.bot.check_rate_limit(1, 2, staff)[0])
        self.assertFalse(self.bot.reply_timestamps)
        self.bot.usage.summary.return_value = {"today": {"total_tokens": 0}}
        self.assertFalse(self.bot.token_budget_exhausted())
