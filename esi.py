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


async def _get(session: aiohttp.ClientSession, path: str):
    for attempt in range(3):
        try:
            async with session.get(
                f"{ESI_BASE}{path}",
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


_SYSTEM_CACHE: dict[int, tuple[str, str, str]] = {}


async def _system_details(session: aiohttp.ClientSession, system_id: int) -> tuple[str, str, str]:
    """(system, constellation, region) names for a system ID. Static data, so cached forever."""
    if system_id not in _SYSTEM_CACHE:
        sysd = await _get(session, f"/universe/systems/{system_id}/")
        const = await _get(session, f"/universe/constellations/{sysd['constellation_id']}/")
        region = await _get(session, f"/universe/regions/{const['region_id']}/")
        _SYSTEM_CACHE[system_id] = (sysd["name"], const["name"], region["name"])
    return _SYSTEM_CACHE[system_id]


async def resolve_location(session: aiohttp.ClientSession, text: str) -> dict | None:
    """Turn a typed system or NPC station name into system / constellation / region / station.

    Returns None if ESI doesn't know the name (e.g. a player structure).
    Raises ESIError on transient/API failures.
    """
    text = text.strip()
    if text.lower().endswith(" station"):
        text = text[: -len(" station")].strip()
    data = await _post(session, "/universe/ids/", [text])

    station = ""
    match = next((x for x in data.get("systems") or [] if x["name"].lower() == text.lower()), None)
    if match:
        system_id = match["id"]
    else:
        st = next((x for x in data.get("stations") or [] if x["name"].lower() == text.lower()), None)
        if not st:
            return None
        info = await _get(session, f"/universe/stations/{st['id']}/")
        system_id = info["system_id"]
        station = st["name"]

    system, constellation, region = await _system_details(session, system_id)
    return {"system": system, "constellation": constellation, "region": region, "station": station}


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
