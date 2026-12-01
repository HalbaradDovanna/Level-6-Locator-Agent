"""EVE locator Discord bot.

Watches a channel for pasted locator-agent mails, stores them, resolves corp/alliance
through ESI, mirrors everything to Google Sheets, and answers slash commands.
"""
import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

import esi
from db import Database, tag_label
from locator_parser import Sighting, parse_locator_messages
from sheets import SheetSync

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("locator-bot")

# ---- configuration ----------------------------------------------------------
TOKEN = os.environ["DISCORD_TOKEN"]
CHANNEL_IDS = {
    int(x) for x in os.getenv("LOCATOR_CHANNEL_IDS", "").replace(" ", "").split(",") if x
}
# optional: server ID(s), comma-separated - makes slash commands appear instantly in those servers
GUILD_IDS = [int(x) for x in os.getenv("GUILD_ID", "").replace(" ", "").split(",") if x]
DB_PATH = os.getenv("DB_PATH", "data/locator.db")
AFFILIATION_TTL = timedelta(hours=int(os.getenv("AFFILIATION_TTL_HOURS", "24")))
SHEET_SYNC_SECONDS = int(os.getenv("SHEET_SYNC_SECONDS", "20"))
def _emoji_list(env_name: str, default: str) -> list[str]:
    raw = os.getenv(env_name, default)
    return [e.strip().strip(":").replace("\ufe0f", "") for e in raw.split(",") if e.strip()]


# Reaction emojis that tag a locator message's character as a titan / supercarrier.
# Each may be a comma-separated list. Use unicode emoji, or the NAME of a custom server emoji.
TAG_EMOJIS = {
    "titan": _emoji_list("TITAN_EMOJI", "\U0001F531"),  # trident
    "super": _emoji_list("SUPER_EMOJI", "\U0001F6F8"),  # flying saucer
}
REACTION_DEBUG = os.getenv("REACTION_DEBUG", "").lower() in ("1", "true", "yes")

class RoleSpec:
    """Comma-separated role IDs and/or role names (names are case-insensitive)."""

    def __init__(self, env_name: str):
        self.ids: set[int] = set()
        self.names: set[str] = set()
        for item in os.getenv(env_name, "").split(","):
            item = item.strip().strip("\"'").lstrip("@").strip()
            if not item:
                continue
            if item.isdigit():
                self.ids.add(int(item))
            else:
                self.names.add(item.lower())

    def __bool__(self) -> bool:
        return bool(self.ids or self.names)

    def allows(self, member) -> bool:
        return isinstance(member, discord.Member) and any(
            r.id in self.ids or r.name.lower() in self.names for r in member.roles
        )

    def __str__(self) -> str:
        return ", ".join([*sorted(map(str, self.ids)), *sorted(self.names)]) or "anyone"


# Role(s) allowed to use ANY slash command. Empty = anyone who can see the commands.
COMMAND_ROLES = RoleSpec("COMMAND_ROLE_IDS")
# Optional: only members with one of these roles may tag/untag (empty = anyone).
TAG_ROLES = RoleSpec("TAG_ROLE_IDS")

if not CHANNEL_IDS:
    log.warning("LOCATOR_CHANNEL_IDS is empty - the bot will not read any channel.")
if not COMMAND_ROLES:
    log.warning("COMMAND_ROLE_IDS is empty - ANYONE who can see the slash commands can use them.")


# ---- formatting helpers -----------------------------------------------------
def epoch(sent_at: str) -> int:
    return int(datetime.fromisoformat(sent_at).timestamp())


def dotlan(system: str) -> str:
    return f"https://evemaps.dotlan.net/system/{quote(system.replace(' ', '_'))}"


def affiliation(row) -> tuple[str, str]:
    if row["status"] == "ok":
        return row["corp_name"] or "Unknown", row["alliance_name"] or "None"
    return "Unknown", "Unknown"


def sighting_embed(row) -> discord.Embed:
    url = f"https://zkillboard.com/character/{row['character_id']}/" if row["character_id"] else None
    embed = discord.Embed(title=row["name"], url=url, colour=0x2B6CB0)
    corp, alliance = affiliation(row)
    t = epoch(row["sent_at"])
    embed.add_field(name="System", value=f"[{row['system']}]({dotlan(row['system'])})")
    if row["station"]:
        embed.add_field(name="Docked at", value=row["station"], inline=False)
    embed.add_field(name="Constellation", value=row["constellation"])
    embed.add_field(name="Region", value=row["region"])
    embed.add_field(name="Corp", value=corp)
    embed.add_field(name="Alliance", value=alliance)
    if row["tags"]:
        embed.add_field(name="Class", value=tag_label(row["tags"]))
    embed.add_field(name="Located", value=f"<t:{t}:f> (<t:{t}:R>)")
    if row["discord_user_name"]:
        embed.set_footer(text=f"Posted by {row['discord_user_name']}")
    return embed


# ---- slash command access control ---------------------------------------------
class RoleGatedTree(app_commands.CommandTree):
    """Runs before every slash command (and autocomplete) and enforces COMMAND_ROLE_IDS."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not COMMAND_ROLES:
            return True
        if COMMAND_ROLES.allows(interaction.user):
            return True
        log.info("Blocked %s (%s) from using a command: missing required role",
                 interaction.user, interaction.user.id)
        if interaction.type is discord.InteractionType.autocomplete:
            await interaction.response.autocomplete([])
        else:
            await interaction.response.send_message(
                "You don't have the required role to use this bot's commands.", ephemeral=True)
        return False


# ---- bot ----------------------------------------------------------------------
class LocatorBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True  # privileged: enable in the developer portal
        super().__init__(intents=intents)
        self.tree = RoleGatedTree(self)
        self.db = Database(DB_PATH)
        self.sheet = SheetSync(os.getenv("GOOGLE_CREDENTIALS_JSON"), os.getenv("GOOGLE_SHEET_ID"))
        self.sheet_dirty = True  # sync once on boot
        self.web: aiohttp.ClientSession | None = None

    async def setup_hook(self):
        self.web = aiohttp.ClientSession()
        if GUILD_IDS:
            for gid in GUILD_IDS:
                guild = discord.Object(id=gid)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        if not self.sheet.enabled:
            log.warning("Google Sheets not configured - spreadsheet sync disabled.")
        self.sheet_loop.start()

    async def close(self):
        if self.web:
            await self.web.close()
        self.db.close()
        await super().close()

    async def on_ready(self):
        log.info("Logged in as %s; watching channels %s", self.user, sorted(CHANNEL_IDS))
        log.info("Slash commands restricted to roles: %s", COMMAND_ROLES)
        log.info("Tag emojis: %s | tagging restricted to roles: %s",
                 {k: v for k, v in TAG_EMOJIS.items()}, TAG_ROLES)

    # ---- affiliation --------------------------------------------------------
    async def ensure_affiliation(self, name: str, force: bool = False):
        row = self.db.get_character(name)
        if row and not force and row["checked_at"] and row["status"] != "unresolved":
            age = datetime.now(timezone.utc) - datetime.fromisoformat(row["checked_at"])
            if age < AFFILIATION_TTL:
                return row
        try:
            info = await esi.resolve_character(self.web, name)
        except esi.ESIError as exc:
            log.warning("ESI lookup failed for %r: %s", name, exc)
            return row
        self.db.save_affiliation(name, info)
        self.sheet_dirty = True
        return self.db.get_character(name)

    # ---- ingest -------------------------------------------------------------
    async def ingest(self, message: discord.Message) -> int:
        """Parse one Discord message; returns the number of NEW sightings stored."""
        new = 0
        for s in parse_locator_messages(message.content):
            if self.db.add_sighting(s, message.author.id, message.author.display_name, message.id):
                new += 1
                log.info("Sighting: %s in %s (%s)", s.target, s.system, s.region)
            await self.ensure_affiliation(s.target)
        if new:
            self.sheet_dirty = True
        return new

    async def on_message(self, message: discord.Message):
        if message.author == self.user or message.channel.id not in CHANNEL_IDS:
            return
        if await self.ingest(message):
            try:
                await message.add_reaction("\u2705")
            except discord.HTTPException:
                pass

    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if after.author == self.user or after.channel.id not in CHANNEL_IDS:
            return
        await self.ingest(after)  # duplicates are ignored by the database

    # ---- tagging by emoji reaction -------------------------------------------
    @staticmethod
    def tag_for_emoji(emoji: discord.PartialEmoji):
        seen = {(emoji.name or "").replace("\ufe0f", ""), str(emoji).replace("\ufe0f", "")}
        for tag, configured in TAG_EMOJIS.items():
            if seen & set(configured):
                return tag
        return None

    @staticmethod
    def describe_emoji(emoji: discord.PartialEmoji) -> str:
        if emoji.id:
            return f"custom emoji name={emoji.name!r} id={emoji.id}"
        return f"{emoji.name} ({' '.join(f'U+{ord(c):04X}' for c in (emoji.name or ''))})"

    async def may_tag(self, guild_id, user_id, member=None) -> bool:
        if not TAG_ROLES:
            return True
        if member is None and guild_id:
            try:
                guild = self.get_guild(guild_id) or await self.fetch_guild(guild_id)
                member = guild.get_member(user_id) or await guild.fetch_member(user_id)
            except discord.HTTPException:
                return False
        return TAG_ROLES.allows(member)

    async def _reaction_message(self, payload):
        try:
            channel = self.get_channel(payload.channel_id) or await self.fetch_channel(payload.channel_id)
            return await channel.fetch_message(payload.message_id)
        except discord.HTTPException as exc:
            log.warning("Could not fetch message %s (does the bot have View Channel + Read "
                        "Message History there?): %s", payload.message_id, exc)
            return None

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if payload.user_id == self.user.id:
            return
        if payload.channel_id not in CHANNEL_IDS:
            if REACTION_DEBUG:
                log.info("Reaction in unwatched channel %s (watching %s)",
                         payload.channel_id, sorted(CHANNEL_IDS))
            return
        tag = self.tag_for_emoji(payload.emoji)
        log.info("Reaction %s on message %s -> %s", self.describe_emoji(payload.emoji),
                 payload.message_id, tag or "not a tag emoji")
        if not tag:
            return
        if not await self.may_tag(payload.guild_id, payload.user_id, payload.member):
            log.info("Ignored: user %s has none of the TAG_ROLE_IDS roles", payload.user_id)
            return
        message = await self._reaction_message(payload)
        if message is None:
            return
        sightings = parse_locator_messages(message.content)
        if not sightings:
            log.info("Message %s has no recognizable locator result; nothing to tag", message.id)
            return
        who = payload.member.display_name if payload.member else str(payload.user_id)
        for s in sightings:
            # store the sighting first (no-op if already stored), then tag - no ESI needed for this
            self.db.add_sighting(s, message.author.id, message.author.display_name, message.id)
            if self.db.set_tag(s.target, tag, who):
                log.info("Tagged %s as %s (by %s)", s.target, tag, who)
        self.sheet_dirty = True
        for s in sightings:
            try:
                await self.ensure_affiliation(s.target)
            except Exception:
                log.exception("Affiliation lookup failed for %s", s.target)

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if payload.user_id == self.user.id or payload.channel_id not in CHANNEL_IDS:
            return
        tag = self.tag_for_emoji(payload.emoji)
        if not tag or not await self.may_tag(payload.guild_id, payload.user_id):
            return
        message = await self._reaction_message(payload)
        if message is None:
            return
        for s in parse_locator_messages(message.content):
            if self.db.remove_tag(s.target, tag):
                log.info("Untagged %s as %s", s.target, tag)
                self.sheet_dirty = True

    # ---- spreadsheet --------------------------------------------------------
    @tasks.loop(seconds=SHEET_SYNC_SECONDS)
    async def sheet_loop(self):
        if not self.sheet.enabled or not self.sheet_dirty:
            return
        self.sheet_dirty = False
        try:
            overview = self.db.overview_rows()
            log_rows = self.db.log_rows(5000)
            capitals = self.db.capital_rows()
            await asyncio.to_thread(self.sheet.sync, overview, log_rows, capitals)
        except Exception:
            log.exception("Sheet sync failed; will retry")
            self.sheet_dirty = True


bot = LocatorBot()


# ---- slash commands -----------------------------------------------------------
async def name_autocomplete(interaction: discord.Interaction, current: str):
    return [app_commands.Choice(name=n, value=n) for n in bot.db.find_names(current, 25)]


@bot.tree.command(name="locate", description="Most recent known location of a character")
@app_commands.describe(name="Character name")
@app_commands.autocomplete(name=name_autocomplete)
async def locate(interaction: discord.Interaction, name: str):
    await interaction.response.defer(ephemeral=True)
    row = bot.db.latest(name)
    if not row:
        await interaction.followup.send(f"No locator results on file for **{name}**.", ephemeral=True)
        return
    await bot.ensure_affiliation(name)
    await interaction.followup.send(embed=sighting_embed(bot.db.latest(name)), ephemeral=True)


@bot.tree.command(name="add", description="Manually log a character's location")
@app_commands.describe(
    name="Character name",
    location="System or station name, e.g. Rakapas or Rakapas V - Home Guard Assembly Plant",
)
@app_commands.autocomplete(name=name_autocomplete)
async def add(interaction: discord.Interaction, name: str, location: str):
    await interaction.response.defer(ephemeral=True)
    name = " ".join(name.split())
    location = " ".join(location.split())
    if not name or not location:
        await interaction.followup.send("Give both a character name and a location.", ephemeral=True)
        return

    resolved, notes = None, []
    try:
        resolved = await esi.resolve_location(bot.web, location)
    except esi.ESIError as exc:
        log.warning("ESI location lookup failed for %r: %s", location, exc)
        notes.append("ESI was unreachable, so the constellation and region couldn't be filled in.")
    if resolved is None:
        if not notes:
            notes.append(f"Couldn't match \u201c{location}\u201d to a known system or station "
                         "(player structures can't be looked up), so it was saved as typed.")
        resolved = {"system": location, "constellation": "Unknown", "region": "Unknown", "station": ""}

    sighting = Sighting(
        target=name,
        system=resolved["system"],
        constellation=resolved["constellation"],
        region=resolved["region"],
        sent_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        agent="Manual entry",
        station=resolved["station"],
    )
    if not bot.db.add_sighting(sighting, interaction.user.id, interaction.user.display_name, None):
        await interaction.followup.send("That exact entry was already logged.", ephemeral=True)
        return
    log.info("Manual sighting: %s in %s (added by %s)", name, sighting.system, interaction.user)
    bot.sheet_dirty = True

    row = await bot.ensure_affiliation(name)
    if row is not None and row["status"] == "not_found":
        notes.append("ESI doesn't know a character by that name, so corp and alliance show Unknown. "
                     "Check the spelling.")
    await interaction.followup.send(
        content="\n".join(notes) or None,
        embed=sighting_embed(bot.db.latest(name)),
        ephemeral=True,
    )


@bot.tree.command(name="history", description="Recent sightings of a character")
@app_commands.describe(name="Character name", count="How many sightings to show (1-15)")
@app_commands.autocomplete(name=name_autocomplete)
async def history(interaction: discord.Interaction, name: str,
                  count: app_commands.Range[int, 1, 15] = 5):
    rows = bot.db.history(name, count)
    if not rows:
        await interaction.response.send_message(f"No locator results on file for **{name}**.", ephemeral=True)
        return
    lines = [
        f"<t:{epoch(r['sent_at'])}:f> \u2014 **{r['system']}** \u00b7 {r['constellation']} \u00b7 {r['region']}"
        + (f"\n\u2003\u21b3 docked at {r['station']}" if r["station"] else "")
        for r in rows
    ]
    embed = discord.Embed(title=f"{rows[0]['name']} \u2014 last {len(rows)} sightings",
                          description="\n".join(lines), colour=0x2B6CB0)
    await interaction.response.send_message(embed=embed, ephemeral=True)


TAG_CHOICES = [
    app_commands.Choice(name="Titans", value="titan"),
    app_commands.Choice(name="Supercarriers", value="super"),
]


@bot.tree.command(name="group", description="Tracked characters by corp/alliance and/or titan/supercarrier class")
@app_commands.describe(
    query="Corp or alliance name (partial match is fine)",
    kind="Only show titans or supercarriers",
)
@app_commands.rename(kind="type")
@app_commands.choices(kind=TAG_CHOICES)
async def group(interaction: discord.Interaction, query: str | None = None,
                kind: app_commands.Choice[str] | None = None):
    if not query and not kind:
        await interaction.response.send_message(
            "Give a corp/alliance name, a type (titans / supercarriers), or both.", ephemeral=True)
        return
    rows = bot.db.group_members(query, kind.value if kind else None)
    desc = " & ".join(p for p in ((kind.name if kind else None), (f"\u201c{query}\u201d" if query else None)) if p)
    if not rows:
        await interaction.response.send_message(f"No tracked characters match {desc}.", ephemeral=True)
        return
    shown = rows[:25]
    lines = []
    for r in shown:
        cls = f" **[{tag_label(r['tags'])}]**" if r["tags"] and not kind else ""
        lines.append(
            f"**{r['name']}**{cls} [{r['corp_name'] or '?'}] \u2014 {r['system']}, {r['region']} "
            f"\u00b7 <t:{epoch(r['sent_at'])}:R>"
        )
    if len(rows) > len(shown):
        lines.append(f"\u2026and {len(rows) - len(shown)} more (see the spreadsheet).")
    embed = discord.Embed(title=f"{desc} ({len(rows)})", description="\n".join(lines), colour=0x2B6CB0)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="tag", description="Mark a tracked character as a titan or supercarrier pilot")
@app_commands.describe(name="Character name", kind="Class")
@app_commands.rename(kind="type")
@app_commands.choices(kind=TAG_CHOICES)
@app_commands.autocomplete(name=name_autocomplete)
async def tag_cmd(interaction: discord.Interaction, name: str, kind: app_commands.Choice[str]):
    if not await bot.may_tag(interaction.guild_id, interaction.user.id, interaction.user):
        await interaction.response.send_message("You don't have permission to tag.", ephemeral=True)
        return
    if not bot.db.latest(name):
        await interaction.response.send_message(f"No locator results on file for **{name}**.", ephemeral=True)
        return
    added = bot.db.set_tag(name, kind.value, interaction.user.display_name)
    bot.sheet_dirty = True
    await interaction.response.send_message(
        f"**{name}** {'tagged as' if added else 'was already tagged as'} {kind.name[:-1] if kind.value=='titan' else 'Supercarrier'}.",
        ephemeral=True)


@bot.tree.command(name="untag", description="Remove a titan/supercarrier tag from a character")
@app_commands.describe(name="Character name", kind="Class")
@app_commands.rename(kind="type")
@app_commands.choices(kind=TAG_CHOICES)
@app_commands.autocomplete(name=name_autocomplete)
async def untag_cmd(interaction: discord.Interaction, name: str, kind: app_commands.Choice[str]):
    if not await bot.may_tag(interaction.guild_id, interaction.user.id, interaction.user):
        await interaction.response.send_message("You don't have permission to untag.", ephemeral=True)
        return
    removed = bot.db.remove_tag(name, kind.value)
    bot.sheet_dirty = True
    await interaction.response.send_message(
        f"Removed the tag from **{name}**." if removed else f"**{name}** wasn't tagged as {kind.name.lower()}.",
        ephemeral=True)


@bot.tree.command(name="recent", description="Most recently located characters")
@app_commands.describe(count="How many to show (1-25)")
async def recent(interaction: discord.Interaction, count: app_commands.Range[int, 1, 25] = 10):
    rows = bot.db.recent(count)
    if not rows:
        await interaction.response.send_message("No locator results on file yet.", ephemeral=True)
        return
    lines = [
        f"**{r['name']}** \u2014 {r['system']}, {r['region']} \u00b7 <t:{epoch(r['sent_at'])}:R>"
        for r in rows
    ]
    embed = discord.Embed(title="Recent sightings", description="\n".join(lines), colour=0x2B6CB0)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="refresh", description="Re-check a character's corp/alliance with ESI")
@app_commands.describe(name="Character name")
@app_commands.autocomplete(name=name_autocomplete)
async def refresh(interaction: discord.Interaction, name: str):
    await interaction.response.defer(ephemeral=True)
    if not bot.db.latest(name):
        await interaction.followup.send(f"No locator results on file for **{name}**.", ephemeral=True)
        return
    await bot.ensure_affiliation(name, force=True)
    await interaction.followup.send(embed=sighting_embed(bot.db.latest(name)), ephemeral=True)


@bot.tree.command(name="backfill", description="Import existing locator results from this channel's history")
@app_commands.describe(limit="How many past messages to scan (max 2000)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def backfill(interaction: discord.Interaction, limit: app_commands.Range[int, 1, 2000] = 500):
    if interaction.channel_id not in CHANNEL_IDS:
        await interaction.response.send_message(
            "Run this in one of the configured locator channels.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    scanned = new = 0
    async for msg in interaction.channel.history(limit=limit, oldest_first=True):
        if msg.author == bot.user:
            continue
        scanned += 1
        new += await bot.ingest(msg)
    await interaction.followup.send(
        f"Scanned {scanned} messages, added {new} new sightings.", ephemeral=True)


if __name__ == "__main__":
    bot.run(TOKEN, log_handler=None)
