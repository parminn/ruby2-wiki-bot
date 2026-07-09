import discord
from discord.ext import commands
import aiohttp
import asyncio
import json
import os
import io

# ─── AYARLAR ────────────────────────────────────────────────────────────────
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")

MAPPINGS_FILE = "copy_mappings.json"
# { kaynak_forum_id: hedef_forum_id }
FORUM_MAPPINGS: dict[int, int] = {}

MAX_FILE_SIZE = 24 * 1024 * 1024  # 25MB Discord limiti (biraz pay birak)

# Metin degistirme kurallari: (aranan, yeni)
TEXT_REPLACEMENTS = [
    ("Alpar2", "Ruby2"),
    ("alpar2", "ruby2"),
    ("ALPAR2", "RUBY2"),
]

# Konu acilirken ilk mesajdaki GIF'in yerini alacak dosya
# Botu calistirdigin klasore "TL.gif" koy, ya da tam yol ver:
REPLACEMENT_GIF_PATH = r"C:\Users\oo\Desktop\bot2\TL.gif"


def apply_replacements(text: str) -> str:
    if not text:
        return text
    for old_word, new_word in TEXT_REPLACEMENTS:
        text = text.replace(old_word, new_word)
    return clean_emojis(text)


def clean_emojis(text: str) -> str:
    """Custom (nitro/sunucuya ozel) emojileri kaldirir. Standart unicode emojiler kalir."""
    if not text:
        return text
    import re
    # Animasyonlu custom emoji: <a:isim:123456>
    text = re.sub(r"<a:[A-Za-z0-9_]+:\d+>", "", text)
    # Statik custom emoji: <:isim:123456>
    text = re.sub(r"<:[A-Za-z0-9_]+:\d+>", "", text)
    # Fazla bosluk temizle
    text = re.sub(r" {2,}", " ", text)
    return text.strip()

# ─────────────────────────────────────────────────────────────────────────────

def load_mappings():
    global FORUM_MAPPINGS
    if os.path.exists(MAPPINGS_FILE):
        with open(MAPPINGS_FILE, "r") as f:
            raw = json.load(f)
            FORUM_MAPPINGS = {int(k): int(v) for k, v in raw.items()}

def save_mappings():
    with open(MAPPINGS_FILE, "w") as f:
        json.dump({str(k): v for k, v in FORUM_MAPPINGS.items()}, f, indent=2)

intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True

bot = commands.Bot(command_prefix="!", intents=intents)


# ─── DOSYA İNDİR ─────────────────────────────────────────────────────────────
def split_message(text: str, limit: int = 1990) -> list:
    """Metni Discord'un 2000 karakter limitine gore parcalara boler."""
    if not text or len(text) <= limit:
        return [text] if text else []
    parts = []
    while len(text) > limit:
        # Satir kirinda bol, yoksa boslukta, yoksa zorla kes
        split_at = text.rfind("\n", 0, limit)
        if split_at == -1:
            split_at = text.rfind(" ", 0, limit)
        if split_at == -1:
            split_at = limit
        parts.append(text[:split_at].strip())
        text = text[split_at:].strip()
    if text:
        parts.append(text)
    return parts


async def download_attachment(attachment: discord.Attachment) -> discord.File | None:
    """Bir eki indirir. Boyut limitini asarsa None doner."""
    if attachment.size > MAX_FILE_SIZE:
        print(f"[Uyari] Dosya cok buyuk, atlanıyor: {attachment.filename} ({attachment.size // 1024 // 1024}MB)")
        return None
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(attachment.url) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    return discord.File(fp=io.BytesIO(data), filename=attachment.filename)
    except Exception as e:
        print(f"[Hata] {attachment.filename} indirilemedi: {e}")
    return None


async def download_all_attachments(message: discord.Message, replace_gif: bool = False) -> tuple[list[discord.File], list[str]]:
    """
    Mesajdaki tum ekleri indirir.
    replace_gif=True ise GIF ekler TL.gif ile degistirilir.
    Doner: (indirilen_dosyalar, buyuk_dosya_linkleri)
    """
    files = []
    skipped_links = []
    gif_replaced = False  # Ilk GIF'i bir kez degistir

    for att in message.attachments:
        # GIF degistirme
        if replace_gif and not gif_replaced and att.filename.lower().endswith(".gif"):
            if os.path.exists(REPLACEMENT_GIF_PATH):
                try:
                    files.append(discord.File(REPLACEMENT_GIF_PATH, filename="TL.gif"))
                    gif_replaced = True
                    print(f"[GIF] '{att.filename}' -> TL.gif ile degistirildi")
                except Exception as e:
                    print(f"[Hata] TL.gif yuklenemedi: {e}")
            else:
                print(f"[Uyari] TL.gif bulunamadi: {REPLACEMENT_GIF_PATH}")
            continue  # Orijinal GIF'i ekleme

        if att.size > MAX_FILE_SIZE:
            skipped_links.append(f"[{att.filename}]({att.url}) *(boyut limiti asıldı)*")
            continue
        f = await download_attachment(att)
        if f:
            files.append(f)

    return files, skipped_links


# ─── TEK THREAD KOPYALA ──────────────────────────────────────────────────────
async def copy_thread(source_thread: discord.Thread, target_forum: discord.ForumChannel) -> discord.Thread | None:
    """Bir thread'i tum mesajlari, resimleri ve videolarıyla kopyalar."""

    # Thread basligina degistirme uygula
    thread_name = apply_replacements(source_thread.name)

    # Tum mesajlari topla
    messages = []
    try:
        async for msg in source_thread.history(oldest_first=True, limit=None):
            messages.append(msg)
    except discord.Forbidden:
        print(f"[Hata] {source_thread.name} okunamadi (yetki yok)")
        return None

    # İlk mesaj
    first_msg = messages[0] if messages else None
    first_content = ""
    first_files = []
    first_skipped = []

    if first_msg:
        first_content = apply_replacements(first_msg.content or "")
        first_files, first_skipped = await download_all_attachments(first_msg, replace_gif=True)

        # Eger ilk mesajda hic GIF yoksa yine de TL.gif'i ekle
        has_gif = any(a.filename.lower().endswith(".gif") for a in first_msg.attachments)
        if not has_gif and os.path.exists(REPLACEMENT_GIF_PATH):
            try:
                first_files.insert(0, discord.File(REPLACEMENT_GIF_PATH, filename="TL.gif"))
                print("[GIF] Ilk mesajda GIF yoktu, TL.gif eklendi")
            except Exception as e:
                print(f"[Hata] TL.gif eklenemedi: {e}")

    # Limit asilmis dosyalar icin link ekle
    if first_skipped:
        first_content += "\n\n" + "\n".join(first_skipped)

    # Thread ac
    try:
        # İlk mesaj parcalara bolunuyor
        first_parts = split_message(first_content) if first_content else []
        opening_content = first_parts[0] if first_parts else "\u200b"

        create_kwargs = {
            "name": thread_name,
            "content": opening_content,
        }
        if first_files:
            create_kwargs["files"] = first_files

        new_thread, _ = await target_forum.create_thread(**create_kwargs)

        # Ilk mesajin geri kalan parcalarini gonder
        for part in first_parts[1:]:
            if part.strip():
                await new_thread.send(content=part)
                await asyncio.sleep(0.5)
    except discord.HTTPException as e:
        print(f"[Hata] Thread acilamadi '{source_thread.name}': {e}")
        return None

    # Geri kalan mesajlari gonder
    for msg in messages[1:]:
        content = apply_replacements(msg.content or "")
        files, skipped = await download_all_attachments(msg)

        if skipped:
            content += "\n\n" + "\n".join(skipped)

        # Hic icerik yoksa atla
        if not content and not files and not msg.embeds:
            continue

        send_kwargs = {}
        if content:
            send_kwargs["content"] = content
        if files:
            send_kwargs["files"] = files
        if msg.embeds:
            send_kwargs["embeds"] = msg.embeds[:10]  # max 10 embed

        try:
            await new_thread.send(**send_kwargs)
        except discord.HTTPException as e:
            print(f"[Hata] Mesaj gonderilemedi: {e}")

        await asyncio.sleep(0.8)  # rate limit

    print(f"[OK] '{source_thread.name}' kopyalandi -> #{target_forum.name}")
    return new_thread


# ─── OTOMATİK: YENİ THREAD ───────────────────────────────────────────────────
@bot.event
async def on_thread_create(thread: discord.Thread):
    """Kaynak forumda yeni konu acilinca otomatik kopyalar."""
    parent = thread.parent
    if not isinstance(parent, discord.ForumChannel):
        return
    if parent.id not in FORUM_MAPPINGS:
        return

    target_forum = bot.get_channel(FORUM_MAPPINGS[parent.id])
    if not isinstance(target_forum, discord.ForumChannel):
        return

    await asyncio.sleep(3)  # Thread tam olusana kadar bekle
    await copy_thread(thread, target_forum)


# ─── !forumkur ────────────────────────────────────────────────────────────────
@bot.command(name="forumkur")
@commands.has_permissions(administrator=True)
async def forum_setup(ctx: commands.Context):
    """
    Kaynak ve hedef forumu ayarlar.
    Bot her iki sunucuda da bulunmalidir.
    """
    def check(m):
        return m.author == ctx.author and m.channel == ctx.channel

    await ctx.reply(
        "**Forum Kopyalama Kurulumu**\n\n"
        "Kaynak forumun ID'sini yaz:\n"
        "*(Discord'da kanalda sag tıkla → ID'yi Kopyala)*"
    )

    try:
        msg = await bot.wait_for("message", check=check, timeout=60)
        kaynak_id = int(msg.content.strip())
        kaynak = bot.get_channel(kaynak_id)
    except (ValueError, asyncio.TimeoutError):
        await ctx.reply("Gecersiz giris veya zaman asimi.")
        return

    if not isinstance(kaynak, discord.ForumChannel):
        await ctx.reply(
            f"ID `{kaynak_id}` bir forum kanali degil ya da bot o sunucuda degil.\n"
            "Bot her iki sunucuya da ekli olmalidir."
        )
        return

    await ctx.reply(
        f"Kaynak: **{kaynak.name}** ({kaynak.guild.name})\n\n"
        "Hedef forumun ID'sini yaz:"
    )

    try:
        msg = await bot.wait_for("message", check=check, timeout=60)
        hedef_id = int(msg.content.strip())
        hedef = bot.get_channel(hedef_id)
    except (ValueError, asyncio.TimeoutError):
        await ctx.reply("Gecersiz giris veya zaman asimi.")
        return

    if not isinstance(hedef, discord.ForumChannel):
        await ctx.reply(
            f"ID `{hedef_id}` bir forum kanali degil ya da bot o sunucuda degil.\n"
            "Bot her iki sunucuya da ekli olmalidir."
        )
        return

    if kaynak_id == hedef_id:
        await ctx.reply("Kaynak ve hedef ayni olamaz.")
        return

    FORUM_MAPPINGS[kaynak_id] = hedef_id
    save_mappings()

    await ctx.reply(
        f"**Esleme kaydedildi!**\n"
        f"Kaynak: **{kaynak.name}** ({kaynak.guild.name})\n"
        f"Hedef: **{hedef.name}** ({hedef.guild.name})\n\n"
        f"Yeni konular otomatik kopyalanacak.\n"
        f"Mevcut konularin hepsini kopyalamak icin `!tumunukopyala` yazin."
    )


# ─── !tumunukopyala ───────────────────────────────────────────────────────────
@bot.command(name="tumunukopyala", aliases=["hepsini", "toplu"])
@commands.has_permissions(administrator=True)
async def copy_all(ctx: commands.Context):
    """Kaynak forumdaki TUM konulari (aktif + arsivlenmis) kopyalar."""

    mapped = []
    for src_id, dst_id in FORUM_MAPPINGS.items():
        s = bot.get_channel(src_id)
        d = bot.get_channel(dst_id)
        if isinstance(s, discord.ForumChannel) and isinstance(d, discord.ForumChannel):
            mapped.append((s, d))

    if not mapped:
        await ctx.reply("Once `!forumkur` ile esleme tanimlayin.")
        return

    def check(m):
        return m.author == ctx.author and m.channel == ctx.channel

    if len(mapped) == 1:
        src_forum, dst_forum = mapped[0]
    else:
        liste = "\n".join(f"`{i+1}` - {s.name} ({s.guild.name}) -> {d.name} ({d.guild.name})"
                          for i, (s, d) in enumerate(mapped))
        await ctx.reply(f"Hangi eslemeyi kopyalamak istiyorsunuz?\n{liste}")
        try:
            msg = await bot.wait_for("message", check=check, timeout=30)
            src_forum, dst_forum = mapped[int(msg.content.strip()) - 1]
        except (ValueError, IndexError, asyncio.TimeoutError):
            await ctx.reply("Gecersiz giris.")
            return

    # Aktif + arsivlenmis thread'leri topla
    all_threads = list(src_forum.threads)
    try:
        async for t in src_forum.archived_threads(limit=None):
            all_threads.append(t)
    except Exception as e:
        print(f"[Uyari] Arsiv okunamadi: {e}")

    if not all_threads:
        await ctx.reply(f"`{src_forum.name}` forumunda konu bulunamadi.")
        return

    durum = await ctx.reply(
        f"**{len(all_threads)} konu** kopyalanıyor...\n"
        f"{src_forum.name} ({src_forum.guild.name}) → {dst_forum.name} ({dst_forum.guild.name})\n"
        f"Resimler ve videolar da dahil. Bu islem biraz surebilir."
    )

    basarili = 0
    for i, thread in enumerate(all_threads):
        try:
            result = await copy_thread(thread, dst_forum)
            if result:
                basarili += 1
        except Exception as e:
            print(f"[Hata] {thread.name}: {e}")

        if (i + 1) % 5 == 0:
            try:
                await durum.edit(content=f"Ilerleme: {i+1}/{len(all_threads)} konu islendi...")
            except Exception:
                pass

        await asyncio.sleep(2)

    await durum.edit(
        content=f"**Tamamlandi!**\n"
                f"{basarili}/{len(all_threads)} konu `{dst_forum.name}` forumuna kopyalandi."
    )


# ─── !kopyala — Tek thread ───────────────────────────────────────────────────
@bot.command(name="kopyala")
@commands.has_permissions(manage_channels=True)
async def copy_single(ctx: commands.Context, thread_id: str = None):
    """Tek bir thread'i kopyalar. Thread icinde ya da ID vererek calistirin."""
    tid = None
    if thread_id:
        try:
            tid = int(thread_id)
        except ValueError:
            await ctx.reply("Gecersiz thread ID.")
            return

    thread = bot.get_channel(tid) if tid else (
        ctx.channel if isinstance(ctx.channel, discord.Thread) else None
    )

    if not isinstance(thread, discord.Thread):
        await ctx.reply("Bir thread icinde calistirin ya da `!kopyala <thread_id>` kullanin.")
        return

    parent = thread.parent
    if not isinstance(parent, discord.ForumChannel) or parent.id not in FORUM_MAPPINGS:
        await ctx.reply("Bu forum icin esleme yok. Once `!forumkur` calistirin.")
        return

    dst_forum = bot.get_channel(FORUM_MAPPINGS[parent.id])
    if not isinstance(dst_forum, discord.ForumChannel):
        await ctx.reply("Hedef forum bulunamadi.")
        return

    msg = await ctx.reply(f"Kopyalaniyor (resimler ve videolar dahil)...")
    new_thread = await copy_thread(thread, dst_forum)

    if new_thread:
        await msg.edit(content=f"Kopyalandi! -> {new_thread.jump_url}")
    else:
        await msg.edit(content="Hata olustu.")


# ─── !eslemeler ───────────────────────────────────────────────────────────────
@bot.command(name="eslemeler")
@commands.has_permissions(administrator=True)
async def list_mappings(ctx: commands.Context):
    if not FORUM_MAPPINGS:
        await ctx.reply("Esleme yok. `!forumkur` ile ekleyin.")
        return
    lines = []
    for src_id, dst_id in FORUM_MAPPINGS.items():
        src = bot.get_channel(src_id)
        dst = bot.get_channel(dst_id)
        src_str = f"{src.name} ({src.guild.name})" if src else f"ID:{src_id}"
        dst_str = f"{dst.name} ({dst.guild.name})" if dst else f"ID:{dst_id}"
        lines.append(f"- **{src_str}** → **{dst_str}**")
    await ctx.reply("**Aktif eslemeler:**\n" + "\n".join(lines))


# ─── !eslemesil ───────────────────────────────────────────────────────────────
@bot.command(name="eslemesil")
@commands.has_permissions(administrator=True)
async def remove_mapping(ctx: commands.Context):
    if not FORUM_MAPPINGS:
        await ctx.reply("Silinecek esleme yok.")
        return
    items = list(FORUM_MAPPINGS.items())
    lines = []
    for i, (src_id, dst_id) in enumerate(items):
        src = bot.get_channel(src_id)
        dst = bot.get_channel(dst_id)
        src_str = f"{src.name} ({src.guild.name})" if src else f"ID:{src_id}"
        dst_str = f"{dst.name} ({dst.guild.name})" if dst else f"ID:{dst_id}"
        lines.append(f"`{i+1}` - {src_str} → {dst_str}")
    await ctx.reply("Hangi eslemeyi silmek istiyorsunuz?\n" + "\n".join(lines))

    def check(m):
        return m.author == ctx.author and m.channel == ctx.channel

    try:
        msg = await bot.wait_for("message", check=check, timeout=30)
        del FORUM_MAPPINGS[items[int(msg.content.strip()) - 1][0]]
        save_mappings()
        await ctx.reply("Silindi.")
    except (ValueError, IndexError, asyncio.TimeoutError):
        await ctx.reply("Gecersiz giris.")


# ─── !komut ───────────────────────────────────────────────────────────────────
@bot.command(name="komut", aliases=["komutlar", "yardim"])
async def komutlar(ctx: commands.Context):
    await ctx.reply(
        "**Forum Kopyalama Bot - Komutlar**\n\n"
        "`!forumkur`\n"
        "Kaynak ve hedef forum kanallarini ayarlar. Bot her iki sunucuda da olmalidir. "
        "Sadece **Yonetici** kullanabilir.\n\n"
        "`!tumunukopyala` (alias: `!hepsini`, `!toplu`)\n"
        "Kaynak forumdaki TUM konulari (aktif + arsivlenmis) resim ve videolarıyla "
        "birlikte hedef foruma kopyalar. Sadece **Yonetici** kullanabilir.\n\n"
        "`!kopyala`\n"
        "Icinde bulunulan thread'i ya da `!kopyala <thread_id>` ile belirtilen "
        "thread'i tek seferlik kopyalar. **Kanalları Yönet** izni gerekir.\n\n"
        "`!eslemeler`\n"
        "Tanimli tum forum eslemelerini listeler. Sadece **Yonetici** kullanabilir.\n\n"
        "`!eslemesil`\n"
        "Bir eslemeyi siler. Sadece **Yonetici** kullanabilir.\n\n"
        "`!komut` (alias: `!komutlar`, `!yardim`, `!help`)\n"
        "Bu yardim mesajini gosterir."
    )


# ─── BOT HAZIR ───────────────────────────────────────────────────────────────
@bot.event
async def on_ready():
    load_mappings()
    print(f"Bot hazir: {bot.user}")
    print(f"Yuklenen esleme: {len(FORUM_MAPPINGS)}")
    print(f"Sunucular: {[g.name for g in bot.guilds]}")

    # Durum: "Ruby2 oynuyor" + durum mesaji
    await bot.change_presence(
        status=discord.Status.online,
        activity=discord.Activity(
            type=discord.ActivityType.playing,
            name=" Ruby2 FreeWin 10.07.2026!"
        )
    )


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.reply("Bu komut icin Yonetici iznine ihtiyaciniz var.")
    elif isinstance(error, commands.CommandNotFound):
        pass
    else:
        print(f"[Hata] {error}")


if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)