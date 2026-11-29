"""Guild-scoped message context menu with private rating controls."""
import asyncio
import discord
from discord import app_commands

# One bot-owned numeric reaction represents the rounded community average.
MARKERS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣")
reaction_lock = asyncio.Lock()

async def publish_rating(message, bot_user, n, avg):
    desired = MARKERS[min(5,max(1,int(avg+0.5)))-1] if n else None
    # Add first, then remove only the bot\'s own obsolete markers. Never clear user reactions.
    if desired:
        await message.add_reaction(desired)
    for emoji in MARKERS:
        if emoji != desired:
            try:
                await message.remove_reaction(emoji, bot_user)
            except discord.NotFound as exc:
                if exc.code == 10008:  # Unknown Message
                    raise
                if exc.code not in (10014, 10003):
                    raise
                if exc.code == 10003:
                    raise


def display(n,avg,mine):
    return ("⭐ 평균 별점: **{:.2f}/5** · {}명".format(avg,n) if n else "아직 평가가 없습니다.") + ("\n내 별점: "+"⭐"*mine if mine else "\n내 별점: 없음")

class RatingView(discord.ui.View):
    def __init__(self,ratings,target,actor,bot_user):
        super().__init__(timeout=180)
        self.ratings,self.target,self.actor,self.bot_user=ratings,target,actor,bot_user
        for n in range(6):
            b=discord.ui.Button(label=f"{n}점" if n else "취소",emoji="⭐" if n else None,style=discord.ButtonStyle.secondary,row=0 if n else 1)
            async def callback(i,stars=n):
                if i.user.id!=self.actor:
                    await i.response.send_message("요청자만 평가할 수 있습니다.",ephemeral=True)
                    return
                if i.guild_id!=self.target.guild.id or i.channel_id!=self.target.channel.id:
                    await i.response.send_message("원본 메시지 채널에서만 평가할 수 있습니다.",ephemeral=True)
                    return
                # Discord already resolved the target in the signed context-menu
                # interaction. Do not require the bot's history permission again.
                await i.response.defer()
                async with reaction_lock:
                    result=self.ratings.change(i.guild_id,self.target.channel.id,self.target.id,i.user.id,stars)
                    try:
                        await publish_rating(self.target,self.bot_user,*result[:2])
                    except discord.Forbidden:
                        note="\n별점 저장 완료 · 공개 반응 표시 실패: 봇의 채널 보기 / 메시지 기록 보기 / 반응 추가 권한을 확인하세요."
                    except discord.NotFound:
                        note="\n별점 저장 완료 · 원본 메시지 또는 채널을 찾을 수 없어 공개 반응을 표시하지 못했습니다."
                    except discord.HTTPException:
                        note="\n별점 저장 완료 · 공개 반응 표시 실패. 다시 선택해 주세요."
                    else:
                        note="\n원본 메시지에 공개 별점 반응을 갱신했습니다."
                await i.edit_original_response(content=display(*result)+note,view=self)
            b.callback=callback
            self.add_item(b)

async def install_ratings(bot,ratings,guild):
    async def rate(i:discord.Interaction,target:discord.Message):
        if i.guild_id!=guild.id or target.guild is None or target.guild.id!=guild.id or target.channel.id!=i.channel_id:
            await i.response.send_message("이 서버의 메시지만 평가할 수 있습니다.",ephemeral=True)
            return
        result=ratings.summary(guild.id,target.channel.id,target.id,i.user.id)
        await i.response.send_message(display(*result),view=RatingView(ratings,target,i.user.id,bot.user),ephemeral=True)
    command=app_commands.ContextMenu(name="메시지 별점",callback=rate)
    if bot.tree.get_command(command.name,guild=guild,type=discord.AppCommandType.message) is None:
        bot.tree.add_command(command,guild=guild)
    # Upsert one command, not a bulk sync that could delete other commands.
    await bot.http.upsert_guild_command(bot.application_id,guild.id,payload=command.to_dict(bot.tree))
