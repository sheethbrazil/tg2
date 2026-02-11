import os
import re
import json
import time
import random
import datetime
from dataclasses import dataclass
from collections import defaultdict, deque

import discord
from discord.ext import commands


# =========================
# Load config
# =========================
with open("config.json", "r", encoding="utf-8") as f:
    CFG = json.load(f)

TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN is missing. Add it in Railway -> Variables.")

GUILD_ID = int(CFG["GUILD_ID"])

WELCOME_CHANNEL_ID = int(CFG["WELCOME_CHANNEL_ID"])
SUGGESTIONS_CHANNEL_ID = int(CFG["SUGGESTIONS_CHANNEL_ID"])

WELCOME_CHAT_CHANNEL_ID = int(CFG.get("WELCOME_CHAT_CHANNEL_ID", 0))
WELCOME_RULES_CHANNEL_ID = int(CFG.get("WELCOME_RULES_CHANNEL_ID", 0))
WELCOME_SUPPORT_CHANNEL_ID = int(CFG.get("WELCOME_SUPPORT_CHANNEL_ID", 0))

AUTO_ROLES = [int(x) for x in CFG.get("AUTO_ROLES", [])]
ADMIN_ROLE_ID = int(CFG["ADMIN_ROLE_ID"])

EMBED_COLOR_HEX = str(CFG.get("EMBED_COLOR_HEX", "#f1c95e")).strip().lstrip("#")
EMBED_COLOR = int(EMBED_COLOR_HEX, 16) if re.fullmatch(r"[0-9a-fA-F]{6}", EMBED_COLOR_HEX) else 0xF1C95E

ANTISPAM_MAX = int(CFG["ANTISPAM"]["MAX_MESSAGES"])
ANTISPAM_WINDOW = int(CFG["ANTISPAM"]["WINDOW_SECONDS"])
ANTISPAM_TIMEOUT = int(CFG["ANTISPAM"]["TIMEOUT_SECONDS"])

REPEAT_LIMIT = int(CFG["REPEAT_SPAM"]["SAME_MESSAGE_LIMIT"])
REPEAT_WINDOW = int(CFG["REPEAT_SPAM"]["WINDOW_SECONDS"])
REPEAT_TIMEOUT = int(CFG["REPEAT_SPAM"]["TIMEOUT_SECONDS"])

BLOCK_LINKS = bool(CFG.get("BLOCK_LINKS", True))

BAD_WORDS = [w.strip().lower() for w in CFG.get("BAD_WORDS", []) if w.strip()]

TEMPVOICE_CREATE_CHANNEL_ID = int(CFG["TEMPVOICE_CREATE_CHANNEL_ID"])

OPTIONS_CHANNEL_ID = int(CFG["OPTIONS_CHANNEL_ID"])
PANEL_IMAGE_URL = str(CFG.get("PANEL_IMAGE_URL", "")).strip()

MEMBER_COUNT_CHANNEL_ID = int(CFG["MEMBER_COUNT_CHANNEL_ID"])
BOT_COUNT_CHANNEL_ID = int(CFG["BOT_COUNT_CHANNEL_ID"])
COUNTER_MEMBERS_PREFIX = str(CFG.get("COUNTER_MEMBERS_PREFIX", "👥・الأعضاء")).strip()
COUNTER_BOTS_PREFIX = str(CFG.get("COUNTER_BOTS_PREFIX", "🤖・البوتات")).strip()

MENTION_TEXTS = [
    "حد ناداني 🤔",
    "هاا؟ مين يناديني 😅",
    "أنا هنا! وش تبي؟ 👀",
    "سمعت منشن… خير؟ 😎"
]

LINK_RE = re.compile(r"(https?://|www\.|discord\.gg/|discord\.com/invite/)", re.IGNORECASE)


# =========================
# Bot setup
# =========================
intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)


# =========================
# Helpers
# =========================
def is_admin_member(member: discord.Member) -> bool:
    return any(r.id == ADMIN_ROLE_ID for r in member.roles)

def is_admin_user(user: discord.abc.User) -> bool:
    return isinstance(user, discord.Member) and is_admin_member(user)

def contains_bad_word(text: str) -> bool:
    t = (text or "").lower()
    return any(w in t for w in BAD_WORDS)

def extract_id(text: str) -> int | None:
    ids = re.findall(r"\d{15,25}", str(text))
    return int(ids[0]) if ids else None

async def safe_send(channel: discord.abc.Messageable, content=None, embed=None, view=None):
    try:
        return await channel.send(content=content, embed=embed, view=view)
    except Exception:
        return None

async def safe_delete(msg: discord.Message):
    try:
        await msg.delete()
    except Exception:
        pass

async def safe_dm(user: discord.abc.User, content: str):
    try:
        await user.send(content)
    except Exception:
        pass

async def apply_timeout(member: discord.Member, seconds: int, reason: str):
    try:
        until = discord.utils.utcnow() + datetime.timedelta(seconds=seconds)
        await member.timeout(until, reason=reason)
    except Exception:
        pass


# =========================
# Counters
# =========================
async def update_counters(guild: discord.Guild):
    members_total = guild.member_count or len(guild.members)
    bots_total = sum(1 for m in guild.members if m.bot)

    mem_ch = guild.get_channel(MEMBER_COUNT_CHANNEL_ID)
    bot_ch = guild.get_channel(BOT_COUNT_CHANNEL_ID)

    try:
        if mem_ch and hasattr(mem_ch, "edit"):
            await mem_ch.edit(name=f"{COUNTER_MEMBERS_PREFIX}・{members_total}")
    except Exception:
        pass

    try:
        if bot_ch and hasattr(bot_ch, "edit"):
            await bot_ch.edit(name=f"{COUNTER_BOTS_PREFIX}・{bots_total}")
    except Exception:
        pass


# =========================
# Anti-spam
# =========================
user_msgs = defaultdict(lambda: deque())              # flood control
user_last_texts = defaultdict(lambda: deque())        # repeated message control


# =========================
# Temp Voice
# =========================
@dataclass
class TempVoiceInfo:
    owner_id: int
    voice_id: int

tempvoices: dict[int, TempVoiceInfo] = {}
owner_to_voice: dict[int, int] = {}

def get_owned_voice(guild: discord.Guild, user_id: int) -> discord.VoiceChannel | None:
    vid = owner_to_voice.get(user_id)
    if not vid:
        return None
    ch = guild.get_channel(vid)
    return ch if isinstance(ch, discord.VoiceChannel) else None

def is_owner_or_admin(member: discord.Member, voice: discord.VoiceChannel) -> bool:
    info = tempvoices.get(voice.id)
    if not info:
        return False
    return member.id == info.owner_id or is_admin_member(member)

async def create_temp_voice_for(member: discord.Member):
    guild = member.guild
    create_ch = guild.get_channel(TEMPVOICE_CREATE_CHANNEL_ID)
    category = create_ch.category if isinstance(create_ch, discord.VoiceChannel) and create_ch.category else None

    admin_role = guild.get_role(ADMIN_ROLE_ID)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False),
        member: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True)
    }
    if admin_role:
        overwrites[admin_role] = discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True)

    voice = await guild.create_voice_channel(
        name=f"🔊・{member.display_name}",
        category=category,
        overwrites=overwrites,
        user_limit=0,
        reason="Temp voice created"
    )

    tempvoices[voice.id] = TempVoiceInfo(owner_id=member.id, voice_id=voice.id)
    owner_to_voice[member.id] = voice.id

    try:
        await member.move_to(voice, reason="Move to temp voice")
    except Exception:
        pass

async def cleanup_voice_if_empty(guild: discord.Guild, voice: discord.VoiceChannel):
    if voice.id not in tempvoices:
        return
    if len(voice.members) > 0:
        return

    info = tempvoices.pop(voice.id, None)
    try:
        await voice.delete(reason="Temp voice empty cleanup")
    except Exception:
        pass
    if info and owner_to_voice.get(info.owner_id) == voice.id:
        owner_to_voice.pop(info.owner_id, None)


# =========================
# Suggestions (toggle vote)
# =========================
class SuggestionView(discord.ui.View):
    """
    Voting rules:
    - user can vote once, BUT can switch vote (agree <-> disagree)
    """
    def __init__(self, author_id: int):
        super().__init__(timeout=None)
        self.author_id = author_id
        self.up = 0
        self.down = 0
        self.user_vote: dict[int, str] = {}  # user_id -> "up"/"down"

    def _render(self, embed: discord.Embed):
        embed.clear_fields()
        embed.add_field(name="✅ موافق", value=str(self.up), inline=True)
        embed.add_field(name="❌ غير موافق", value=str(self.down), inline=True)
        embed.add_field(name="🧾 صاحب الاقتراح", value=f"<@{self.author_id}>", inline=False)
        return embed

    async def _edit(self, interaction: discord.Interaction):
        msg = interaction.message
        if not msg or not msg.embeds:
            return
        embed = msg.embeds[0]
        self._render(embed)
        await msg.edit(embed=embed, view=self)

    def _apply_vote(self, user_id: int, new_vote: str):
        prev = self.user_vote.get(user_id)
        if prev == new_vote:
            # pressing same vote again => do nothing
            return False

        # remove previous
        if prev == "up":
            self.up = max(0, self.up - 1)
        elif prev == "down":
            self.down = max(0, self.down - 1)

        # add new
        if new_vote == "up":
            self.up += 1
        else:
            self.down += 1

        self.user_vote[user_id] = new_vote
        return True

    @discord.ui.button(label="✅ موافق", style=discord.ButtonStyle.success, custom_id="sug_up")
    async def up_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        changed = self._apply_vote(interaction.user.id, "up")
        if not changed:
            return await interaction.response.send_message("صوتك موجود بالفعل ✅", ephemeral=True)
        await interaction.response.defer()
        await self._edit(interaction)

    @discord.ui.button(label="❌ غير موافق", style=discord.ButtonStyle.danger, custom_id="sug_down")
    async def down_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        changed = self._apply_vote(interaction.user.id, "down")
        if not changed:
            return await interaction.response.send_message("صوتك موجود بالفعل ❌", ephemeral=True)
        await interaction.response.defer()
        await self._edit(interaction)

    @discord.ui.button(label="👑 قبول", style=discord.ButtonStyle.primary, custom_id="sug_accept")
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_admin_user(interaction.user):
            return await interaction.response.send_message("هذا الزر للإدارة فقط.", ephemeral=True)

        if interaction.guild:
            author = interaction.guild.get_member(self.author_id)
            if author:
                await safe_dm(author, "✅ تم **قبول** اقتراحك من الإدارة. شكراً لك!")

        msg = interaction.message
        if msg and msg.embeds:
            embed = msg.embeds[0]
            embed.title = "💡 اقتراح ✅ (مقبول)"
            await msg.edit(embed=embed, view=self)

        await interaction.response.send_message("تم القبول ✅", ephemeral=True)

    @discord.ui.button(label="🚫 رفض", style=discord.ButtonStyle.secondary, custom_id="sug_reject")
    async def reject_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_admin_user(interaction.user):
            return await interaction.response.send_message("هذا الزر للإدارة فقط.", ephemeral=True)

        if interaction.guild:
            author = interaction.guild.get_member(self.author_id)
            if author:
                await safe_dm(author, "🚫 تم **رفض** اقتراحك من الإدارة. شكراً لمشاركتك!")

        msg = interaction.message
        if msg and msg.embeds:
            embed = msg.embeds[0]
            embed.title = "💡 اقتراح 🚫 (مرفوض)"
            await msg.edit(embed=embed, view=self)

        await interaction.response.send_message("تم الرفض 🚫", ephemeral=True)


# =========================
# Options Panel (Buttons موجودة)
# =========================
class RenameModal(discord.ui.Modal, title="الاسم"):
    new_name = discord.ui.TextInput(label="الاسم الجديد", placeholder="اكتب اسم", max_length=60)

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("داخل سيرفر فقط.", ephemeral=True)
        voice = get_owned_voice(interaction.guild, interaction.user.id)
        if not voice:
            return await interaction.response.send_message("ما عندك روم مؤقت. ادخل روم الإنشاء أول.", ephemeral=True)
        if not isinstance(interaction.user, discord.Member) or not is_owner_or_admin(interaction.user, voice):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)

        try:
            await voice.edit(name=str(self.new_name.value).strip())
            await interaction.response.send_message("✅ تم تغيير الاسم.", ephemeral=True)
        except Exception:
            await interaction.response.send_message("❌ ما قدرت (صلاحيات).", ephemeral=True)

class UserLimitModal(discord.ui.Modal, title="حد عدد الأعضاء"):
    limit = discord.ui.TextInput(label="اكتب رقم (0 = بدون حد)", placeholder="مثال: 5", max_length=3)

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("داخل سيرفر فقط.", ephemeral=True)
        voice = get_owned_voice(interaction.guild, interaction.user.id)
        if not voice:
            return await interaction.response.send_message("ما عندك روم مؤقت. ادخل روم الإنشاء أول.", ephemeral=True)
        if not isinstance(interaction.user, discord.Member) or not is_owner_or_admin(interaction.user, voice):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)

        try:
            n = int(str(self.limit.value).strip())
            if n < 0 or n > 99:
                return await interaction.response.send_message("حط رقم بين 0 و 99.", ephemeral=True)
            await voice.edit(user_limit=n)
            await interaction.response.send_message(f"✅ تم ضبط الحد: {n}", ephemeral=True)
        except Exception:
            await interaction.response.send_message("❌ ما قدرت.", ephemeral=True)

class TargetMemberModal(discord.ui.Modal):
    def __init__(self, title: str, action: str):
        super().__init__(title=title)
        self.action = action
        self.target = discord.ui.TextInput(label="اكتب ID العضو أو منشن", placeholder="مثال: 123... أو @user", required=True)
        self.add_item(self.target)

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("داخل سيرفر فقط.", ephemeral=True)

        voice = get_owned_voice(interaction.guild, interaction.user.id)
        if not voice:
            return await interaction.response.send_message("ما عندك روم مؤقت. ادخل روم الإنشاء أول.", ephemeral=True)

        if not isinstance(interaction.user, discord.Member) or not is_owner_or_admin(interaction.user, voice):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)

        tid = extract_id(self.target.value)
        if not tid:
            return await interaction.response.send_message("ID/منشن غير صحيح.", ephemeral=True)
        member = interaction.guild.get_member(tid)
        if not member:
            return await interaction.response.send_message("ما لقيت العضو.", ephemeral=True)

        try:
            if self.action == "trust":
                ow = voice.overwrites_for(member)
                ow.view_channel = True
                ow.connect = True
                await voice.set_permissions(member, overwrite=ow)
                return await interaction.response.send_message(f"✅ ثقة لـ {member.mention}.", ephemeral=True)

            if self.action == "untrust":
                ow = voice.overwrites_for(member)
                ow.view_channel = False
                ow.connect = False
                await voice.set_permissions(member, overwrite=ow)
                if member.voice and member.voice.channel and member.voice.channel.id == voice.id:
                    await member.move_to(None)
                return await interaction.response.send_message(f"✅ عدم ثقة لـ {member.mention}.", ephemeral=True)

            if self.action == "ban":
                ow = voice.overwrites_for(member)
                ow.view_channel = False
                ow.connect = False
                await voice.set_permissions(member, overwrite=ow)
                if member.voice and member.voice.channel and member.voice.channel.id == voice.id:
                    await member.move_to(None)
                return await interaction.response.send_message(f"✅ تم حظر {member.mention}.", ephemeral=True)

            if self.action == "unban":
                await voice.set_permissions(member, overwrite=None)
                return await interaction.response.send_message(f"✅ تم رفع الحظر عن {member.mention}.", ephemeral=True)

            if self.action == "kick":
                if member.voice and member.voice.channel and member.voice.channel.id == voice.id:
                    await member.move_to(None)
                    return await interaction.response.send_message(f"✅ تم طرد {member.mention}.", ephemeral=True)
                return await interaction.response.send_message("العضو مو داخل الروم.", ephemeral=True)

        except Exception:
            return await interaction.response.send_message("❌ ما قدرت (صلاحيات).", ephemeral=True)


class RegionSelect(discord.ui.Select):
    def __init__(self):
        opts = [
            discord.SelectOption(label="Auto", value="auto"),
            discord.SelectOption(label="Singapore", value="singapore"),
            discord.SelectOption(label="Japan", value="japan"),
            discord.SelectOption(label="India", value="india"),
            discord.SelectOption(label="Brazil", value="brazil"),
            discord.SelectOption(label="US East", value="us-east"),
            discord.SelectOption(label="US Central", value="us-central"),
            discord.SelectOption(label="US West", value="us-west"),
            discord.SelectOption(label="Sydney", value="sydney"),
            discord.SelectOption(label="Hong Kong", value="hongkong")
        ]
        super().__init__(placeholder="تغيير المنطقة", min_values=1, max_values=1, options=opts)

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("داخل سيرفر فقط.", ephemeral=True)

        voice = get_owned_voice(interaction.guild, interaction.user.id)
        if not voice:
            return await interaction.response.send_message("ما عندك روم مؤقت. ادخل روم الإنشاء أول.", ephemeral=True)

        if not isinstance(interaction.user, discord.Member) or not is_owner_or_admin(interaction.user, voice):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)

        val = self.values[0]
        rtc = None if val == "auto" else val
        try:
            await voice.edit(rtc_region=rtc)
            await interaction.response.send_message(f"✅ تم تغيير المنطقة: {val}", ephemeral=True)
        except Exception:
            await interaction.response.send_message("❌ ما قدرت أغير المنطقة.", ephemeral=True)

class RegionView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=60)
        self.add_item(RegionSelect())


class OptionsPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _need_voice(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message("داخل سيرفر فقط.", ephemeral=True)
            return None
        voice = get_owned_voice(interaction.guild, interaction.user.id)
        if not voice:
            await interaction.response.send_message("ما عندك روم مؤقت. ادخل روم الإنشاء أول.", ephemeral=True)
            return None
        if not isinstance(interaction.user, discord.Member) or not is_owner_or_admin(interaction.user, voice):
            await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)
            return None
        return voice

    @discord.ui.button(label="الاسم", style=discord.ButtonStyle.secondary, emoji="📋", row=0)
    async def b_name(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._need_voice(interaction):
            await interaction.response.send_modal(RenameModal())

    @discord.ui.button(label="حد عدد الأعضاء", style=discord.ButtonStyle.secondary, emoji="👥", row=0)
    async def b_limit(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._need_voice(interaction):
            await interaction.response.send_modal(UserLimitModal())

    @discord.ui.button(label="الخصوصية", style=discord.ButtonStyle.secondary, emoji="🛡️", row=0)
    async def b_priv(self, interaction: discord.Interaction, button: discord.ui.Button):
        voice = await self._need_voice(interaction)
        if not voice:
            return
        try:
            ow = voice.overwrites_for(interaction.guild.default_role)
            cur = ow.connect
            if cur is None:
                cur = True
            ow.view_channel = True
            ow.connect = (not cur)
            await voice.set_permissions(interaction.guild.default_role, overwrite=ow)
            state = "🔒 مقفل" if ow.connect is False else "🔓 مفتوح"
            await interaction.response.send_message(f"✅ الخصوصية: {state}", ephemeral=True)
        except Exception:
            await interaction.response.send_message("❌ ما قدرت.", ephemeral=True)

    @discord.ui.button(label="الثقـة", style=discord.ButtonStyle.secondary, emoji="🟢", row=0)
    async def b_trust(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._need_voice(interaction):
            await interaction.response.send_modal(TargetMemberModal("الثقة", "trust"))

    @discord.ui.button(label="عدم الثقة", style=discord.ButtonStyle.secondary, emoji="🔴", row=0)
    async def b_untrust(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._need_voice(interaction):
            await interaction.response.send_modal(TargetMemberModal("عدم الثقة", "untrust"))

    @discord.ui.button(label="دعوة", style=discord.ButtonStyle.secondary, emoji="📞", row=1)
    async def b_inv(self, interaction: discord.Interaction, button: discord.ui.Button):
        voice = await self._need_voice(interaction)
        if not voice:
            return
        try:
            inv = await voice.create_invite(max_age=3600, max_uses=0, unique=True, reason=f"Invite by {interaction.user}")
            await interaction.response.send_message(inv.url, ephemeral=True)
        except Exception:
            await interaction.response.send_message("❌ ما قدرت أسوي دعوة.", ephemeral=True)

    @discord.ui.button(label="طرد", style=discord.ButtonStyle.secondary, emoji="👢", row=1)
    async def b_kick(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._need_voice(interaction):
            await interaction.response.send_modal(TargetMemberModal("طرد", "kick"))

    @discord.ui.button(label="حظر", style=discord.ButtonStyle.secondary, emoji="🚫", row=1)
    async def b_ban(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._need_voice(interaction):
            await interaction.response.send_modal(TargetMemberModal("حظر", "ban"))

    @discord.ui.button(label="رفع الحظر", style=discord.ButtonStyle.secondary, emoji="🔓", row=1)
    async def b_unban(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._need_voice(interaction):
            await interaction.response.send_modal(TargetMemberModal("رفع الحظر", "unban"))

    @discord.ui.button(label="تغيير المنطقة", style=discord.ButtonStyle.secondary, emoji="🌍", row=1)
    async def b_region(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._need_voice(interaction):
            await interaction.response.send_message("اختر:", ephemeral=True, view=RegionView())

    @discord.ui.button(label="معلومات", style=discord.ButtonStyle.secondary, emoji="⚙️", row=2)
    async def b_info(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild:
            return await interaction.response.send_message("داخل سيرفر فقط.", ephemeral=True)

        voice = get_owned_voice(interaction.guild, interaction.user.id)
        if not voice:
            return await interaction.response.send_message("ما عندك روم مؤقت.", ephemeral=True)

        info = tempvoices.get(voice.id)
        owner_id = info.owner_id if info else interaction.user.id
        ow = voice.overwrites_for(interaction.guild.default_role)
        privacy = "مفتوح" if (ow.connect is not False) else "مقفل"

        txt = (
            f"🔊 {voice.mention}\n"
            f"👑 المالك: <@{owner_id}>\n"
            f"👥 الأعضاء: {len(voice.members)}\n"
            f"🔒 الخصوصية: {privacy}\n"
            f"🔢 الحد: {voice.user_limit}"
        )
        await interaction.response.send_message(txt, ephemeral=True)

    @discord.ui.button(label="حذف الروم", style=discord.ButtonStyle.danger, emoji="🗑️", row=2)
    async def b_del(self, interaction: discord.Interaction, button: discord.ui.Button):
        voice = await self._need_voice(interaction)
        if not voice:
            return
        vid = voice.id
        try:
            await voice.delete(reason=f"Deleted by {interaction.user}")
        except Exception:
            return await interaction.response.send_message("❌ ما قدرت أحذف.", ephemeral=True)

        info = tempvoices.pop(vid, None)
        if info and owner_to_voice.get(info.owner_id) == vid:
            owner_to_voice.pop(info.owner_id, None)

        await interaction.response.send_message("✅ تم حذف الروم.", ephemeral=True)


async def ensure_options_panel(guild: discord.Guild):
    ch = guild.get_channel(OPTIONS_CHANNEL_ID)
    if not isinstance(ch, discord.TextChannel):
        return

    # خلي لوحة وحدة فقط
    try:
        async for msg in ch.history(limit=50):
            if msg.author and bot.user and msg.author.id == bot.user.id:
                await msg.delete()
    except Exception:
        pass

    embed = discord.Embed(
        title="لوحة التحكم",
        description="الصورة فوق والأزرار تحت. ادخل روم الإنشاء عشان تشتغل الأزرار.",
        color=EMBED_COLOR
    )
    if PANEL_IMAGE_URL:
        embed.set_image(url=PANEL_IMAGE_URL)

    await safe_send(ch, embed=embed, view=OptionsPanel())


# =========================
# Remove old slash commands (clear app commands)
# =========================
async def clear_application_commands():
    # Clear guild + global commands (so / doesn't show from old versions)
    try:
        bot.tree.clear_commands(guild=discord.Object(id=GUILD_ID))
        await bot.tree.sync(guild=discord.Object(id=GUILD_ID))
    except Exception:
        pass
    try:
        bot.tree.clear_commands()
        await bot.tree.sync()
    except Exception:
        pass


# =========================
# Events
# =========================
@bot.event
async def on_ready():
    # keep persistent views
    try:
        bot.add_view(OptionsPanel())
        bot.add_view(SuggestionView(0))
    except Exception:
        pass

    # remove old / commands
    await clear_application_commands()

    g = bot.get_guild(GUILD_ID)
    if g:
        await ensure_options_panel(g)
        await update_counters(g)

    print(f"✅ Logged in as {bot.user} ({bot.user.id})")


@bot.event
async def on_member_join(member: discord.Member):
    # Auto roles
    for rid in AUTO_ROLES:
        role = member.guild.get_role(rid)
        if role:
            try:
                await member.add_roles(role, reason="Auto roles")
            except Exception:
                pass

    # Welcome embed + avatar
    ch = member.guild.get_channel(WELCOME_CHANNEL_ID)
    if isinstance(ch, discord.TextChannel):
        embed = discord.Embed(
            title="👋 Welcome!",
            description=f"Welcome {member.mention}!",
            color=EMBED_COLOR
        )
        if WELCOME_CHAT_CHANNEL_ID:
            embed.add_field(name="", value=f"💬 Say Hi in <#{WELCOME_CHAT_CHANNEL_ID}>", inline=False)
        if WELCOME_RULES_CHANNEL_ID:
            embed.add_field(name="", value=f"📜 Check Rules <#{WELCOME_RULES_CHANNEL_ID}>", inline=False)
        if WELCOME_SUPPORT_CHANNEL_ID:
            embed.add_field(name="", value=f"🛠 Support in <#{WELCOME_SUPPORT_CHANNEL_ID}>", inline=False)

        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text=f"Member #{member.guild.member_count}")
        await ch.send(embed=embed)

    await update_counters(member.guild)


@bot.event
async def on_member_remove(member: discord.Member):
    await update_counters(member.guild)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # Mention bot reply
    if bot.user and bot.user in message.mentions:
        await safe_send(message.channel, content=random.choice(MENTION_TEXTS))

    # Suggestions auto: delete + embed + buttons
    if message.guild and message.channel and message.channel.id == SUGGESTIONS_CHANNEL_ID:
        txt = message.content.strip()
        if txt:
            await safe_delete(message)
            embed = discord.Embed(title="💡 اقتراح", description=txt, color=EMBED_COLOR)
            view = SuggestionView(author_id=message.author.id)
            view._render(embed)
            await safe_send(message.channel, embed=embed, view=view)
        return

    # Block links
    if BLOCK_LINKS and message.guild and not is_admin_user(message.author):
        if LINK_RE.search(message.content or ""):
            await safe_delete(message)
            await safe_dm(message.author, f"⚠️ ممنوع الروابط. (تم حذف رسالتك)\n📌 الروم: <#{message.channel.id}>")
            return

    # Bad words filter
    if contains_bad_word(message.content):
        await safe_delete(message)
        await safe_dm(message.author, f"⚠️ تم حذف رسالتك لأنها تحتوي كلمات ممنوعة.\n📌 الروم: <#{message.channel.id}>")
        return

    # Flood spam (10 msgs / 10 sec)
    if message.guild and isinstance(message.author, discord.Member):
        now = time.time()
        dq = user_msgs[(message.guild.id, message.author.id)]
        dq.append(now)
        while dq and now - dq[0] > ANTISPAM_WINDOW:
            dq.popleft()
        if len(dq) >= ANTISPAM_MAX:
            dq.clear()
            await apply_timeout(message.author, ANTISPAM_TIMEOUT, "Anti-spam flood")
            await safe_send(message.channel, content=f"⏳ {message.author.mention} تم إيقافه بسبب السبام.")
            return

        # Repeated message spam
        text_norm = (message.content or "").strip().lower()
        if text_norm:
            dq2 = user_last_texts[(message.guild.id, message.author.id)]
            dq2.append((now, text_norm))
            while dq2 and now - dq2[0][0] > REPEAT_WINDOW:
                dq2.popleft()
            same = sum(1 for _, t in dq2 if t == text_norm)
            if same >= REPEAT_LIMIT:
                dq2.clear()
                await apply_timeout(message.author, REPEAT_TIMEOUT, "Repeated message spam")
                await safe_send(message.channel, content=f"⏳ {message.author.mention} سبام تكرار، تم إيقافه.")
                return


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    # Join create channel => create temp
    if after.channel and after.channel.id == TEMPVOICE_CREATE_CHANNEL_ID:
        try:
            await create_temp_voice_for(member)
        except Exception:
            pass

    # Cleanup empty temps
    if before.channel and isinstance(before.channel, discord.VoiceChannel):
        await cleanup_voice_if_empty(member.guild, before.channel)
    if after.channel and isinstance(after.channel, discord.VoiceChannel):
        await cleanup_voice_if_empty(member.guild, after.channel)


bot.run(TOKEN)
