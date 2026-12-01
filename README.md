# EVE Locator Bot

A Discord bot that tracks EVE Online locator-agent results. Paste a locator mail into a channel and the bot logs where the target was, looks up their corp and alliance, mirrors everything to a Google Sheet, and lets your team look people up with slash commands.

## What it does

- **Reads locator results** pasted into watched Discord channels and ignores everything else.
- **Accepts manual entries** with `/add` when you learn a location some other way.
- **Stores every sighting** in SQLite, so a character's history is kept and "most recent" is always the newest one.
- **Resolves corp and alliance** for each character through the public ESI API (no login needed) and refreshes it every 24 hours.
- **Syncs a Google Sheet** with an Overview tab, a Capitals tab and a full Log tab.
- **Tags titan and supercarrier pilots** with an emoji reaction or a command.
- **Answers slash commands privately**, limited to the roles you choose.
- Works across **more than one Discord server**, sharing one database and one sheet.

## Message formats it recognizes

The bot looks for the in-game locator mail text. Three wordings are supported.

Target in space:

```
I found <character> for you.
From: <agent>
Sent: 2026.11.03 18:58

He is in the <system> system, <constellation> constellation of the <region> region.
```

Target docked in a station:

```
I found <character> for you.
From: <agent>
Sent: 2026.11.21 20:15

She is at <station> station in the <system> system, <constellation> constellation of <region> region.
```

The leading "the" before the system and region is optional, and the message can be wrapped in a code block. A single Discord message can contain several results.

A target in a player-owned structure may be worded differently and is not handled yet. If one shows up, the parser in `locator_parser.py` is the only file that needs extending.

## Commands

Every reply is private (only the person who ran the command sees it), and every command is limited to `COMMAND_ROLE_IDS` if you set it.

| Command | What it does |
|---|---|
| `/locate <name>` | Most recent location, with corp, alliance, class, a Dotlan link and a zKillboard link. The name autocompletes. |
| `/add <name> <location>` | Manually log a character's location without a locator mail. The location can be a system or an NPC station name, and the constellation and region are filled in from ESI. Shows as "Manual entry" in the Log tab. |
| `/history <name> [count]` | A character's last sightings, newest first (1 to 15, default 5). |
| `/recent [count]` | The most recently located characters (1 to 25, default 10). |
| `/group [query] [type]` | Tracked characters by corp or alliance (partial names work) and/or by type (Titans or Supercarriers). Give at least one. |
| `/refresh <name>` | Re-check a character's corp and alliance with ESI right now. |
| `/tag <name> <type>` | Mark a character as a Titan or Supercarrier pilot. |
| `/untag <name> <type>` | Remove that tag. |
| `/backfill [limit]` | Import locator posts already in the channel (default 500, max 2000). Needs Manage Server and only works in a watched channel. |

## Reactions

- The bot adds a ✅ to each new locator post it logs.
- React to a locator post with 🔱 to tag the character as a **Titan**, or 🛸 to tag them as a **Supercarrier**. Removing your reaction removes the tag.
- A tag belongs to the character, not to one sighting, so later locator results for them stay tagged.

## Spreadsheet

The bot creates and rebuilds these tabs itself, usually within about 20 seconds of a change:

- **Overview**: one row per character with their latest location, corp, alliance, class, last seen, who posted it and how many sightings.
- **Capitals**: tagged titans first, then supercarriers, with their latest location.
- **Log**: every sighting.

## Setup

### 1. Create the Discord bot

1. Go to <https://discord.com/developers/applications> and create a **New Application**.
2. On the **Bot** tab, reset and copy the token (this is `DISCORD_TOKEN`) and switch on **Message Content Intent**.
3. To let other people add the bot to their servers, also switch on **Public Bot**.
4. Invite it with the link below, replacing `YOUR_APPLICATION_ID` with the ID from the **General Information** page:

```
https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&permissions=66624&integration_type=0&scope=bot+applications.commands
```

   That requests the `bot` and `applications.commands` scopes and three permissions: View Channels, Read Message History and Add Reactions. The person adding the bot needs Manage Server in that server.
5. In Discord, turn on **Developer Mode** (User Settings → Advanced). Right-click the locator channel and choose **Copy Channel ID**, and do the same for your server.
6. If the locator channel is private, give the bot's role access to it.

### 2. Create the Google Sheet

1. In <https://console.cloud.google.com>, create a project and enable the **Google Sheets API** (and the **Google Drive API** if you see a 403).
2. Create a **service account**, then add a **JSON key** to it and download the file.
3. Create an empty Google Sheet and share it with the service account's `client_email` as an **Editor**.
4. Copy the sheet ID from its URL, the long string between `/d/` and `/edit`.

You don't need to create any tabs.

### 3. Deploy on Railway

1. Put these files at the top level of a GitHub repository: `bot.py`, `locator_parser.py`, `db.py`, `esi.py`, `sheets.py`, `requirements.txt` and `Procfile`.
2. In Railway, choose **New Project → Deploy from GitHub repo** and pick the repository.
3. Add a **Volume** to the service and mount it at `/data`. Without it, the database resets on every deploy.
4. Set the variables below.
5. Open the deployment logs and look for `Logged in as ...` and `Sheet synced`.

The bot needs Python 3.10 or newer. If Railway picks an older version, add a file named `.python-version` containing `3.12` to the repository.

## Configuration

Set these as Railway variables. Never commit real values to GitHub.

| Variable | Required | Description |
|---|---|---|
| `DISCORD_TOKEN` | Yes | The bot token. |
| `LOCATOR_CHANNEL_IDS` | Yes | Channel ID(s) to watch, comma-separated. Channel IDs are unique across Discord, so one list covers every server. |
| `DB_PATH` | Yes | Use `/data/locator.db` so the data lives on the volume. |
| `GUILD_ID` | Recommended | Server ID(s), comma-separated. Makes slash commands appear immediately. Without it they can take up to an hour. |
| `COMMAND_ROLE_IDS` | Recommended | Role(s) allowed to use any slash command, as role IDs, role names or a mix, comma-separated. **If empty, anyone who can see the commands can use them.** |
| `TAG_ROLE_IDS` | No | Role(s) allowed to tag and untag, including by reaction. Empty means anyone. |
| `GOOGLE_SHEET_ID` | For the sheet | The ID of the spreadsheet. |
| `GOOGLE_CREDENTIALS_JSON` | For the sheet | The entire contents of the service account JSON key. Leave out the Google variables to run without the spreadsheet. |
| `ESI_CONTACT` | No | Your name or email, sent to ESI as the user agent. |
| `AFFILIATION_TTL_HOURS` | No | How long corp and alliance are cached. Default 24. |
| `SHEET_SYNC_SECONDS` | No | How often pending changes are written to the sheet. Default 20. |
| `TITAN_EMOJI` | No | Reaction that tags a Titan. Default 🔱. |
| `SUPER_EMOJI` | No | Reaction that tags a Supercarrier. Default 🛸. |
| `REACTION_DEBUG` | No | Set to `true` to log reactions in channels the bot isn't watching. |

`TITAN_EMOJI` and `SUPER_EMOJI` accept a comma-separated list. Use a normal emoji, or the name of a custom server emoji.

To get a role ID, turn on Developer Mode, open **Server Settings → Roles**, right-click the role and choose **Copy Role ID**.

## Multiple servers

Invite the bot to each server with the link above, then add each server's locator channel ID to `LOCATOR_CHANNEL_IDS`, each server's ID to `GUILD_ID`, and any role IDs you use. All servers share one database and one spreadsheet, so anyone with the command role can see results posted in any of them. Only connect servers that are meant to share this intel.

## Files

| File | Purpose |
|---|---|
| `bot.py` | The bot: channel listener, reactions, slash commands and sheet sync loop. |
| `locator_parser.py` | Recognizes locator mails and extracts the fields. |
| `db.py` | SQLite storage for sightings, character affiliations and tags. |
| `esi.py` | ESI lookups: character name to corp and alliance. |
| `sheets.py` | Writes the Overview, Capitals and Log tabs to Google Sheets. |
| `requirements.txt` | Python dependencies. |
| `Procfile` | Runs the bot as a worker: `python bot.py`. |
| `.env.example` | A list of the variable names, with no real values. |

## Updating

Edit a file in the GitHub web editor and commit. Railway rebuilds and redeploys automatically, and the volume keeps your data. New database columns are added automatically on startup.

## Troubleshooting

- **Online but ignores posts**: check the channel ID, that the bot's role can see the channel, and that Message Content Intent is on.
- **Slash commands don't appear**: set `GUILD_ID`, and make sure the bot was invited with the `applications.commands` scope.
- **"You don't have the required role"**: the person lacks a role listed in `COMMAND_ROLE_IDS`. The startup log shows which roles were loaded.
- **Reactions don't tag anyone**: the log prints each reaction it sees and what it did with it. Check that the emoji matches `TITAN_EMOJI` or `SUPER_EMOJI`, the message is in a watched channel, and the user passes `TAG_ROLE_IDS`.
- **Sheet doesn't update**: the sheet must be shared with the service account's email, the Sheets API must be enabled, and the JSON must be pasted in full. Look for "Sheet sync failed" in the logs.
- **Corp and alliance show Unknown**: ESI probably had a hiccup. Run `/refresh <name>` and look for "ESI lookup failed" in the logs.
- **Data disappears after a deploy**: the volume isn't mounted at `/data`, or `DB_PATH` isn't `/data/locator.db`.
- **`KeyError: 'DISCORD_TOKEN'`**: the variable is missing or misspelled.
