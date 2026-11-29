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
gif_cache = {}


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

async def application_stars(bot,message,rounded):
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

def star_gif(filled):
    """Two distinct transparent GIF frames, using a tiny palette and GIF LZW."""
    vertices=[(32+math.cos(-math.pi/2+j*math.pi/5)*(27 if j%2==0 else 12),
               32+math.sin(-math.pi/2+j*math.pi/5)*(27 if j%2==0 else 12)) for j in range(10)]
    def inside(x,y,scale):
        pts=[(32+(a-32)*scale,32+(b-32)*scale) for a,b in vertices]
        hit=False
        for (a,b),(c,d) in zip(pts,pts[1:]+pts[:1]):
            if (b>y)!=(d>y) and x<(c-a)*(y-b)/(d-b)+a: hit=not hit
        return hit
    pixels=[int(inside(x+.5,y+.5,1) and (filled or not inside(x+.5,y+.5,.72)))
            for y in range(64) for x in range(64)]
    # Reset before each pixel so all LZW codes remain 3 bits.
    codes=[v for p in pixels for v in (4,p)]+[5]
    data=bytearray()
    accum=bits=0
    for code in codes:
        accum|=code<<bits
        bits+=3
        if bits>=8:
            data.append(accum&255)
            accum>>=8
            bits-=8
    if bits: data.append(accum)
    blocks=b"".join(bytes([len(data[i:i+255])])+data[i:i+255] for i in range(0,len(data),255))+bytes([0])
    rgb=(255,193,37) if filled else (155,160,170)
    alt=(255,194,37) if filled else (156,160,170)
    header=b"GIF89a"+struct.pack("<HHBBB",64,64,0x81,0,0)+bytes((0,0,0,*rgb,0,0,0,0,0,0))
    loop=bytes.fromhex("21ff0b")+b"NETSCAPE2.0"+bytes.fromhex("0301000000")
    gce=bytes.fromhex("21f9040964000000")
    frame=bytes.fromhex("2c")+struct.pack("<HHHHB",0,0,64,64,0)+bytes([2])+blocks
    frame2=bytes.fromhex("2c")+struct.pack("<HHHHB",0,0,64,64,0x81)+bytes((0,0,0,*alt,0,0,0,0,0,0))+bytes([2])+blocks
    return header+loop+gce+frame+gce+frame2+b";"

def partial(e):
    return discord.PartialEmoji(name=e.name,id=e.id,animated=e.animated)

def star_key(name,prefix):
    for i in range(1,6):
        for filled in (True,False):
            if name==f"{prefix}_{'full' if filled else 'empty'}_{i}":
                return i,filled
    return None

async def guild_stars(message):
    guild=message.guild
    if guild.id in gif_cache:
        return gif_cache[guild.id]
    async with emoji_lock:
        if guild.id in gif_cache:
            return gif_cache[guild.id]
        all_emojis=await guild.fetch_emojis()
        existing={star_key(e.name,"abyss_gif_rating"):e for e in all_emojis
                  if e.animated and star_key(e.name,"abyss_gif_rating")}
        missing=[(i,f) for i in range(1,6) for f in (True,False) if (i,f) not in existing]
        free=guild.emoji_limit-sum(e.animated for e in all_emojis)
        if len(missing)>free:
            raise RuntimeError(f"GIF emoji slots insufficient: {free}/{len(missing)}")
        images={}
        for i,filled in missing:
            if filled not in images:
                images[filled]=await asyncio.to_thread(star_gif,filled)
            e=await guild.create_custom_emoji(name=f"abyss_gif_rating_{'full' if filled else 'empty'}_{i}",image=images[filled],reason="Message rating fallback")
            if not e.animated:
                # Delete only the newly created emoji if Discord classified it incorrectly.
                await e.delete(reason="GIF rating emoji must be animated")
                raise RuntimeError("Discord classified GIF as static")
            existing[i,filled]=e
        gif_cache[guild.id]=existing
        return existing

class RatingStageError(Exception):
    def __init__(self,stage,cause):
        self.stage,self.cause=stage,cause
        super().__init__(f"{stage}: HTTP {cause.status}, 코드 {cause.code}")

async def stage(name, operation):
    try:
        return await operation
    except discord.HTTPException as exc:
        logging.warning("RATING_STAGE_FAILURE stage=%s status=%s code=%s",name,exc.status,exc.code)
        raise RatingStageError(name,exc) from exc

def compatibility_error(exc):
    # Unknown emoji or emoji-specific validation only. Missing Access and
    # Missing Permissions are never evidence of emoji incompatibility.
    return exc.code in (10014, 50035)

def owned_rating_reactions(message):
    return [r.emoji for r in message.reactions if r.me and
            (str(r.emoji) in MARKERS or star_key(getattr(r.emoji,"name",""),"abyss_rating")
             or star_key(getattr(r.emoji,"name",""),"abyss_gif_rating"))]

def emoji_key(emoji):
    return getattr(emoji,"id",None) or str(emoji)

async def apply_stars(target,bot,original,emojis,rounded):
    desired=[partial(emojis[i,i<=rounded]) for i in range(1,6)]
    previous=owned_rating_reactions(original)
    before={emoji_key(e) for e in previous}
    added=[]
    try:
        # Verify every new reaction before removing any existing rating.
        for emoji in desired:
            await target.add_reaction(emoji)
            if emoji_key(emoji) not in before:
                added.append(emoji)
    except discord.HTTPException:
        for emoji in added:
            try: await remove_own(target,emoji,bot.user)
            except discord.HTTPException: logging.warning("RATING_ROLLBACK_FAILED")
        raise
    # If already in the correct order, no changes are needed.
    current=await target.fetch()
    expected=[emoji_key(e) for e in desired]
    actual=[emoji_key(e) for e in owned_rating_reactions(current)]
    if actual==expected:
        return
    # Keep old reactions until new set has been verified; then rebuild order.
    for emoji in owned_rating_reactions(current):
        await remove_own(target,emoji,bot.user)
    try:
        for emoji in desired:
            await target.add_reaction(emoji)
    except discord.HTTPException:
        # Best-effort restore previously visible ratings.
        for emoji in previous:
            try: await target.add_reaction(emoji)
            except discord.HTTPException: logging.warning("RATING_RESTORE_FAILED")
        raise

async def publish_rating(message, bot, n, avg):
    channel=bot.get_channel(message.channel.id)
    if channel is None or not hasattr(channel,"get_partial_message"):
        channel=bot.get_partial_messageable(message.channel.id,guild_id=message.guild.id)
    target=channel.get_partial_message(message.id)
    original=await stage("원본 채널 접근 확인",target.fetch())
    if not n:
        for emoji in owned_rating_reactions(original):
            await stage("별 반응 제거",remove_own(target,emoji,bot.user))
        return
    rounded=min(5,max(1,int(avg+0.5)))
    # Recheck app emoji on every rating, without a guild-wide failure cache.
    try:
        emojis=await application_stars(bot,target,rounded)
        await apply_stars(target,bot,original,emojis,rounded)
    except discord.HTTPException as exc:
        if not compatibility_error(exc):
            raise RatingStageError("앱 별 반응 또는 접근",exc) from exc
        logging.warning("RATING_APP_COMPATIBILITY_FAILURE status=%s code=%s",exc.status,exc.code)
    else:
        logging.info("RATING_APPLICATION_MODE_VERIFIED")
        return
    # Only an emoji-specific API failure permits GIF provisioning.
    emojis=await stage("서버 GIF 이모지 등록",guild_stars(message))
    original=await stage("원본 채널 접근 재확인",target.fetch())
    await stage("GIF 별 반응 추가",apply_stars(target,bot,original,emojis,rounded))
    logging.info("RATING_GIF_FALLBACK_VERIFIED")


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
                    except RatingStageError as exc:
                        note=f"\n별점 저장 완료 · {exc}"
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
