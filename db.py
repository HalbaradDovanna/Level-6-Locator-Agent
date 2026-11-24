"""SQLite storage for sightings and character affiliations."""
import os
import sqlite3
import threading
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS sightings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    character_name TEXT NOT NULL COLLATE NOCASE,
    system TEXT NOT NULL,
    constellation TEXT NOT NULL,
    region TEXT NOT NULL,
    station TEXT,
    sent_at TEXT NOT NULL,
    agent TEXT,
    discord_message_id INTEGER,
    discord_user_id INTEGER,
    discord_user_name TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (character_name, sent_at, agent)
);
CREATE INDEX IF NOT EXISTS idx_sightings_char ON sightings (character_name, sent_at DESC);

CREATE TABLE IF NOT EXISTS characters (
    name TEXT PRIMARY KEY COLLATE NOCASE,
    canonical_name TEXT,
    character_id INTEGER,
    corp_id INTEGER,
    corp_name TEXT,
    alliance_id INTEGER,
    alliance_name TEXT,
    status TEXT NOT NULL DEFAULT 'unresolved',   -- unresolved | ok | not_found
    checked_at TEXT
);

CREATE TABLE IF NOT EXISTS character_tags (
    name TEXT NOT NULL COLLATE NOCASE,
    tag TEXT NOT NULL,                -- titan | super
    tagged_by TEXT,
    tagged_at TEXT NOT NULL,
    PRIMARY KEY (name, tag)
);
"""

TAG_LABELS = {"titan": "Titan", "super": "Supercarrier"}
_TAGS_SUBQ = "(SELECT GROUP_CONCAT(t.tag) FROM character_tags t WHERE t.name = s.character_name)"

_SELECT = """
SELECT s.id,
       COALESCE(c.canonical_name, s.character_name) AS name,
       c.character_id, c.corp_name, c.alliance_name, c.status,
       s.system, s.constellation, s.region, s.station, s.sent_at, s.agent, s.discord_user_name,
       (SELECT GROUP_CONCAT(t.tag) FROM character_tags t WHERE t.name = s.character_name) AS tags
FROM sightings s
LEFT JOIN characters c ON c.name = s.character_name
"""

# Restricts a query to each character's newest sighting.
_LATEST = (
    "s.id = (SELECT y.id FROM sightings y WHERE y.character_name = s.character_name "
    "ORDER BY y.sent_at DESC, y.id DESC LIMIT 1)"
)


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def fmt_time(iso: str) -> str:
    return iso.replace("T", " ")[:16]


def tag_label(tags_csv) -> str:
    if not tags_csv:
        return ""
    return ", ".join(TAG_LABELS.get(t, t) for t in sorted(tags_csv.split(",")))


def affiliation_strings(status, corp_name, alliance_name):
    if status == "ok":
        return corp_name or "", alliance_name or "None"
    return "", ""


class Database:
    def __init__(self, path: str):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            # migrate databases created before the station column existed
            cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(sightings)")]
            if "station" not in cols:
                self._conn.execute("ALTER TABLE sightings ADD COLUMN station TEXT")
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    # ---- writes -----------------------------------------------------------

    def add_sighting(self, s, user_id, user_name, message_id) -> bool:
        """Insert a sighting. Returns True if new, False if it was a duplicate."""
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO characters (name) VALUES (?)", (s.target,)
            )
            cur = self._conn.execute(
                """INSERT OR IGNORE INTO sightings
                   (character_name, system, constellation, region, station, sent_at, agent,
                    discord_message_id, discord_user_id, discord_user_name)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (s.target, s.system, s.constellation, s.region, s.station or None, s.sent_at,
                 s.agent, message_id, user_id, user_name),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def save_affiliation(self, name: str, info: dict | None):
        with self._lock:
            self._conn.execute("INSERT OR IGNORE INTO characters (name) VALUES (?)", (name,))
            if info is None:
                self._conn.execute(
                    "UPDATE characters SET status='not_found', checked_at=? WHERE name=?",
                    (utcnow_iso(), name),
                )
            else:
                self._conn.execute(
                    """UPDATE characters SET canonical_name=?, character_id=?, corp_id=?,
                       corp_name=?, alliance_id=?, alliance_name=?, status='ok', checked_at=?
                       WHERE name=?""",
                    (info["name"], info["character_id"], info["corp_id"], info["corp_name"],
                     info["alliance_id"], info["alliance_name"], utcnow_iso(), name),
                )
            self._conn.commit()

    # ---- reads ------------------------------------------------------------

    def get_character(self, name: str):
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM characters WHERE name = ?", (name,)
            ).fetchone()

    def latest(self, name: str):
        with self._lock:
            return self._conn.execute(
                _SELECT + " WHERE s.character_name = ? ORDER BY s.sent_at DESC, s.id DESC LIMIT 1",
                (name,),
            ).fetchone()

    def history(self, name: str, limit: int):
        with self._lock:
            return self._conn.execute(
                _SELECT + " WHERE s.character_name = ? ORDER BY s.sent_at DESC, s.id DESC LIMIT ?",
                (name, limit),
            ).fetchall()

    def recent(self, limit: int):
        with self._lock:
            return self._conn.execute(
                _SELECT + f" WHERE {_LATEST} ORDER BY s.sent_at DESC, s.id DESC LIMIT ?",
                (limit,),
            ).fetchall()

    def group_members(self, query=None, tag=None, limit: int = 200):
        where, params = [_LATEST], []
        if query:
            like = f"%{query}%"
            where.append("(c.corp_name LIKE ? OR c.alliance_name LIKE ?)")
            params += [like, like]
        if tag:
            where.append(
                "EXISTS (SELECT 1 FROM character_tags t WHERE t.name = s.character_name AND t.tag = ?)"
            )
            params.append(tag)
        with self._lock:
            return self._conn.execute(
                _SELECT + " WHERE " + " AND ".join(where)
                + " ORDER BY s.sent_at DESC, s.id DESC LIMIT ?",
                (*params, limit),
            ).fetchall()

    def set_tag(self, name: str, tag: str, user: str) -> bool:
        """Returns True if the tag was newly added."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO character_tags (name, tag, tagged_by, tagged_at) "
                "VALUES (?, ?, ?, ?)",
                (name, tag, user, utcnow_iso()),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def remove_tag(self, name: str, tag: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM character_tags WHERE name = ? AND tag = ?", (name, tag)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def capital_rows(self) -> list[list]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT t.tag, COALESCE(c.canonical_name, s.character_name) AS name,
                          c.corp_name, c.alliance_name, c.status,
                          s.system, s.station, s.constellation, s.region, s.sent_at, t.tagged_by
                   FROM character_tags t
                   JOIN sightings s ON s.character_name = t.name
                        AND s.id = (SELECT y.id FROM sightings y WHERE y.character_name = t.name
                                    ORDER BY y.sent_at DESC, y.id DESC LIMIT 1)
                   LEFT JOIN characters c ON c.name = t.name
                   ORDER BY CASE t.tag WHEN 'titan' THEN 0 ELSE 1 END, s.sent_at DESC"""
            ).fetchall()
        out = []
        for r in rows:
            corp, ally = affiliation_strings(r["status"], r["corp_name"], r["alliance_name"])
            out.append([TAG_LABELS.get(r["tag"], r["tag"]), r["name"], corp, ally, r["system"],
                        r["station"] or "", r["constellation"], r["region"],
                        fmt_time(r["sent_at"]), r["tagged_by"] or ""])
        return out

    def find_names(self, fragment: str, limit: int = 25) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT character_name FROM sightings WHERE character_name LIKE ? "
                "ORDER BY character_name LIMIT ?",
                (f"%{fragment}%", limit),
            ).fetchall()
        return [r["character_name"] for r in rows]

    # ---- spreadsheet feeds ---------------------------------------------------

    def overview_rows(self) -> list[list]:
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT COALESCE(c.canonical_name, s.character_name) AS name,
                           c.corp_name, c.alliance_name, c.status,
                           s.system, s.station, s.constellation, s.region, s.sent_at, s.discord_user_name,
                           (SELECT COUNT(*) FROM sightings x
                             WHERE x.character_name = s.character_name) AS n,
                           (SELECT GROUP_CONCAT(t.tag) FROM character_tags t
                             WHERE t.name = s.character_name) AS tags
                    FROM sightings s
                    LEFT JOIN characters c ON c.name = s.character_name
                    WHERE {_LATEST}
                    ORDER BY s.sent_at DESC, s.id DESC"""
            ).fetchall()
        out = []
        for r in rows:
            corp, ally = affiliation_strings(r["status"], r["corp_name"], r["alliance_name"])
            out.append([r["name"], corp, ally, tag_label(r["tags"]), r["system"], r["station"] or "",
                        r["constellation"], r["region"], fmt_time(r["sent_at"]),
                        r["discord_user_name"] or "", r["n"]])
        return out

    def log_rows(self, limit: int = 5000) -> list[list]:
        with self._lock:
            rows = self._conn.execute(
                _SELECT + " ORDER BY s.sent_at DESC, s.id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            corp, ally = affiliation_strings(r["status"], r["corp_name"], r["alliance_name"])
            out.append([fmt_time(r["sent_at"]), r["name"], corp, ally, r["system"],
                        r["station"] or "", r["constellation"], r["region"],
                        r["agent"] or "", r["discord_user_name"] or ""])
        return out
