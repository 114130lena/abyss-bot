"""Guild-scoped message context menu with private rating controls."""
import discord
from discord import app_commands

def display(n,avg,mine):
    return ("⭐ 평균 별점: **{:.2f}/5** · {}명".format(avg,n) if n else "아직 평가가 없습니다.") + ("\n내 별점: "+"⭐"*mine if mine else "\n내 별점: 없음")

class RatingView(discord.ui.View):
    def __init__(self,ratings,target,actor):
        super().__init__(timeout=180)
        self.ratings,self.target,self.actor=ratings,target,actor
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
                result=self.ratings.change(i.guild_id,self.target.channel.id,self.target.id,i.user.id,stars)
                await i.response.edit_message(content=display(*result),view=self)
            b.callback=callback
            self.add_item(b)

async def install_ratings(bot,ratings,guild):
    async def rate(i:discord.Interaction,target:discord.Message):
        if i.guild_id!=guild.id or target.guild is None or target.guild.id!=guild.id or target.channel.id!=i.channel_id:
            await i.response.send_message("이 서버의 메시지만 평가할 수 있습니다.",ephemeral=True)
            return
        result=ratings.summary(guild.id,target.channel.id,target.id,i.user.id)
        await i.response.send_message(display(*result),view=RatingView(ratings,target,i.user.id),ephemeral=True)
    command=app_commands.ContextMenu(name="메시지 별점",callback=rate)
    if bot.tree.get_command(command.name,guild=guild,type=discord.AppCommandType.message) is None:
        bot.tree.add_command(command,guild=guild)
    # Upsert one command, not a bulk sync that could delete other commands.
    await bot.http.upsert_guild_command(bot.application_id,guild.id,payload=command.to_dict(bot.tree))
