import asyncio
import importlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from log_power.store import Store, CHANNEL_ID


class ButtonTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        with patch.dict(os.environ, {"LOG_POWER_DB": str(Path(self.dir.name)/"import.sqlite")}):
            self.m=importlib.import_module("log_power.bot")
        self.db=Store(Path(self.dir.name)/"test.sqlite")
        self.patches=[
            patch.object(self.m,"db",self.db),
            patch.object(self.m,"channel",SimpleNamespace(guild=SimpleNamespace(id=123))),
            patch.object(self.m,"reply",AsyncMock()),
            patch.object(self.m,"render",AsyncMock()),
            patch.object(self.m,"panel",AsyncMock()),
            patch.object(self.m,"lock",asyncio.Lock()),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def interaction(self, channel_id=CHANNEL_ID):
        return SimpleNamespace(channel_id=channel_id,guild_id=123,
            user=SimpleNamespace(id=42), permissions=SimpleNamespace(administrator=False),
            response=SimpleNamespace(defer=AsyncMock(),send_modal=AsyncMock()))

    async def test_any_member_can_open_and_submit_prediction(self):
        i=self.interaction()
        panel=self.m.Panel()
        self.assertTrue(panel.is_persistent())
        await panel.manage.callback(i)
        modal=i.response.send_modal.call_args.args[0]
        self.assertIsInstance(modal,self.m.CreateModal)
        for item,value in [(modal.question,"오늘의 예측"),(modal.a,"A"),(modal.b,"B"),(modal.minutes,"5")]:
            item._value=value
        await modal.on_submit(i)
        i.response.defer.assert_awaited_once()
        self.assertEqual(self.db.active()["question"],"오늘의 예측")
        await panel.manage.callback(i)
        self.m.reply.assert_awaited_with(i,"이미 진행 중인 예측이 있습니다.")

    async def test_admin_actions_and_channel_still_protected(self):
        i=self.interaction()
        panel=self.m.Panel()
        await panel.grant.callback(i)
        i.response.send_modal.assert_not_called()
        self.m.reply.assert_awaited_with(i,"관리자 전용입니다.")
        other=self.interaction(channel_id=999)
        await panel.manage.callback(other)
        other.response.send_modal.assert_not_called()
        self.m.reply.assert_awaited_with(other,"전용 채널에서만 이용 가능합니다.")

    async def test_attendance_defers_and_gateway_runs_during_sqlite_lock(self):
        i=self.interaction()
        panel=self.m.Panel()
        # A competing write transaction blocks the DB worker, not the event loop.
        with self.db.tx():
            pending=asyncio.create_task(panel.attendance.callback(i))
            await asyncio.sleep(0.10)
            self.assertFalse(pending.done())
            i.response.defer.assert_awaited_once()
        await asyncio.wait_for(pending,timeout=3)
        self.assertEqual(self.db.balance(42)[0],1000)
        await panel.attendance.callback(self.interaction())
        self.assertEqual(self.db.balance(42)[0],1000)

    async def test_read_buttons_available_during_writer(self):
        i=self.interaction()
        with self.db.tx():
            await asyncio.wait_for(self.m.Panel().manage.callback(i),timeout=2)
        i.response.send_modal.assert_awaited_once()

if __name__=="__main__": unittest.main()
