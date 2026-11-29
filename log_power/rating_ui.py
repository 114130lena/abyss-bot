"""Guild-scoped message context menu with private rating controls."""
import asyncio
import discord
from discord import app_commands

import math
import struct
import zlib
import logging

MARKERS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣")
reaction_lock = asyncio.Lock()
emoji_lock = asyncio.Lock()
stars_cache = None

def star_png(filled):
    """128x128 RGBA supersampled polygon without extra dependencies."""
    vertices=[(64+math.cos(-math.pi/2+j*math.pi/5)*(55 if j%2==0 else 25),
               64+math.sin(-math.pi/2+j*math.pi/5)*(55 if j%2==0 else 25)) for j in range(10)]
    def edges(scale):
        pts=[(64+(a-64)*scale,64+(b-64)*scale) for a,b in vertices]
        return list(zip(pts,pts[1:]+pts[:1]))
    outer,inner=edges(1),edges(.76)
    def inside(x,y,segments):
        hit=False
        for (a,b),(c,d) in segments:
            if (b>y)!=(d>y) and x<(c-a)*(y-b)/(d-b)+a: hit=not hit
        return hit
    rgb=(255,193,37) if filled else (155,160,170)
    raw=bytearray()
    for y in range(128):
        raw.append(0)
        for x in range(128):
            alpha=sum(inside(x+dx,y+dy,outer) and (filled or not inside(x+dx,y+dy,inner))
                      for dx in (.25,.75) for dy in (.25,.75))
            raw.extend((*rgb,round(alpha*255/4)))
    def chunk(kind,data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data)&0xffffffff)
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",128,128,8,6,0,0,0))+chunk(b"IDAT",zlib.compress(raw))+chunk(b"IEND",b"")

async def application_stars(bot,message):
    global stars_cache
    async with emoji_lock:
        if stars_cache is not None:
            return stars_cache
        existing={e.name:e for e in await bot.fetch_application_emojis()}
        images={}
        async def get(name,filled):
            if name not in existing:
                if filled not in images:
                    images[filled]=await asyncio.to_thread(star_png,filled)
                existing[name]=await bot.create_application_emoji(name=name,image=images[filled])
            return existing[name]
        probe=await get("abyss_rating_full_1",True)
        await message.add_reaction(discord.PartialEmoji(name=probe.name,id=probe.id,animated=probe.animated))
        logging.info("APPLICATION_STAR_REACTION_VERIFIED")
        result={}
        for i in range(1,6):
            for filled in (True,False):
                name=f"abyss_rating_{'full' if filled else 'empty'}_{i}"
                result[i,filled]=await get(name,filled)
        stars_cache=result
        return result

async def remove_own(message,emoji,bot_user):
    try:
        await message.remove_reaction(discord.PartialEmoji(name=emoji.name,id=emoji.id,animated=emoji.animated) if not isinstance(emoji,str) else emoji,bot_user)
    except discord.NotFound as exc:
        if exc.code!=10014:
            raise

async def publish_rating(message, bot, n, avg):
    if n:
        emojis=await application_stars(bot,message)
    else:
        emojis={ (i,filled):e for e in await bot.fetch_application_emojis()
                 for i in range(1,6) for filled in (True,False)
                 if e.name==f"abyss_rating_{'full' if filled else 'empty'}_{i}"}
    # Clear only bot-owned rating reactions. Never clear other users' reactions.
    for emoji in [*MARKERS,*emojis.values()]:
        await remove_own(message,emoji,bot.user)
    if n:
        rounded=min(5,max(1,int(avg+0.5)))
        for i in range(1,6):
            emoji=emojis[i,i<=rounded]
            await message.add_reaction(discord.PartialEmoji(name=emoji.name,id=emoji.id,animated=emoji.animated))


def display(n,avg,mine):
    return ("⭐ 평균 별점: **{:.2f}/5** · {}명".format(avg,n) if n else "아직 평가가 없습니다.") + ("\n내 별점: "+"⭐"*mine if mine else "\n내 별점: 없음")

class RatingView(discord.ui.View):
    def __init__(self,ratings,target,actor,bot):
        super().__init__(timeout=180)
        self.ratings,self.target,self.actor,self.bot=ratings,target,actor,bot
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
                        await publish_rating(self.target,self.bot,*result[:2])
                    except discord.HTTPException as exc:
                        logging.warning("RATING_API_FAILURE status=%s code=%s",exc.status,exc.code)
                        note=f"\n별점 저장 완료 · 공개 반응 실패 (Discord HTTP {exc.status}, 코드 {exc.code})."
                    except Exception as exc:
                        logging.exception("RATING_INTERNAL_FAILURE")
                        note=f"\n별점 저장 완료 · 공개 반응 처리 오류 ({type(exc).__name__})."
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
        await i.response.send_message(display(*result),view=RatingView(ratings,target,i.user.id,bot),ephemeral=True)
    command=app_commands.ContextMenu(name="메시지 별점",callback=rate)
    if bot.tree.get_command(command.name,guild=guild,type=discord.AppCommandType.message) is None:
        bot.tree.add_command(command,guild=guild)
    # Upsert one command, not a bulk sync that could delete other commands.
    await bot.http.upsert_guild_command(bot.application_id,guild.id,payload=command.to_dict(bot.tree))
