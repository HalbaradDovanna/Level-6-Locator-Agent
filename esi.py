"""Minimal ESI client: character name -> id -> corp / alliance (public endpoints, no auth)."""
import asyncio
import os

import aiohttp

ESI_BASE = "https://esi.evetech.net/latest"
HEADERS = {
    "User-Agent": os.getenv("ESI_CONTACT", "eve-locator-bot (Discord)"),
    "Accept": "application/json",
}


class ESIError(Exception):
    pass


async def _post(session: aiohttp.ClientSession, path: str, payload):
    for attempt in range(3):
        try:
            async with session.post(
                f"{ESI_BASE}{path}",
                json=payload,
                headers=HEADERS,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
                if resp.status in (420, 429, 500, 502, 503, 504) and attempt < 2:
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                body = (await resp.text())[:200]
                raise ESIError(f"{path} -> HTTP {resp.status}: {body}")
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if attempt == 2:
                raise ESIError(f"{path} -> {exc!r}") from exc
            await asyncio.sleep(2)
    raise ESIError(f"{path} failed")


async def resolve_character(session: aiohttp.ClientSession, name: str) -> dict | None:
    """Return affiliation info for a character name, or None if no such character.

    Raises ESIError on transient/API failures so the caller can retry later.
    """
    data = await _post(session, "/universe/ids/", [name])
    chars = data.get("characters") or []
    match = next((c for c in chars if c["name"].lower() == name.lower()), None)
    if not match:
        return None

    char_id = match["id"]
    aff = await _post(session, "/characters/affiliation/", [char_id])
    if not aff:
        raise ESIError("empty affiliation response")
    a = aff[0]

    corp_id = a.get("corporation_id")
    alliance_id = a.get("alliance_id")
    ids = [i for i in (corp_id, alliance_id) if i]
    names = {}
    if ids:
        names = {n["id"]: n["name"] for n in await _post(session, "/universe/names/", ids)}

    return {
        "character_id": char_id,
        "name": match["name"],
        "corp_id": corp_id,
        "corp_name": names.get(corp_id),
        "alliance_id": alliance_id,
        "alliance_name": names.get(alliance_id) if alliance_id else None,
    }
