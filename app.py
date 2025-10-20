# amberclock.py
# pip install -U discord.py pillow
py title="app.py"


import os
import sqlite3
from io import BytesIO
from datetime import datetime, timezone
from typing import Optional

import discord
from discord import app_commands, Interaction, Embed, File
from discord.ext import commands
from discord.utils import format_dt

# =======================
# Config
# =======================
DB_PATH = "clocks.db"
MAX_SEGMENTS = 12
MIN_SEGMENTS = 1

intents = discord.Intents.default()  # slash commands: no message_content intent needed
bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree


# =======================
# DB Helpers
# =======================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
    CREATE TABLE IF NOT EXISTS clocks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER,
        channel_id INTEGER,
        message_id INTEGER,
        owner_id INTEGER,
        name TEXT,
        segments INTEGER,
        progress INTEGER,
        created_at TEXT,
        description TEXT
    )
    """)
    c.execute("""
    CREATE TABLE IF NOT EXISTS clock_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        clock_id INTEGER,
        actor_id INTEGER,
        action TEXT,
        amount INTEGER,
        resulting_progress INTEGER,
        ts TEXT,
        note TEXT
    )
    """)
    c.execute("""
    CREATE TABLE IF NOT EXISTS clock_coowners (
        clock_id INTEGER,
        user_id INTEGER,
        PRIMARY KEY(clock_id, user_id)
    )
    """)
    c.execute("""
    CREATE TABLE IF NOT EXISTS clock_coowner_roles (
        clock_id INTEGER,
        role_id INTEGER,
        PRIMARY KEY(clock_id, role_id)
    )
    """)
    # Upgrades for older DBs (safe if already present)
    try:
        c.execute("ALTER TABLE clocks ADD COLUMN message_id INTEGER")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE clocks ADD COLUMN description TEXT")
    except sqlite3.OperationalError:
        pass
    c.execute("CREATE INDEX IF NOT EXISTS idx_clocks_guild_name ON clocks(guild_id, name COLLATE NOCASE)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_clocks_msg ON clocks(channel_id, message_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_logs_clock ON clock_logs(clock_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_coowners_clock ON clock_coowners(clock_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_coowner_roles_clock ON clock_coowner_roles(clock_id)")
    conn.commit()
    conn.close()


def db_execute(query, params=(), fetch=False):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(query, params)
    rows = c.fetchall() if fetch else None
    conn.commit()
    conn.close()
    return rows


def create_clock(guild_id, channel_id, owner_id, name, segments, description: Optional[str]) -> int:
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "INSERT INTO clocks (guild_id, channel_id, message_id, owner_id, name, segments, progress, created_at, description) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (guild_id, channel_id, None, owner_id, name, segments, 0, now, description)
    )
    rid = c.lastrowid
    conn.commit()
    conn.close()
    return rid


def set_clock_message_id(clock_id: int, message_id: int):
    db_execute("UPDATE clocks SET message_id=? WHERE id=?", (message_id, clock_id))


def get_clock_by_id(clock_id: int):
    rows = db_execute(
        "SELECT id, guild_id, channel_id, message_id, owner_id, name, segments, progress, created_at, description "
        "FROM clocks WHERE id=?", (clock_id,), fetch=True
    )
    return rows[0] if rows else None

def get_clock_by_message_id(message_id: int):
    rows = db_execute(
        "SELECT id, guild_id, channel_id, message_id, owner_id, name, segments, progress, created_at, description "
        "FROM clocks WHERE message_id=? LIMIT 1", (message_id,), fetch=True
    )
    return rows[0] if rows else None


def get_clock_by_name(guild_id: Optional[int], name: str):
    rows = db_execute(
        "SELECT id, guild_id, channel_id, message_id, owner_id, name, segments, progress, created_at, description "
        "FROM clocks WHERE guild_id IS ? AND name = ? COLLATE NOCASE",
        (guild_id, name), fetch=True
    )
    return rows[0] if rows else None


def name_exists_in_guild(guild_id: Optional[int], name: str) -> bool:
    rows = db_execute(
        "SELECT 1 FROM clocks WHERE guild_id IS ? AND name = ? COLLATE NOCASE LIMIT 1",
        (guild_id, name), fetch=True
    )
    return bool(rows)


def update_progress(clock_id: int, new_progress: int):
    db_execute("UPDATE clocks SET progress=? WHERE id=?", (new_progress, clock_id))


def update_segments(clock_id: int, segments: int):
    db_execute("UPDATE clocks SET segments=? WHERE id=?", (segments, clock_id))


def update_name(clock_id: int, name: str):
    db_execute("UPDATE clocks SET name=? WHERE id=?", (name, clock_id))

def update_description(clock_id: int, description: Optional[str]):
    db_execute("UPDATE clocks SET description=? WHERE id=?", (description, clock_id))


def delete_clock(clock_id: int):
    db_execute("DELETE FROM clock_logs WHERE clock_id=?", (clock_id,))
    db_execute("DELETE FROM clock_coowners WHERE clock_id=?", (clock_id,))
    db_execute("DELETE FROM clock_coowner_roles WHERE clock_id=?", (clock_id,))
    db_execute("DELETE FROM clocks WHERE id=?", (clock_id,))


def list_clocks_for_guild(guild_id: Optional[int]):
    return db_execute(
        "SELECT id, name, owner_id, segments, progress, channel_id, message_id FROM clocks WHERE guild_id IS ? ORDER BY id ASC",
        (guild_id,), fetch=True
    )


def get_logs(clock_id: int, limit: int = 10):
    return db_execute(
        "SELECT id, actor_id, action, amount, resulting_progress, ts, note "
        "FROM clock_logs WHERE clock_id=? ORDER BY id DESC LIMIT ?",
        (clock_id, limit), fetch=True
    )


def log_action(clock_id: int, actor_id: int, action: str, amount: int, resulting_progress: int, note: Optional[str] = None):
    ts = datetime.now(timezone.utc).isoformat()
    db_execute(
        "INSERT INTO clock_logs (clock_id, actor_id, action, amount, resulting_progress, ts, note) "
        "VALUES (?,?,?,?,?,?,?)",
        (clock_id, actor_id, action, amount, resulting_progress, ts, note)
    )

# ---- Co-owners helpers (users & roles)
def add_coowner(clock_id: int, user_id: int):
    db_execute("INSERT OR IGNORE INTO clock_coowners (clock_id, user_id) VALUES (?,?)", (clock_id, user_id))

def remove_coowner(clock_id: int, user_id: int):
    db_execute("DELETE FROM clock_coowners WHERE clock_id=? AND user_id=?", (clock_id, user_id))

def is_coowner(clock_id: int, user_id: int) -> bool:
    rows = db_execute("SELECT 1 FROM clock_coowners WHERE clock_id=? AND user_id=? LIMIT 1", (clock_id, user_id), fetch=True)
    return bool(rows)

def add_coowner_role(clock_id: int, role_id: int):
    db_execute("INSERT OR IGNORE INTO clock_coowner_roles (clock_id, role_id) VALUES (?,?)", (clock_id, role_id))

def remove_coowner_role(clock_id: int, role_id: int):
    db_execute("DELETE FROM clock_coowner_roles WHERE clock_id=? AND role_id=?", (clock_id, role_id))

def any_role_is_coowner(clock_id: int, role_ids: list[int]) -> bool:
    if not role_ids:
        return False
    qmarks = ",".join("?" for _ in role_ids)
    rows = db_execute(
        f"SELECT 1 FROM clock_coowner_roles WHERE clock_id=? AND role_id IN ({qmarks}) LIMIT 1",
        (clock_id, *role_ids), fetch=True
    )
    return bool(rows)


# =======================
# Utils (rendering, timestamps, perms)
# =======================
def clamp_progress(p, segs):
    return 0 if p < 0 else segs if p > segs else p


def render_ascii(progress: int, segments: int) -> str:
    return "[" + "".join("●" if i < progress else "○" for i in range(segments)) + "]"


# --- Pillow PNG renderer (ENTIRE ring red when almost full)
from PIL import Image, ImageDraw, ImageFont

def _bbox(cx, cy, radius):
    return (cx - radius, cy - radius, cx + radius, cy + radius)

def make_clock_png_bytes(segments: int, progress: int, size: int = 256) -> bytes:
    """
    PNG renderer using Pillow.
    When remaining segments <= 2 (but not full), the whole ring turns red.
    """
    # Colors
    bg_color = (0, 0, 0, 0)            # transparent
    ok_green = (22, 163, 74, 255)
    warn_red = (175, 54, 54, 255)
    text_color = (229, 231, 235, 255)  # center text

    almost_full = (segments - progress) <= 1 and progress < segments
    ring_bg = (50, 50, 50, 255)
    seg_filled = warn_red if almost_full else ok_green

    img = Image.new("RGBA", (size, size), bg_color)
    draw = ImageDraw.Draw(img)

    padding = 12
    outer_r = (size // 2) - padding
    inner_r = outer_r - 24
    cx = cy = size // 2
    ring_thickness = outer_r - inner_r

    # Base ring stroke (midline stroke that looks like the empty ring)
    draw.ellipse(_bbox(cx, cy, (outer_r + inner_r) // 2), outline=ring_bg, width=ring_thickness)

    # Segment geometry (top start, clockwise)
    step_deg = 360 / max(1, segments)
    gap_deg = 3
    start_shift = -90

    # Draw filled segments as pieslices, then punch center
    for i in range(min(progress, segments)):
        start = start_shift + i * step_deg + gap_deg / 2
        end   = start_shift + (i + 1) * step_deg - gap_deg / 2
        draw.pieslice(_bbox(cx, cy, outer_r), start=start, end=end, fill=seg_filled)

    # Punch inner hole to make a ring
    draw.ellipse(_bbox(cx, cy, inner_r), fill=(0, 0, 0, 0))

    # Center text
    text = f"{progress}/{segments}"
    try:
        font = ImageFont.truetype("arial.ttf", 28)
    except Exception:
        font = ImageFont.load_default()
    try:
        tw = draw.textlength(text, font=font)
        th = font.size
    except Exception:
        tw, th = draw.textsize(text, font=font)
    draw.text((cx - tw/2, cy - th/2), text, fill=text_color, font=font)

    out = BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out.getvalue()


async def fetch_clock_message(clock_row) -> Optional[discord.Message]:
    _, _, channel_id, message_id, *_ = clock_row
    if not channel_id or not message_id:
        return None
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    try:
        msg = await channel.fetch_message(message_id)
        return msg
    except discord.NotFound:
        return None


def resolve_clock(guild_id: Optional[int], key: str):
    try:
        cid = int(key)
        row = get_clock_by_id(cid)
        if row:
            return row, None
    except ValueError:
        pass
    row = get_clock_by_name(guild_id, key)
    if row:
        return row, None
    return None, f"No clock found with name or ID `{key}`."


# ----- Pretty timestamps / "last change"
def iso_to_dt(iso: str) -> datetime:
    try:
        return datetime.fromisoformat(iso)
    except Exception:
        return datetime.now(timezone.utc)

def last_change_str(clock_id: int) -> str:
    row = db_execute(
        "SELECT actor_id, action, amount, ts FROM clock_logs WHERE clock_id=? ORDER BY id DESC LIMIT 1",
        (clock_id,), fetch=True
    )
    if not row:
        return "—"
    actor_id, action, amount, ts = row[0]
    verb = "Increased" if action == "push" else "Decreased" if action == "pull" else "Edited"
    dt = iso_to_dt(ts)
    return f"{verb} {format_dt(dt, style='t')} by <@{actor_id}>"

def owners_line(guild: Optional[discord.Guild], owner_id: int, clock_id: int) -> str:
    # users
    uids = db_execute("SELECT user_id FROM clock_coowners WHERE clock_id=?", (clock_id,), fetch=True)
    user_mentions = [f"<@{owner_id}>"] + [f"<@{u[0]}>" for u in uids]
    # roles
    rids = db_execute("SELECT role_id FROM clock_coowner_roles WHERE clock_id=?", (clock_id,), fetch=True)
    role_mentions = []
    if guild and rids:
        role_mentions = [f"<@&{r[0]}>" for r in rids]
    parts = user_mentions + role_mentions
    return ", ".join(parts)

def owners_ping(guild: Optional[discord.Guild], owner_id: int, clock_id: int) -> str:
    # already returns proper mentions for users and roles
    return owners_line(guild, owner_id, clock_id)


def is_permitted(user_id: int, clock_row, guild_member: Optional[discord.Member] = None) -> bool:
    owner_id = clock_row[4]
    if user_id == owner_id:
        return True
    if is_coowner(clock_row[0], user_id):
        return True
    if guild_member is not None:
        role_ids = [r.id for r in guild_member.roles]
        if any_role_is_coowner(clock_row[0], role_ids):
            return True
    return False


def make_embed(name: str, progress: int, segments: int, cid: int,
               owner_id: int = None, created_iso: str = None,
               description: Optional[str] = None, guild: Optional[discord.Guild] = None) -> Embed:
    e = Embed(title="Amberclock", colour=discord.Colour.dark_grey())
    title_lines = [f"**{name}** (ID {cid})"]
    if description:
        title_lines.append(f"*{description}*")
    lines = [
        "\n \n".join(title_lines),
        f"**Owners:** {owners_line(guild, owner_id, cid)}" if owner_id else None,
        f"**Progress:** {progress}/{segments}",
        f"{render_ascii(progress, segments)}",
        "",
    ]
    if created_iso:
        cdt = iso_to_dt(created_iso)
        lines.append(f"Created: {format_dt(cdt, style='t')}, {format_dt(cdt, style='D')}")
    lines.append(f"Last change: {last_change_str(cid)}")
    e.description = "\n".join(x for x in lines if x is not None)
    e.set_footer(text=f"Clock ID: {cid}")
    return e


# =======================
# Modals (Edit + Fill Confirmation)
# =======================
class EditClockModal(discord.ui.Modal, title="Edit Clock"):
    def __init__(self, clock_id: int, current_name: str, current_segments: int, owner_id: int,
                 guild_id: Optional[int], description: Optional[str]):
        super().__init__(timeout=None)
        self.clock_id = clock_id
        self.owner_id = owner_id
        self.guild_id = guild_id

        self.name = discord.ui.TextInput(
            label="Name (unique in server)",
            default=current_name, required=True, max_length=100
        )
        self.segments = discord.ui.TextInput(
            label=f"Segments ({MIN_SEGMENTS}-{MAX_SEGMENTS})",
            default=str(current_segments), required=True
        )
        self.desc = discord.ui.TextInput(
            label="Description (optional)",
            style=discord.TextStyle.paragraph,
            default=description or "",
            required=False,
            max_length=300
        )
        self.add_item(self.name)
        self.add_item(self.segments)
        self.add_item(self.desc)

    async def on_submit(self, interaction: Interaction):
        row = get_clock_by_id(self.clock_id)
        if not row or not is_permitted(interaction.user.id, row, interaction.user if interaction.guild else None):
            await interaction.response.send_message("You don't have permission to edit this clock.", ephemeral=True)
            return

        new_name = str(self.name.value).strip()
        try:
            segs = int(str(self.segments.value).strip())
        except ValueError:
            await interaction.response.send_message("Segments must be a number.", ephemeral=True)
            return
        if segs < MIN_SEGMENTS or segs > MAX_SEGMENTS:
            await interaction.response.send_message(f"Segments must be between {MIN_SEGMENTS} and {MAX_SEGMENTS}.", ephemeral=True)
            return

        cid, guild_id, channel_id, message_id, owner_id, old_name, old_segs, prog, created, old_desc = row

        if new_name.lower() != old_name.lower():
            if name_exists_in_guild(guild_id, new_name):
                await interaction.response.send_message(f"A clock named '{new_name}' already exists here.", ephemeral=True)
                return
            update_name(cid, new_name)

        new_desc = (self.desc.value or "").strip() or None
        if new_desc != (old_desc or None):
            update_description(cid, new_desc)

        new_prog = clamp_progress(prog, segs)
        update_segments(cid, segs)
        update_progress(cid, new_prog)
        log_action(cid, interaction.user.id, "edit", 0, new_prog,
                   note=f"renamed '{old_name}'→'{new_name}', segs {old_segs}→{segs}")

        msg = await fetch_clock_message(get_clock_by_id(cid))
        if msg:
            png = make_clock_png_bytes(segs, new_prog, size=256)
            file = File(BytesIO(png), filename=f"clock_{cid}.png")
            embed = make_embed(new_name, new_prog, segs, cid, owner_id=owner_id, created_iso=created,
                               description=new_desc, guild=interaction.guild)
            embed.set_image(url=f"attachment://clock_{cid}.png")
            await msg.edit(embed=embed, attachments=[file], view=ClockView(cid, owner_id))
            if new_prog == segs:
                await msg.channel.send(f"{owners_ping(interaction.guild, owner_id, cid)}\n✅ **{new_name}** is FULL! → {msg.jump_url}")

        ascii_bar = render_ascii(new_prog, segs)
        await interaction.response.send_message(f"Updated **{new_name}** → {new_prog}/{segs}\n{ascii_bar}", ephemeral=True)


class FillConfirmModal(discord.ui.Modal, title="Finish clock and send a message?"):
    def __init__(self, row):
        super().__init__(timeout=None)
        # row = (id, guild_id, channel_id, message_id, owner_id, name, segs, prog, created, desc)
        self.row = row
        self.message = discord.ui.TextInput(
            label="Optional message (sent with the FULL alert)",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=300,
            placeholder="e.g., The ritual completes! Proceed to the vault."
        )
        self.add_item(self.message)

    async def on_submit(self, interaction: Interaction):
        cid, guild_id, channel_id, message_id, owner_id, name, segs, prog, created, desc = self.row
        new_prog = segs
        update_progress(cid, new_prog)
        log_action(cid, interaction.user.id, "push", abs(segs - prog), new_prog, note="filled via modal")

        png = make_clock_png_bytes(segs, new_prog, size=256)
        file = File(BytesIO(png), filename=f"clock_{cid}.png")
        embed = make_embed(name, new_prog, segs, cid, owner_id=owner_id, created_iso=created,
                           description=desc, guild=interaction.guild)
        embed.set_image(url=f"attachment://clock_{cid}.png")
        await interaction.response.edit_message(embed=embed, attachments=[file], view=ClockView(cid, owner_id))

        jump = interaction.message.jump_url
        mentions = owners_ping(interaction.guild, owner_id, cid)
        extra = f"\n{self.message.value.strip()}" if self.message.value and self.message.value.strip() else ""
        await interaction.channel.send(f"{mentions}\n✅ **{name}** is FULL! → {jump}{extra}")


# =======================
# Views (Buttons) — resolve the clock by message id
# =======================
class ClockView(discord.ui.View):
    def __init__(self, clock_id: int, owner_id: int):
        super().__init__(timeout=None)
        self.clock_id = clock_id
        self.owner_id = owner_id

        row = get_clock_by_id(clock_id)
        if row:
            segs, prog = row[6], row[7]
            if len(self.children) >= 2:
                self.children[0].disabled = (prog <= 0)     # ◀️
                self.children[1].disabled = (prog >= segs)  # ▶️

    def _row_from_interaction(self, interaction: Interaction):
        return get_clock_by_message_id(interaction.message.id)

    async def _check_permitted(self, interaction: Interaction, row) -> bool:
        if not row:
            await interaction.response.send_message("Clock not found.", ephemeral=True)
            return False
        if not is_permitted(interaction.user.id, row, interaction.user if interaction.guild else None):
            await interaction.response.send_message("Only the owner or a co-owner can use these controls.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="◀️", style=discord.ButtonStyle.secondary, custom_id="clock_pull_btn")
    async def pull_btn(self, interaction: Interaction, button: discord.ui.Button):
        row = self._row_from_interaction(interaction)
        if not await self._check_permitted(interaction, row): return
        await handle_delta_with_row(interaction, row, -1)

    @discord.ui.button(label="▶️", style=discord.ButtonStyle.secondary, custom_id="clock_push_btn")
    async def push_btn(self, interaction: Interaction, button: discord.ui.Button):
        row = self._row_from_interaction(interaction)
        if not await self._check_permitted(interaction, row): return
        await handle_delta_with_row(interaction, row, +1)

    @discord.ui.button(label="Edit", style=discord.ButtonStyle.secondary, custom_id="clock_edit_btn")
    async def edit_btn(self, interaction: Interaction, button: discord.ui.Button):
        row = self._row_from_interaction(interaction)
        if not await self._check_permitted(interaction, row): return
        _, guild_id, _, _, owner_id, name, segs, _, _, desc = row
        await interaction.response.send_modal(EditClockModal(row[0], name, segs, owner_id, guild_id, desc))

    @discord.ui.button(label="See changelog", style=discord.ButtonStyle.primary, custom_id="clock_logs_btn")
    async def logs_btn(self, interaction: Interaction, button: discord.ui.Button):
        row = self._row_from_interaction(interaction)
        if not row:
            await interaction.response.send_message("No logs yet.", ephemeral=True)
            return
        logs = get_logs(row[0], limit=10)
        if not logs:
            await interaction.response.send_message("No logs yet.", ephemeral=True)
            return
        lines = []
        for _, actor_id, action, amount, resulting, ts, note in logs:
            verb = "Increased" if action == "push" else "Decreased" if action == "pull" else action
            when = iso_to_dt(ts)
            note_part = f" ({note})" if note else ""
            lines.append(f"{verb} {amount} → {resulting} by <@{actor_id}> • {format_dt(when, 't')}, {format_dt(when, 'D')}{note_part}")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @discord.ui.button(label="End", style=discord.ButtonStyle.danger, custom_id="clock_delete_btn")
    async def delete_btn(self, interaction: Interaction, button: discord.ui.Button):
        row = self._row_from_interaction(interaction)
        if not row:
            await interaction.response.send_message("Clock not found.", ephemeral=True)
            return
        if interaction.user.id != row[4]:
            await interaction.response.send_message("Only the owner can delete this clock.", ephemeral=True)
            return
        msg = await fetch_clock_message(row)
        delete_clock(row[0])
        if msg:
            await msg.delete()
        await interaction.response.send_message(f"Clock {row[0]} deleted.", ephemeral=True)


# =======================
# Core edit logic
# =======================
async def handle_delta(interaction: Interaction, clock_id: int, delta: int):
    row = get_clock_by_id(clock_id)
    await handle_delta_with_row(interaction, row, delta)

async def handle_delta_with_row(interaction: Interaction, row, delta: int):
    if not row:
        await interaction.response.send_message("Clock not found.", ephemeral=True)
        return

    cid, guild_id, channel_id, message_id, owner_id, name, segs, prog, created, desc = row

    # If this click would fill the clock, open confirmation modal (with optional message)
    if delta > 0 and (prog + delta) >= segs and prog < segs:
        await interaction.response.send_modal(FillConfirmModal(row))
        return

    if delta > 0 and prog >= segs:
        await interaction.response.send_message("Clock is already full.", ephemeral=True)
        return

    new_prog = clamp_progress(prog + delta, segs)
    update_progress(cid, new_prog)
    log_action(cid, interaction.user.id, "push" if delta > 0 else "pull", abs(delta), new_prog)

    png = make_clock_png_bytes(segs, new_prog, size=256)
    file = File(BytesIO(png), filename=f"clock_{cid}.png")

    embed = make_embed(name, new_prog, segs, cid, owner_id=owner_id, created_iso=created,
                       description=desc, guild=interaction.guild)
    embed.set_image(url=f"attachment://clock_{cid}.png")
    await interaction.response.edit_message(embed=embed, attachments=[file], view=ClockView(cid, owner_id))

    if new_prog == segs:
        jump = interaction.message.jump_url
        mentions = owners_ping(interaction.guild, owner_id, cid)
        await interaction.channel.send(f"{mentions}\n✅ **{name}** is FULL! → {jump}")


# =======================
# Slash Commands
# =======================

@tree.command(name="clock_help", description="Show Amberclock slash commands and usage")
async def clock_help(interaction: Interaction):
    e = Embed(title="Amberclock — Commands", colour=discord.Colour.blurple())
    e.description = (
        "**Create & Manage**\n"
        f"• `/clock_create name:<text> segments:<{MIN_SEGMENTS}-{MAX_SEGMENTS}> [description:<text>]`\n"
        "  Create a new clock (owner is the creator).\n"
        "• `/clock_push key:<name|id> [amount:<n>]` — advance a clock.\n"
        "• `/clock_pull key:<name|id> [amount:<n>]` — move a clock back.\n"
        f"• `/clock_setsegments key:<name|id> segments:<{MIN_SEGMENTS}-{MAX_SEGMENTS}>` — change total segments.\n"
        "• `/clock_rename key:<name|id> new_name:<text>` — rename a clock.\n"
        "• `/clock_delete key:<name|id>` — delete (owner only).\n"
        "\n"
        "**Access Control**\n"
        "• `/clock_grant key:<name|id> [user:@User | role:@Role]` — give co-owner access to a user **or** a role.\n"
        "• `/clock_revoke key:<name|id> [user:@User | role:@Role]` — revoke access given above.\n"
        "\n"
        "**Find & View**\n"
        "• `/clock_list` — list all clocks in this server.\n"
        "• `/clock_show key:<name|id>` — get a jump link to the clock card.\n"
        "• Buttons on the clock card (◀️ ▶️, Edit, See changelog, End) let owners/co-owners manage it.\n"
        "\n"
        "**Behavior & Notes**\n"
        "• Only the owner/co-owners (or members of granted roles) can change a clock.\n"
        "• When a push would **fill** the clock via the ▶️ button, you'll get a popup to add a custom message.\n"
        "• When a clock fills, the Full alert **pings all owners and granted roles** and links back to the card.\n"
        f"• Ring turns **red** when ≤2 segments remain.\n"
        "• Each clock keeps its own changelog (visible via the **See changelog** button)."
    )
    e.set_footer(text="Amberclock — Created by Zomb and Quartz for use on Ambergris")
    await interaction.response.send_message(embed=e, ephemeral=True)


@tree.command(name="clock_create", description="Create a clock")
@app_commands.describe(
    name="Clock name (unique in server)",
    segments=f"Segments {MIN_SEGMENTS}-{MAX_SEGMENTS}",
    description="Optional description"
)
async def clock_create(interaction: Interaction, name: str,
                       segments: app_commands.Range[int, MIN_SEGMENTS, MAX_SEGMENTS],
                       description: Optional[str] = None):
    guild_id = interaction.guild_id
    if name_exists_in_guild(guild_id, name):
        await interaction.response.send_message(f"A clock named '{name}' already exists here. Choose a unique name.", ephemeral=True)
        return

    cid = create_clock(guild_id, interaction.channel_id, interaction.user.id, name, segments, description)
    log_action(cid, interaction.user.id, "create", 0, 0, note=f"Created with {segments} segments")

    png = make_clock_png_bytes(segments, 0, size=256)
    file = File(BytesIO(png), filename=f"clock_{cid}.png")
    row = get_clock_by_id(cid)
    created_iso = row[8] if row else datetime.now(timezone.utc).isoformat()
    embed = make_embed(name, 0, segments, cid, owner_id=interaction.user.id, created_iso=created_iso,
                       description=description, guild=interaction.guild)
    embed.set_image(url=f"attachment://clock_{cid}.png")
    view = ClockView(cid, interaction.user.id)
    msg = await interaction.channel.send(embed=embed, file=file, view=view)
    set_clock_message_id(cid, msg.id)

    ascii_bar = render_ascii(0, segments)
    await interaction.response.send_message(
        f"Created **{name}** (ID {cid}) — {0}/{segments}\n{ascii_bar}\nControls are on the clock message.",
        ephemeral=True
    )


@tree.command(name="clock_push", description="Advance a clock by name or ID")
@app_commands.describe(key="Clock name or ID", amount="How much to push (default 1)")
async def clock_push(interaction: Interaction, key: str, amount: app_commands.Range[int, 1, 100] = 1):
    row, err = resolve_clock(interaction.guild_id, key)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    if not is_permitted(interaction.user.id, row, interaction.user if interaction.guild else None):
        await interaction.response.send_message("Only the owner or a co-owner can manipulate this clock.", ephemeral=True)
        return
    cid, _, _, _, owner_id, name, segs, prog, created, desc = row
    if prog >= segs:
        await interaction.response.send_message("Clock is already full.", ephemeral=True)
        return
    new_prog = clamp_progress(prog + amount, segs)
    update_progress(cid, new_prog)
    log_action(cid, interaction.user.id, "push", amount, new_prog)

    msg = await fetch_clock_message(row)
    if not msg:
        await interaction.response.send_message("Clock message not found to edit.", ephemeral=True)
        return
    png = make_clock_png_bytes(segs, new_prog, size=256)
    file = File(BytesIO(png), filename=f"clock_{cid}.png")
    embed = make_embed(name, new_prog, segs, cid, owner_id=owner_id, created_iso=created,
                       description=desc, guild=interaction.guild)
    embed.set_image(url=f"attachment://clock_{cid}.png")
    await msg.edit(embed=embed, attachments=[file], view=ClockView(cid, owner_id))

    if new_prog == segs:
        mentions = owners_ping(interaction.guild, owner_id, cid)
        await interaction.channel.send(f"{mentions}\n✅ **{name}** is FULL! → {msg.jump_url}")
    ascii_bar = render_ascii(new_prog, segs)
    await interaction.response.send_message(f"Pushed **{name}** to {new_prog}/{segs}\n{ascii_bar}", ephemeral=True)


@tree.command(name="clock_pull", description="Move a clock backward by name or ID")
@app_commands.describe(key="Clock name or ID", amount="How much to pull back (default 1)")
async def clock_pull(interaction: Interaction, key: str, amount: app_commands.Range[int, 1, 100] = 1):
    row, err = resolve_clock(interaction.guild_id, key)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    if not is_permitted(interaction.user.id, row, interaction.user if interaction.guild else None):
        await interaction.response.send_message("Only the owner or a co-owner can manipulate this clock.", ephemeral=True)
        return
    cid, _, _, _, owner_id, name, segs, prog, created, desc = row
    new_prog = clamp_progress(prog - amount, segs)
    update_progress(cid, new_prog)
    log_action(cid, interaction.user.id, "pull", amount, new_prog)

    msg = await fetch_clock_message(row)
    if not msg:
        await interaction.response.send_message("Clock message not found to edit.", ephemeral=True)
        return
    png = make_clock_png_bytes(segs, new_prog, size=256)
    file = File(BytesIO(png), filename=f"clock_{cid}.png")
    embed = make_embed(name, new_prog, segs, cid, owner_id=owner_id, created_iso=created,
                       description=desc, guild=interaction.guild)
    embed.set_image(url=f"attachment://clock_{cid}.png")
    await msg.edit(embed=embed, attachments=[file], view=ClockView(cid, owner_id))

    ascii_bar = render_ascii(new_prog, segs)
    await interaction.response.send_message(f"Pulled **{name}** to {new_prog}/{segs}\n{ascii_bar}", ephemeral=True)


@tree.command(name="clock_setsegments", description="Change a clock's total segments")
@app_commands.describe(key="Clock name or ID", segments=f"New total {MIN_SEGMENTS}-{MAX_SEGMENTS}")
async def clock_setsegments(interaction: Interaction, key: str, segments: app_commands.Range[int, MIN_SEGMENTS, MAX_SEGMENTS]):
    row, err = resolve_clock(interaction.guild_id, key)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    if not is_permitted(interaction.user.id, row, interaction.user if interaction.guild else None):
        await interaction.response.send_message("Only the owner or a co-owner can change segments.", ephemeral=True)
        return

    cid, _, _, _, owner_id, name, old_segs, prog, created, desc = row
    new_prog = clamp_progress(prog, segments)
    update_segments(cid, segments)
    update_progress(cid, new_prog)
    log_action(cid, interaction.user.id, "setsegments", segments, new_prog, note=f"was {old_segs}")

    msg = await fetch_clock_message(get_clock_by_id(cid))
    if msg:
        png = make_clock_png_bytes(segments, new_prog, size=256)
        file = File(BytesIO(png), filename=f"clock_{cid}.png")
        embed = make_embed(name, new_prog, segments, cid, owner_id=owner_id, created_iso=created,
                           description=desc, guild=interaction.guild)
        embed.set_image(url=f"attachment://clock_{cid}.png")
        await msg.edit(embed=embed, attachments=[file], view=ClockView(cid, owner_id))
        if new_prog == segments:
            mentions = owners_ping(interaction.guild, owner_id, cid)
            await interaction.channel.send(f"{mentions}\n✅ **{name}** is FULL! → {msg.jump_url}")

    ascii_bar = render_ascii(new_prog, segments)
    await interaction.response.send_message(
        f"Updated **{name}** to {segments} segments → {new_prog}/{segments}\n{ascii_bar}",
        ephemeral=True
    )


@tree.command(name="clock_rename", description="Rename a clock")
@app_commands.describe(key="Clock name or ID", new_name="New unique name")
async def clock_rename(interaction: Interaction, key: str, new_name: str):
    row, err = resolve_clock(interaction.guild_id, key)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    if not is_permitted(interaction.user.id, row, interaction.user if interaction.guild else None):
        await interaction.response.send_message("Only the owner or a co-owner can rename.", ephemeral=True)
        return
    cid, guild_id, _, _, owner_id, old_name, segs, prog, created, desc = row
    if new_name.lower() != old_name.lower() and name_exists_in_guild(guild_id, new_name):
        await interaction.response.send_message(f"A clock named '{new_name}' already exists here.", ephemeral=True)
        return
    update_name(cid, new_name)
    log_action(cid, interaction.user.id, "rename", 0, prog, note=f"'{old_name}'→'{new_name}'")
    msg = await fetch_clock_message(get_clock_by_id(cid))
    if msg:
        png = make_clock_png_bytes(segs, prog, size=256)
        file = File(BytesIO(png), filename=f"clock_{cid}.png")
        embed = make_embed(new_name, prog, segs, cid, owner_id=owner_id, created_iso=created,
                           description=desc, guild=interaction.guild)
        embed.set_image(url=f"attachment://clock_{cid}.png")
        await msg.edit(embed=embed, attachments=[file], view=ClockView(cid, owner_id))
    await interaction.response.send_message(f"Renamed to **{new_name}**.", ephemeral=True)


# ---- grants: users OR roles
@tree.command(name="clock_grant", description="Grant co-owner access to a user or role")
@app_commands.describe(key="Clock name or ID", user="User to grant (optional)", role="Role to grant (optional)")
async def clock_grant(interaction: Interaction, key: str, user: Optional[discord.User] = None, role: Optional[discord.Role] = None):
    if (user is None and role is None) or (user is not None and role is not None):
        await interaction.response.send_message("Provide **either** a user **or** a role.", ephemeral=True)
        return
    row, err = resolve_clock(interaction.guild_id, key)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    if interaction.user.id != row[4]:
        await interaction.response.send_message("Only the owner can grant co-owner access.", ephemeral=True)
        return
    if user:
        add_coowner(row[0], user.id)
        log_action(row[0], interaction.user.id, "grant", 0, row[7], note=f"granted to user {user.id}")
        await interaction.response.send_message(f"Granted co-owner access to {user.mention}.", ephemeral=True)
    else:
        add_coowner_role(row[0], role.id)
        log_action(row[0], interaction.user.id, "grant", 0, row[7], note=f"granted to role {role.id}")
        await interaction.response.send_message(f"Granted co-owner access to role {role.mention}.", ephemeral=True)
    # update card owners list
    msg = await fetch_clock_message(row)
    if msg:
        cid, _, _, _, owner_id, name, segs, prog, created, desc = row
        png = make_clock_png_bytes(segs, prog, size=256)
        file = File(BytesIO(png), filename=f"clock_{cid}.png")
        embed = make_embed(name, prog, segs, cid, owner_id=owner_id, created_iso=created,
                           description=desc, guild=interaction.guild)
        embed.set_image(url=f"attachment://clock_{cid}.png")
        await msg.edit(embed=embed, attachments=[file], view=ClockView(cid, owner_id))


@tree.command(name="clock_revoke", description="Revoke co-owner access from a user or role")
@app_commands.describe(key="Clock name or ID", user="User to revoke (optional)", role="Role to revoke (optional)")
async def clock_revoke(interaction: Interaction, key: str, user: Optional[discord.User] = None, role: Optional[discord.Role] = None):
    if (user is None and role is None) or (user is not None and role is not None):
        await interaction.response.send_message("Provide **either** a user **or** a role.", ephemeral=True)
        return
    row, err = resolve_clock(interaction.guild_id, key)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    if interaction.user.id != row[4]:
        await interaction.response.send_message("Only the owner can revoke co-owner access.", ephemeral=True)
        return
    if user:
        remove_coowner(row[0], user.id)
        log_action(row[0], interaction.user.id, "revoke", 0, row[7], note=f"revoked user {user.id}")
        await interaction.response.send_message(f"Revoked co-owner access from {user.mention}.", ephemeral=True)
    else:
        remove_coowner_role(row[0], role.id)
        log_action(row[0], interaction.user.id, "revoke", 0, row[7], note=f"revoked role {role.id}")
        await interaction.response.send_message(f"Revoked co-owner access from role {role.mention}.", ephemeral=True)
    # update card owners list
    msg = await fetch_clock_message(row)
    if msg:
        cid, _, _, _, owner_id, name, segs, prog, created, desc = row
        png = make_clock_png_bytes(segs, prog, size=256)
        file = File(BytesIO(png), filename=f"clock_{cid}.png")
        embed = make_embed(name, prog, segs, cid, owner_id=owner_id, created_iso=created,
                           description=desc, guild=interaction.guild)
        embed.set_image(url=f"attachment://clock_{cid}.png")
        await msg.edit(embed=embed, attachments=[file], view=ClockView(cid, owner_id))


@tree.command(name="clock_delete", description="Delete a clock (owner only)")
@app_commands.describe(key="Clock name or ID")
async def clock_delete(interaction: Interaction, key: str):
    row, err = resolve_clock(interaction.guild_id, key)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    if interaction.user.id != row[4]:
        await interaction.response.send_message("Only the owner can delete this clock.", ephemeral=True)
        return
    cid, _, _, _, owner_id, name, _, _, _, _ = row
    msg = await fetch_clock_message(row)
    delete_clock(cid)
    if msg:
        try:
            await msg.delete()
        except discord.HTTPException:
            pass
    await interaction.response.send_message(f"Deleted **{name}** (ID {cid}).", ephemeral=True)


@tree.command(name="clock_show", description="Show a clock card (jump link)")
@app_commands.describe(key="Clock name or ID")
async def clock_show(interaction: Interaction, key: str):
    row, err = resolve_clock(interaction.guild_id, key)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    msg = await fetch_clock_message(row)
    if not msg:
        await interaction.response.send_message("Clock message not found.", ephemeral=True)
        return
    await interaction.response.send_message(f"{msg.jump_url}", ephemeral=True)


@tree.command(name="clock_list", description="List clocks in this server")
async def clock_list(interaction: Interaction):
    rows = list_clocks_for_guild(interaction.guild_id)
    if not rows:
        await interaction.response.send_message("No clocks here.", ephemeral=True)
        return
    lines = []
    for cid, name, owner_id, segs, prog, ch, mid in rows:
        full = " ✅" if prog >= segs else ""
        lines.append(f"ID {cid}: **{name}** {prog}/{segs}{full} (owner <@{owner_id}>)")
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


# =======================
# Startup
# =======================
@bot.event
async def on_ready():
    init_db()
    rows = db_execute("SELECT id, owner_id FROM clocks", fetch=True)
    for cid, owner in rows:
        bot.add_view(ClockView(cid, owner))
    try:
        await tree.sync()
    except Exception as e:
        print("Command sync failed:", e)
    print(f"Logged in as {bot.user} (id {bot.user.id})")


# =======================
# Main
# =======================
if __name__ == "__main__":
    TOKEN = os.environ["DISCORD_TOKEN"]
    if not TOKEN:
        raise SystemExit("Set DISCORD_BOT_TOKEN env var.")
    bot.run(TOKEN)
