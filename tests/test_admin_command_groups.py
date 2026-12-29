"""/管理 拆分后的顶层指令，以及按成员解除处罚。"""
import datetime
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from src.admin.cog import AdminCommands


def commands_by_group():
    return {
        command.name: {child.name for child in getattr(command, "commands", [])}
        for command in AdminCommands.__cog_app_commands__
        if command.parent is None
    }


def test_unpunish_commands_are_not_under_punish_group():
    groups = commands_by_group()
    assert groups["管理"] == {"禁言", "踢出", "永封", "批量永封", "永封审查"}
    assert groups["解除处罚"] == {"解封", "解除禁言", "撤销处罚", "撤销永封审查"}
    assert groups["身份组管理"] == {"增减", "批量转移"}
    assert groups["频道管理"] == {"编辑", "移动"}
    assert groups["子区管理"] == {"解锁", "archive", "置顶", "取消置顶", "删帖"}
    assert groups["清理"] == {"批量删除消息", "一键删帖"}
    assert "发送私聊" in groups


def test_split_commands_default_to_moderators_only():
    split = {"解除处罚", "身份组管理", "频道管理", "子区管理", "清理", "发送私聊"}
    defaults = {c.name: c.default_permissions for c in AdminCommands.__cog_app_commands__ if c.name in split}
    assert defaults == dict.fromkeys(split, discord.Permissions(moderate_members=True))


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cog = object.__new__(AdminCommands)
    cog.logger = MagicMock()
    sync = SimpleNamespace(sync_revoke_punishment=AsyncMock(), _mark_guard=MagicMock())
    cog.bot = MagicMock()
    cog.bot.get_cog.return_value = sync
    cog.get_guild_config = lambda key, guild_id=None, default=None: 77 if key == "warned_role_id" else 0
    guild = MagicMock()
    guild.id = 1
    guild.unban = AsyncMock()
    interaction = SimpleNamespace(
        guild=guild,
        user=SimpleNamespace(id=9, mention="<@9>"),
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )
    return cog, interaction, sync, tmp_path / "data" / "punish" / "1"


def save(directory, record_id, **fields):
    directory.mkdir(parents=True, exist_ok=True)
    record = {"id": record_id, "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(), **fields}
    (directory / f"{record_id}.json").write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.asyncio
async def test_unban_by_user_revokes_only_that_users_bans(ctx):
    cog, interaction, sync, directory = ctx
    save(directory, "aaa", type="ban", user_id=5)
    save(directory, "bbb", type="ban", user_id=6)
    save(directory, "ccc", type="kick", user_id=5)
    await AdminCommands.unban_user.callback(cog, interaction, SimpleNamespace(id=5), "申诉通过")
    assert interaction.guild.unban.await_args.args[0].id == 5
    sync.sync_revoke_punishment.assert_awaited_once_with(interaction.guild, "aaa", interaction.user, "申诉通过")
    assert {p.stem for p in directory.glob("*.json")} == {"bbb", "ccc"}


@pytest.mark.asyncio
async def test_unban_without_record_still_unbans(ctx):
    cog, interaction, sync, _ = ctx
    await AdminCommands.unban_user.callback(cog, interaction, SimpleNamespace(id=5), "r")
    interaction.guild.unban.assert_awaited_once()
    sync.sync_revoke_punishment.assert_not_awaited()
    assert "没有找到处罚记录" in interaction.followup.send.await_args.args[0]


@pytest.mark.asyncio
async def test_unban_keeps_record_when_user_is_not_banned(ctx):
    cog, interaction, sync, directory = ctx
    save(directory, "aaa", type="ban", user_id=5)
    interaction.guild.unban.side_effect = discord.NotFound(MagicMock(status=404, reason=""), "")
    await AdminCommands.unban_user.callback(cog, interaction, SimpleNamespace(id=5), "r")
    assert (directory / "aaa.json").exists()
    sync.sync_revoke_punishment.assert_not_awaited()


@pytest.mark.asyncio
async def test_unmute_revokes_active_mute_and_its_warning(ctx):
    cog, interaction, sync, directory = ctx
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=9)).isoformat()
    save(directory, "aaa", type="mute", user_id=5, duration=86400, warn=3)
    save(directory, "old", type="mute", user_id=5, duration=60, warn=0, timestamp=old)
    role = interaction.guild.get_role.return_value
    member = SimpleNamespace(
        id=5, mention="<@5>", roles=[role], is_timed_out=lambda: True,
        timeout=AsyncMock(), remove_roles=AsyncMock(),
    )
    await AdminCommands.unmute_member.callback(cog, interaction, member, "r")
    assert member.timeout.await_args.args == (None,)
    assert member.remove_roles.await_args.args == (role,)
    sync.sync_revoke_punishment.assert_awaited_once()
    assert {p.stem for p in directory.glob("*.json")} == {"old"}
