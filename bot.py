import os
import json
import io
import re
from contextlib import contextmanager
from urllib.parse import quote
import gzip
import hashlib
import tempfile
from pathlib import Path
import sqlite3
import discord
from discord import app_commands

TOKEN = os.getenv("DISCORD_TOKEN")

# The master reference database is split into compressed pieces so each file
# fits GitHub's browser-upload limit. Unpack into a temporary local directory
# on startup; never overwrite the existing database or a Railway volume.
MASTER_PARTS = ['grimoire-v1.0.1-01.db.gz', 'grimoire-v1.0.1-02.db.gz', 'grimoire-v1.0.1-03.db.gz']
MASTER_SHA256 = '40fb116cd4c407e05bdc7d7b24182bcb953f6dc719a9efb289625e1a555bbb17'
_master_temp = None


def prepare_database():
    global _master_temp
    root = Path(__file__).resolve().parent
    parts = [root / name for name in MASTER_PARTS]
    missing = [part.name for part in parts if not part.is_file()]
    if missing:
        raise RuntimeError("Missing master database file(s): " + ", ".join(missing))
    _master_temp = tempfile.TemporaryDirectory(prefix="grimoire-master-")
    target = Path(_master_temp.name) / "grimoire.db"
    digest = hashlib.sha256()
    with target.open("wb") as destination:
        for part in parts:
            with gzip.open(part, "rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    destination.write(chunk)
                    digest.update(chunk)
    if digest.hexdigest() != MASTER_SHA256:
        raise RuntimeError("Master database checksum mismatch; refusing to start")
    print("Loaded Grimoire master database v1.0.1", flush=True)
    return str(target)


DB_PATH = prepare_database()

ALIASES = {
    "smol": "smolach",
    "bt": "bloodthorn",
    "dhio": "dhiothu",
    "dino": "dhiothu",
    "gele": "gelebron",
    "prot": "proteus",
    "prime": "proteus prime",
    "base": "proteus base",
    "necro": "efnisien",
    "mord": "mordris",
    "hrung": "hrungnir",
    "crom": "crom",
}

BOSS_ALIASES = {
    "smol": "smolach",
    "bt": "bloodthorn",
    "dhio": "dhiothu",
    "dino": "dhiothu",
    "gele": "gelebron",
    "mord": "mordris",
    "hrung": "hrungnir",
    "necro": "efnisien",
    "prot": "proteus",
    "prime": "proteus prime",
    "base": "proteus base",
    "crom": "crom",
}

BOSSES = {
    "mordris": {"id": 73000, "name": "Mordris", "aliases": ["mord"], "window": "20h - 36h"},
    "hrungnir": {"id": 73708, "name": "Hrungnir", "aliases": ["hrung"], "window": "22h - 38h"},
    "efnisien": {"id": 100002, "name": "Efnisien The Necromancer", "aliases": ["necro", "necromancer"], "window": "22h - 38h"},
    "gelebron": {"id": 102982, "name": "Gelebron", "aliases": ["gele"], "window": "32h - 60h"},
    "proteus base": {"id": 103027, "name": "Proteus Base", "aliases": ["prot base", "base"], "window": "18h - 18h 15m"},
    "proteus prime": {"id": 103028, "name": "Proteus Prime", "aliases": ["prot prime", "prime"], "window": "18h - 18h 15m"},
    "bloodthorn": {"id": 141966, "name": "Bloodthorn The Ravenous", "aliases": ["bt"], "window": "34h - 62h"},
    "dhiothu": {"id": 142027, "name": "Dhiothu", "aliases": ["dhio", "dino"], "window": "34h - 62h"},
    "crom": {"id": 200490, "name": "Crom's Hellborne Manikin", "aliases": ["manikin", "hellborne"], "window": "96h - 104h"},
}

RAW_DAMAGE_KEYS = {
    0: "pierce",
    1: "slash",
    2: "crush",
    3: "heat",
    4: "cold",
    5: "magic",
    6: "poison",
    7: "divine",
    8: "chaos",
    9: "true",
}

RAW_EVADE_KEYS = {
    0: "physical",
    1: "spell",
    2: "move",
    3: "wound",
    4: "weak",
    5: "mental",
}

if not TOKEN:
    raise ValueError("Missing DISCORD_TOKEN environment variable")

class GrimoireClient(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        synced = await self.tree.sync()
        print(f"Synced {len(synced)} global Grimoire command(s)", flush=True)

bot = GrimoireClient()


@contextmanager
def get_db():
    conn = sqlite3.connect(Path(DB_PATH).as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def fmt_num(value):
    if value is None:
        return "N/A"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (int, float)):
        return f"{value:,}"
    return str(value)


def fmt_resist(value):
    if value == -1:
        return "Immune"
    return fmt_num(value)


def raw_to_int(value):
    if value is None:
        return None

    value = str(value).strip()

    if value == "":
        return None

    if value.lower() in {"immune", "inf", "infinite"}:
        return -1

    try:
        return int(value)
    except ValueError:
        try:
            return int(float(value))
        except ValueError:
            return None


def raw_to_float(value):
    if value is None:
        return None

    value = str(value).strip()

    if value == "":
        return None

    try:
        return float(value)
    except ValueError:
        return None


def parse_raw_stat_pairs(raw: str) -> dict:
    """
    Parses raw Grimoire stat fields like:
    0,6000;1,6000;8,Immune
    0^6000;1^6000
    0|6000;1|6000
    """
    out = {}

    if not raw:
        return out

    for piece in str(raw).split(";"):
        piece = piece.strip()

        if not piece:
            continue

        separator = None

        if "," in piece:
            separator = ","
        elif "^" in piece:
            separator = "^"
        elif "|" in piece:
            separator = "|"

        if not separator:
            continue

        key_raw, value_raw = piece.split(separator, 1)

        key = raw_to_int(key_raw)
        value = raw_to_int(value_raw)

        if key is not None:
            out[key] = value

    return out


def apply_raw_stat_overrides(mob: dict) -> dict:
    """
    Repairs stats using the original moblist raw_text stored in the DB.

    Known moblist positions:
      13 = damage pairs
      14 = resist pairs
      15 = stars
      16 = attack range
      17 = missile speed
      19 = XP
      20 = evade pairs
      21 = fishing damage
    """
    raw = mob.get("raw_text")

    if not raw:
        return mob

    parts = str(raw).split("~")

    def part(index):
        return parts[index] if index < len(parts) else None

    damage = parse_raw_stat_pairs(part(13))
    resist = parse_raw_stat_pairs(part(14))
    evades = parse_raw_stat_pairs(part(20))

    for idx, key in RAW_DAMAGE_KEYS.items():
        if idx in damage:
            mob[f"damage_{key}"] = damage[idx]

    for idx, key in RAW_DAMAGE_KEYS.items():
        if idx in resist:
            mob[f"resist_{key}"] = resist[idx]

    for idx, key in RAW_EVADE_KEYS.items():
        if idx in evades:
            mob[f"{key}_evade"] = evades[idx]

    # Repair other frequently mis-mapped boss fields.
    stars = raw_to_int(part(15))
    attack_range = raw_to_float(part(16))
    missile_speed = raw_to_float(part(17))
    xp = raw_to_int(part(19))
    fishing_damage = raw_to_int(part(21))

    if stars is not None:
        mob["stars"] = stars
    if attack_range is not None:
        mob["attack_range"] = attack_range
    if missile_speed is not None:
        mob["missile_speed"] = missile_speed
    if xp is not None:
        mob["xp"] = xp
    if fishing_damage is not None:
        mob["fishing_damage"] = fishing_damage

    return mob


def row_to_mob(row: sqlite3.Row) -> dict:
    return apply_raw_stat_overrides(dict(row))


def find_boss(query: str):
    search = query.lower().strip()
    search = ALIASES.get(search, search)

    for key, boss in BOSSES.items():
        if search == key or search == str(boss["id"]):
            return boss

        if search == boss["name"].lower():
            return boss

        if search in boss.get("aliases", []):
            return boss

    for key, boss in BOSSES.items():
        if search in key or search in boss["name"].lower():
            return boss

    return None


def find_mob(name: str):
    search = name.lower().strip()
    search = ALIASES.get(search, search)

    if search.isdigit():
        with get_db() as conn:
            row = conn.execute(
                "SELECT * FROM mobs WHERE id = ? LIMIT 1",
                (int(search),),
            ).fetchone()

        return row_to_mob(row) if row else None

    with get_db() as conn:
        row = conn.execute(
            """
            SELECT * FROM mobs
            WHERE search_name = ?
            ORDER BY COALESCE(level, 0) DESC,
                     COALESCE(stars, 0) DESC,
                     COALESCE(health, 0) DESC
            LIMIT 1
            """,
            (search,),
        ).fetchone()

        if row is None:
            row = conn.execute(
                """
                SELECT * FROM mobs
                WHERE search_name LIKE ?
                ORDER BY COALESCE(level, 0) DESC,
                         COALESCE(stars, 0) DESC,
                         COALESCE(health, 0) DESC
                LIMIT 1
                """,
                (f"%{search}%",),
            ).fetchone()

    return row_to_mob(row) if row else None


def make_mob_embed(mob: dict) -> discord.Embed:
    title = f"{mob.get('name', 'Unknown')} (ID: {mob.get('id', 'N/A')})"
    embed = discord.Embed(title=title, color=discord.Color.red())

    general_stats = (
        f"📈 **Level:** {fmt_num(mob.get('level'))}\n"
        f"❤️ **HP:** {fmt_num(mob.get('health'))}\n"
        f"🔋 **Energy:** {fmt_num(mob.get('energy'))}"
    )

    general_stats_2 = (
        f"⚔️ **Attack:** {fmt_num(mob.get('attack'))}\n"
        f"🛡️ **Defence:** {fmt_num(mob.get('defence'))}\n"
        f"⏱️ **Attack Spd:** {fmt_num(mob.get('attack_speed'))}"
    )

    general_stats_3 = (
        f"📏 **Radius:** {fmt_num(mob.get('range'))}\n"
        f"🪙 **Gold:** {fmt_num(mob.get('gold_min'))} - {fmt_num(mob.get('gold_max'))}\n"
        f"⭐ **Exp:** {fmt_num(mob.get('xp'))}"
    )

    combat_stats = (
        f"🏹 **Atk Range:** {fmt_num(mob.get('attack_range'))}\n"
        f"🚀 **Missile Spd:** {fmt_num(mob.get('missile_speed'))}\n"
        f"👣 **Follow Range:** {fmt_num(mob.get('follow_range'))}"
    )

    misc_stats = f"😠 **Opinion:** {str(mob.get('opinion') or 'N/A').title()}"

    damage_resist = (
        f"🗡️ **Pierce:** {fmt_num(mob.get('damage_pierce'))} / {fmt_resist(mob.get('resist_pierce'))}\n"
        f"⚔️ **Slash:** {fmt_num(mob.get('damage_slash'))} / {fmt_resist(mob.get('resist_slash'))}\n"
        f"🔨 **Crush:** {fmt_num(mob.get('damage_crush'))} / {fmt_resist(mob.get('resist_crush'))}\n"
        f"🔥 **Heat:** {fmt_num(mob.get('damage_heat'))} / {fmt_resist(mob.get('resist_heat'))}\n"
        f"❄️ **Cold:** {fmt_num(mob.get('damage_cold'))} / {fmt_resist(mob.get('resist_cold'))}\n"
        f"✨ **Magic:** {fmt_num(mob.get('damage_magic'))} / {fmt_resist(mob.get('resist_magic'))}\n"
        f"☠️ **Poison:** {fmt_num(mob.get('damage_poison'))} / {fmt_resist(mob.get('resist_poison'))}\n"
        f"🌟 **Divine:** {fmt_num(mob.get('damage_divine'))} / {fmt_resist(mob.get('resist_divine'))}\n"
        f"🌑 **Chaos:** {fmt_num(mob.get('damage_chaos'))} / {fmt_resist(mob.get('resist_chaos'))}"
    )

    evasions = (
        f"🛡️ **Physical:** {fmt_num(mob.get('physical_evade'))}\n"
        f"🔮 **Spell:** {fmt_num(mob.get('spell_evade'))}\n"
        f"💨 **Movement:** {fmt_num(mob.get('move_evade'))}\n"
        f"🩸 **Wounding:** {fmt_num(mob.get('wound_evade'))}\n"
        f"🪶 **Weakening:** {fmt_num(mob.get('weak_evade'))}\n"
        f"🧠 **Mental:** {fmt_num(mob.get('mental_evade'))}"
    )

    embed.add_field(name="General Stats", value=general_stats, inline=True)
    embed.add_field(name="\u200b", value=general_stats_2, inline=True)
    embed.add_field(name="\u200b", value=general_stats_3, inline=True)
    embed.add_field(name="\u200b", value=combat_stats, inline=True)
    embed.add_field(name="\u200b", value=misc_stats, inline=True)
    embed.add_field(name="Damage / Resist", value=damage_resist, inline=True)
    embed.add_field(name="Evasions", value=evasions, inline=False)
    return embed


def fmt_seconds(seconds):
    if seconds is None:
        return "N/A"

    seconds = int(seconds)

    if seconds < 60:
        return f"{seconds}s"

    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"

    hours = minutes // 60
    rem_minutes = minutes % 60

    if rem_minutes:
        return f"{hours}h {rem_minutes}m"
    return f"{hours}h"


def chunk_lines(lines, max_len=1000):
    chunks = []
    current = ""

    for line in lines:
        if len(current) + len(line) + 2 > max_len:
            chunks.append(current)
            current = line
        else:
            current += "\n\n" + line if current else line

    if current:
        chunks.append(current)

    return chunks


# Private browsing with explicit public sharing and copyable exports.
PURPLE = 0x9474D5
PAGE_SIZE = 15
CATEGORIES = {"item": "Items & Gear", "mob": "Mobs & Bosses", "skill": "Skills", "zone": "Zones"}


def text(value):
    return discord.utils.escape_markdown(str(value))


def make_page(title, description=""):
    return discord.Embed(title=str(title)[:256], description=str(description)[:3900], color=PURPLE)


def pages_from_lines(title, lines, intro=""):
    # Preserve all records, including long individual descriptions.
    chunks = []
    current = ""
    for line in lines:
        for start in range(0, max(1, len(line)), 2900):
            part = line[start:start + 2900]
            if current and len(current) + len(part) + 1 > 3000:
                chunks.append(current)
                current = ""
            current += ("\n" if current else "") + part
    chunks.append(current or "No reference data available.")
    pages = []
    for i, chunk in enumerate(chunks):
        e = make_page(title, (intro[:700] + "\n\n" if intro else "") + chunk)
        e.set_footer(text=f"Master's Grimoire • {i+1}/{len(chunks)}")
        pages.append(e)
    return pages


def fetch(sql, args=()):
    with get_db() as conn:
        return conn.execute(sql, args).fetchall()


def search_records(category, query, page=0, zone_id=None):
    table, idcol = {"item": ("items", "id"), "mob": ("mobs", "id"), "skill": ("skills", "skill_id"), "zone": ("zones", "id")}[category]
    q = query.strip().lower()
    if category == "mob":
        alias = find_boss(q) if q in BOSS_ALIASES or q in BOSSES else None
        if alias:
            q = str(alias["id"])
        else:
            q = ALIASES.get(q, q)
    args = []
    if zone_id is not None:
        where = "id IN (SELECT mob_id FROM reference_spawns WHERE zone_id=? UNION SELECT mob_id FROM mob_spawns WHERE zone_id=?)"
        args = [zone_id, zone_id]
    elif q.isascii() and q.isdigit() and len(q) <= 18:
        where = f"{idcol}=?"
        args = [int(q)]
    else:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where = "lower(name) LIKE ? ESCAPE '\\'"
        args = [f"%{escaped}%"]
    count = fetch(f"SELECT count(*) AS n FROM {table} WHERE {where}", args)[0]["n"]
    max_page = max(0, (count - 1)//PAGE_SIZE)
    page = max(0, min(page, max_page))
    rows = fetch(f"SELECT {idcol} AS id, name FROM {table} WHERE {where} ORDER BY CASE WHEN lower(name)=? THEN 0 ELSE 1 END, name COLLATE NOCASE, {idcol} LIMIT ? OFFSET ?", [*args, q, PAGE_SIZE, page*PAGE_SIZE])
    return rows, count, page, max_page


def classes(value):
    try:
        return ", ".join(json.loads(value)) if value else None
    except (ValueError, TypeError):
        return None


def add_value(lines, label, value, suffix=""):
    if value is not None and value != "":
        lines.append(f"**{label}:** {text(fmt_num(value))}{suffix}")


def signed_stat(value):
    if isinstance(value, (int, float)):
        return ('+' if value > 0 else '') + fmt_num(value)
    return fmt_num(value)


def item_pages(item_id):
    rows = fetch("SELECT * FROM items WHERE id=?", (item_id,))
    if not rows:
        return [make_page("Item not found")]
    item = rows[0]
    details = fetch("SELECT * FROM item_details WHERE item_id=?", (item_id,))
    sources = fetch("SELECT source_key,raw_json FROM item_sources WHERE item_id=? ORDER BY source_key", (item_id,))
    raw = {r['source_key']: json.loads(r['raw_json']) for r in sources}
    codex = raw.get('codex_items', {})
    lines = []
    # Show gameplay values before flavor text so equipment is easy to compare.
    if details:
        d = details[0]
        for label, key, suffix in [("Slot", "slot", ""), ("Type", "item_type", ""), ("Level requirement", "level_required", "")]:
            add_value(lines, label, d[key], suffix)
        add_value(lines, "Classes", classes(d["classes_json"]))
        equipment = []
        for label, key, suffix in [("Armour", "armor", ""), ("Weight", "weight", ""), ("Attack speed", "attack_speed_ms", " ms"), ("Attack range", "attack_range", "")]:
            add_value(equipment, label, d[key], suffix)
        stats = fetch("SELECT category,stat_name,value FROM item_stats WHERE item_id=? ORDER BY category,stat_name", (item_id,))
        groups = {}
        for r in stats:
            if r['category'] == 'resistance_or_resource' and r['stat_name'] == 'Armour' and d['armor'] == r['value']:
                continue  # Armour is present in both normalized fields; display it once.
            groups.setdefault(r['category'], []).append((r['stat_name'], r['value']))
        if equipment:
            lines.extend(["\n**Equipment**", *equipment])
        for category, label in [("attribute", "Attributes"), ("damage", "Damage"), ("resistance_or_resource", "Combat stats & resistances"), ("ability", "Abilities"), ("evasion", "Evasions"), ("requirement", "Attribute requirements")]:
            if category in groups:
                lines.append(f"\n**{label}**")
                for name, value in groups[category]:
                    if category == 'damage' and name != 'Fishing Power':
                        name += ' Damage'
                    shown = fmt_num(value) if category == 'requirement' else signed_stat(value)
                    lines.append(f"• {text(name)}: **{text(shown)}**")
        if codex.get('rg'):
            lines.append("\n**Regeneration per tick**")
            for name, value in codex['rg'].items():
                lines.append(f"• {text(name)}: **{text(signed_stat(value))}**")
    else:
        # A few older items exist only in the earlier JS snapshot. Do not invent
        # missing data or mix older stats into a newer Codex record.
        legacy = next((v for k,v in raw.items() if k.startswith('grimoire_js_')), {})
        old = legacy.get('stats') or {}
        if old:
            lines.append("*Stats from the earlier reference snapshot.*")
            for label,key in [('Slot','slot'),('Level requirement','levelReq'),('Classes','classReq'),('Armour','armour'),('Weight','weight')]:
                add_value(lines,label,old.get(key))
            for key,label in [('attributes','Attributes & stats'),('abilities','Abilities'),('resists','Resistances (source labels)'),('evasions','Evasions'),('skillBonuses','Skill bonuses (source labels)')]:
                if old.get(key):
                    lines.append(f"\n**{label}**")
                    for name,value in old[key]:
                        lines.append(f"• {text(name)}: **{text(signed_stat(value))}**")
        else:
            lines.append("*No structured equipment stats in this reference record.*")

    skills = fetch("SELECT kind,skill_name,raw_json FROM item_skills WHERE item_id=? ORDER BY kind,ordinal", (item_id,))
    skill_groups = {}
    for r in skills:
        values = json.loads(r['raw_json'])
        name = text(r['skill_name'] or 'Unknown')
        kind = r['kind']
        if kind in {'skill_bonus', 'skill_modifier'} and len(values)>1:
            value = text(signed_stat(values[1]))
            if kind == 'skill_bonus':
                line = f"• {name}: **{value} skill points**"
            else:
                line = f"• {name}: **{value} potency**"
        elif kind == 'proc_skill':
            chance = values[3] if len(values)>3 else None
            # Standard source values are fractions; avoid presenting outliers as percentages.
            extra = f" — {chance*100:g}% chance" if isinstance(chance,(int,float)) and 0<=chance<=1 else ''
            line = f"• {name}{extra}"
        else:
            line = f"• {name}"
        skill_groups.setdefault(kind, []).append(line)
    for kind,label in [('skill_bonus','Skill point increases'),('skill_modifier','Skill damage / effect bonuses'),('granted_skill','Granted skills'),('proc_skill','Triggered skills (procs)')]:
        if skill_groups.get(kind):
            lines.extend([f"\n**{label}**", *skill_groups[kind]])
    for key,label,suffix in [('cd','Skill cooldown reductions','%'),('sh','Healing when casting a skill','')]:
        if codex.get(key):
            lines.append(f"\n**{label}**")
            for name,value in codex[key]:
                shown = fmt_num(value) if key == 'cd' else signed_stat(value)
                lines.append(f"• {text(name)}: **{text(shown)}{suffix}**")
    if item['description']:
        lines.extend(["\n**Description**",text(item['description'])])
    if details:
        prices = []
        for label,key in [('Buy price','buy_price'),('Sell price','sell_price')]:
            add_value(prices,label,d[key])
        if prices:
            lines.extend(["\n**Vendor prices**",*prices])
    return pages_from_lines(item['name'], lines, f"Item ID: `{item_id}` • Reference snapshot v1.0.1")


def source_pages(item_id):
    name = fetch("SELECT name FROM items WHERE id=?", (item_id,))
    rows = fetch("""SELECT DISTINCT m.id,m.name FROM mobs m JOIN (
        SELECT mob_id FROM mob_drops WHERE item_id=? UNION SELECT mob_id FROM static_loot_links WHERE item_id=?
        ) d ON d.mob_id=m.id ORDER BY m.name,m.id""", (item_id,item_id))
    lines = [f"• {text(r['name'])} (`{r['id']}`)" + (" — community-reported" if r['id']==200490 else "") for r in rows]
    return pages_from_lines(f"Drop sources: {name[0]['name'] if name else item_id}", lines or ["No known mob drop sources in this snapshot. This does not rule out other sources."], f"{len(rows)} known mob IDs • Not measured drop rates")


# These are observed naming prefixes, not measured drop probabilities.
LOOT_TIERS = ("Lesser", "Minor", "Greater", "Grand", "Mighty", "Majestic", "Royal", "Imperial", "Godly", "Divine", "Dark", "Shadow", "Void", "Darkscale", "Shadowscale", "Voidscale", "Darksworn", "Shadowsworn", "Voidsworn", "Condemned", "Defiled", "Accursed", "Maledicted", "Other / unclassified")
LOOT_CLASSES = ("Warrior", "Ranger", "Rogue", "Mage", "Druid", "No listed class")
LOOT_PAGE_SIZE = 15


def loot_rows(mob_id):
    rows = fetch("""SELECT d.item_id, COALESCE(i.name, min(d.item_name)) AS name,
        details.slot, details.classes_json FROM (
        SELECT item_id,item_name FROM mob_drops WHERE mob_id=? UNION ALL
        SELECT item_id,item_name FROM static_loot_links WHERE mob_id=?
        ) d LEFT JOIN items i ON i.id=d.item_id
        LEFT JOIN item_details details ON details.item_id=d.item_id
        GROUP BY d.item_id ORDER BY name COLLATE NOCASE,d.item_id""", (mob_id,mob_id))
    result = []
    for r in rows:
        name = r['name'] or 'Unknown item'
        prefix = name.split()[0].casefold() if name.split() else ''
        tier = next((t for t in LOOT_TIERS[:-1] if t.casefold()==prefix), LOOT_TIERS[-1])
        cls = classes(r['classes_json'])
        slot = r['slot'] or 'Unspecified'
        # The data labels Crom charms as Misc. Make them easy to find by name.
        if slot == 'Misc' and re.search(r'\bcharm\b', name, re.I):
            slot = 'Charm'
        result.append({'id':r['item_id'], 'name':name, 'tier':tier, 'slot':slot,
                       'classes':tuple(cls.split(', ')) if cls else ()})
    return result


def filter_loot(rows, filters):
    query = filters.get('query', '').strip().casefold()
    selected_class = filters.get('class', '')
    return [r for r in rows if
        (not filters.get('tier') or r['tier']==filters['tier']) and
        (not filters.get('slot') or r['slot']==filters['slot']) and
        (not selected_class or (selected_class=='No listed class' and not r['classes']) or selected_class in r['classes']) and
        (not query or all(word in (r['name'].casefold()+' '+str(r['id'])) for word in query.split()))]


def loot_pages(mob_id, name, rows, filters, total=None):
    total = len(rows) if total is None else total
    active = ' • '.join(text(filters[k]) for k in ('tier','class','slot','query') if filters.get(k)) or 'All drops'
    intro = f"**{len(rows):,} of {total:,} unique item IDs** • {active}\nReference loot, not live drop rates."
    if mob_id == 200490:
        intro += " Crom associations are community-reported."
    groups = [rows[i:i+LOOT_PAGE_SIZE] for i in range(0,len(rows),LOOT_PAGE_SIZE)] or [[]]
    pages=[]
    for index, group in enumerate(groups):
        lines=[f"• {text(r['name'])} (`{r['id']}`)" for r in group]
        e=make_page(f"Loot: {name}", intro+'\n\n'+ ('\n'.join(lines) if lines else 'No matching drops. Change or clear the filters.'))
        e.set_footer(text=f"Master's Grimoire • Page {index+1}/{len(groups)} • Select an item below for stats")
        pages.append(e)
    return pages


def plain_text(value):
    value = str(value or '').replace('**','').replace('`','')
    return re.sub(r'\\([*_~|>\\])', r'\1', value)


def export_pages(pages):
    blocks=[]
    for idx,e in enumerate(pages):
        lines=[plain_text(e.title)]
        if len(pages)>1: lines.append(f"Page {idx+1}/{len(pages)}")
        if e.description: lines.extend(['',plain_text(e.description)])
        for f in e.fields:
            if f.name and f.name != '\u200b': lines.append(plain_text(f.name))
            lines.append(plain_text(f.value))
        if e.footer.text: lines.extend(['',plain_text(e.footer.text)])
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks)


def loot_export(mob_id, name, rows, filters, total):
    active=' | '.join(f'{k.title()}: {v}' for k,v in filters.items() if v) or 'All drops'
    lines=[f'Loot: {name}', f'{len(rows)} of {total} unique item IDs', active,
           'Reference loot, not live drop rates.']
    if mob_id==200490: lines.append('Crom associations are community-reported.')
    lines.append('')
    lines.extend(f"{r['name']} (ID: {r['id']}) | {r['slot']} | {', '.join(r['classes']) or 'No listed class'}" for r in rows)
    if not rows: lines.append('No matching drops.')
    return '\n'.join(lines)


def export_file(content, filename):
    return discord.File(io.BytesIO(content.encode('utf-8')), filename=filename)


async def share_record(interaction, pages, page, content, filename):
    kwargs={'embed':pages[page], 'ephemeral':False, 'allowed_mentions':discord.AllowedMentions.none()}
    # Long records get a complete text attachment, not just the visible page.
    if len(pages)>1:
        kwargs['file']=export_file(content,filename)
    await interaction.response.send_message(**kwargs)


async def copy_record(interaction, content, filename):
    kwargs={'ephemeral':True, 'allowed_mentions':discord.AllowedMentions.none()}
    if len(content.encode('utf-16-le'))//2 <= 1800 and '```' not in content:
        kwargs['content']='```text\n'+content+'\n```'
    else:
        kwargs['content']='Complete copyable text export:'
        kwargs['file']=export_file(content,filename)
    await interaction.response.send_message(**kwargs)


def mob_pages(mob_id, section="stats"):
    rows = fetch("SELECT * FROM mobs WHERE id=?", (mob_id,))
    if not rows:
        return [make_page("Mob not found")]
    mob = row_to_mob(rows[0]); name = mob["name"]
    if section == "stats":
        e = make_mob_embed(mob); e.color = PURPLE
        e.set_footer(text="Master's Grimoire • Reference values, not live measurements")
        return [e]
    if section == "drops":
        return loot_pages(mob_id, name, loot_rows(mob_id), {})
    if section == "spawns":
        rows = fetch("""SELECT s.*,z.name AS zone_name FROM mob_spawns s LEFT JOIN zones z ON z.id=s.zone_id WHERE s.mob_id=? ORDER BY s.zone_id,s.id""", (mob_id,))
        lines = []
        for r in rows:
            timer = fmt_seconds(r['min_spawn_secs'])
            if r['min_spawn_secs'] != r['max_spawn_secs']: timer += " – " + fmt_seconds(r['max_spawn_secs'])
            coords = f"X {r['x']:g}, Z {r['z']:g}" if r['x'] is not None and r['z'] is not None else "Coordinates unavailable"
            lines.append(f"**{text(r['zone_name'] or r['zone_key'] or 'Unknown zone')}** — {coords}\nReference respawn: {timer}")
        return pages_from_lines(f"Spawns: {name}", lines, f"{len(rows)} spawn records • Not current server timers")
    lines = []
    details = fetch("SELECT raw_json FROM mob_details WHERE mob_id=?", (mob_id,))
    if details:
        data = json.loads(details[0]['raw_json'])
        for note in data.get('notes') or []:
            lines.append(f"• {text(note)}")
    profiles = fetch("""SELECT s.*,p.quality_source FROM boss_mechanic_skills s JOIN boss_mechanics p ON p.profile_id=s.profile_id WHERE p.mob_id=? ORDER BY s.profile_id,s.ordinal""", (mob_id,))
    if profiles:
        lines.append("\n**Reference combat profiles**")
        for r in profiles:
            raw = json.loads(r['raw_json']); line = f"• **{text(r['skill_name'] or 'Unknown')}**"
            if raw.get('damage') is not None: line += f" — {fmt_num(raw['damage'])} {text(raw.get('damageType') or 'damage')}"
            if r['cooldown_seconds'] is not None: line += f" • CD {r['cooldown_seconds']:g}s"
            if r['interval_seconds'] is not None: line += f" • interval {r['interval_seconds']:g}s"
            line += f" ({text(r['quality_source'] or 'source unspecified')})"
            lines.append(line)
    skills = fetch("SELECT DISTINCT skill_id,skill_name FROM mob_skills WHERE mob_id=? ORDER BY skill_name", (mob_id,))
    if skills:
        lines.append("\n**Known skills**")
        lines.extend(f"• {text(r['skill_name'] or 'Unknown')} (`{r['skill_id']}`)" for r in skills)
    scripts = fetch("SELECT DISTINCT s.id,s.message FROM mob_scripts ms JOIN scripts s ON s.id=CAST(ms.extra AS INTEGER) WHERE ms.mob_id=? ORDER BY s.id", (mob_id,))
    if scripts:
        lines.append("\n**Script messages**")
        lines.extend(f"• {text(str(r['message'] or 'No message').replace('<MN>',name))} (`{r['id']}`)" for r in scripts)
    return pages_from_lines(f"Mechanics: {name}", lines, "Source estimates and scripts; not a guaranteed fight guide.")


def skill_pages(skill_id):
    rows = fetch("SELECT * FROM skills WHERE skill_id=?", (skill_id,))
    if not rows: return [make_page("Skill not found")]
    r = rows[0]; lines = []
    for label,key,suffix in [("Target","target",""),("Damage type","damage_type",""),("Ability","ability",""),("Cast time","cast_seconds","s"),("Cooldown","cooldown_seconds","s"),("Range","range_m"," m"),("Maximum level","max_level","")]:
        add_value(lines,label,r[key],suffix)
    add_value(lines,"Classes",classes(r['classes_json']))
    return pages_from_lines(r['name'], lines, f"Skill ID: `{skill_id}` • Available reference values")


def zone_pages(zone_id):
    rows = fetch("SELECT * FROM zones WHERE id=?",(zone_id,))
    if not rows: return [make_page("Zone not found")]
    r=rows[0]
    n=fetch("SELECT COUNT(*) AS n FROM (SELECT mob_id FROM reference_spawns WHERE zone_id=? UNION SELECT mob_id FROM mob_spawns WHERE zone_id=?)",(zone_id,zone_id))[0]['n']
    return [make_page(r['name'],f"Zone ID: `{zone_id}`\nKnown mob IDs: **{n:,}**\n\nChoose Browse Mobs to explore this zone's records.")]


class SearchModal(discord.ui.Modal):
    def __init__(self, owner, category):
        super().__init__(title=f"Search {CATEGORIES[category]}")
        self.owner=owner; self.category=category
        self.query=discord.ui.TextInput(label="Name or ID", placeholder="Partial names work too", max_length=100)
        self.add_item(self.query)

    async def on_submit(self, interaction):
        await show_results(interaction,self.owner,self.category,str(self.query.value))


class Menu(discord.ui.View):
    def __init__(self, owner):
        super().__init__(timeout=900)
        self.owner=owner

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner:
            await interaction.response.send_message("Open your own menu with /grimoire.", ephemeral=True)
            return False
        return True

    async def on_error(self, interaction, error, item):
        import traceback
        traceback.print_exception(type(error), error, error.__traceback__)
        if not interaction.response.is_done():
            await interaction.response.send_message("Couldn't open that record. Try /grimoire again.", ephemeral=True)
        else:
            await interaction.followup.send("Couldn't open that record. Try /grimoire again.",ephemeral=True)

    def button(self, label, callback, row=0, style=discord.ButtonStyle.secondary, disabled=False):
        b=discord.ui.Button(label=label, row=row, style=style, disabled=disabled)
        b.callback=callback; self.add_item(b)

    def home_button(self,row=0):
        async def go(i): await show_home(i,self.owner)
        self.button("Home",go,row)

    def search_button(self,category,row=0,label="Search"):
        async def go(i): await i.response.send_modal(SearchModal(self.owner,category))
        self.button(label,go,row,discord.ButtonStyle.primary)

    def select(self,options,callback,row=1,placeholder="Select a record"):
        s=discord.ui.Select(options=options,row=row,placeholder=placeholder)
        async def go(i): await callback(i,s.values[0])
        s.callback=go; self.add_item(s)


async def replace_message(interaction,embed,view):
    await interaction.response.edit_message(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())


def home(owner):
    e=make_page("📖 Master's Grimoire", "Explore Dal Riata's reference library. Choose a category to search by name or ID, or browse a zone.\n\n**Master database v1.0.1** • Includes Valley of the Ancients and Crom reference records.\nBrowse privately, then use Share or Copy Text on a record.")
    v=Menu(owner)
    for category,label in CATEGORIES.items(): v.search_button(category,0,label)
    async def bosses(i):
        ev=make_page("Boss directory", "Choose a boss to view stats, drops, spawns and mechanics.")
        vv=Menu(owner);vv.home_button();vv.search_button('mob')
        opts=[discord.SelectOption(label=b['name'][:100],value=str(b['id'])) for b in BOSSES.values()]
        async def chosen(inter,x): await show_detail(inter,owner,'mob',int(x))
        vv.select(opts,chosen)
        await replace_message(i,ev,vv)
    async def valley(i): await show_detail(i,owner,'zone',27)
    async def info(i):
        counts=[f"**{label}:** {fetch(f'SELECT COUNT(*) AS n FROM {table}')[0]['n']:,}" for label,table in [('Items','items'),('Mobs','mobs'),('Skills','skills'),('Spawn records','mob_spawns')]]
        ev=make_page("Database information", "\n".join(counts)+"\n\nStatic reference snapshot; not a live game feed. Missing and estimated values remain source-labeled where available.")
        vv=Menu(owner);vv.home_button();await replace_message(i,ev,vv)
    v.button("Boss Directory",bosses,1,discord.ButtonStyle.primary)
    v.button("Valley of the Ancients",valley,1)
    v.button("Database Info",info,1)
    return e,v


async def show_home(interaction,owner):
    e,v=home(owner);await replace_message(interaction,e,v)


async def show_results(interaction,owner,category,query,page=0,zone_id=None):
    rows,total,page,last=search_records(category,query,page,zone_id)
    title=f"{CATEGORIES[category]} • Search results" if zone_id is None else "Zone mobs"
    e=make_page(title,f"{text(query)}\n**{total:,} matches** • Page {page+1}/{last+1}" + ("\nSelect a record below." if rows else "\nTry a different name or ID."))
    v=Menu(owner);v.home_button();v.search_button(category)
    if zone_id is not None:
        async def zone_back(i): await show_detail(i,owner,'zone',zone_id)
        v.button("Zone",zone_back)
    if rows:
        opts=[discord.SelectOption(label=str(r['name'])[:100] or 'Unknown',value=str(r['id']),description=f"ID: {r['id']}") for r in rows]
        async def chosen(i,x): await show_detail(i,owner,category,int(x),back=(category,query,page,zone_id))
        v.select(opts,chosen)
    if last:
        async def prev(i): await show_results(i,owner,category,query,page-1,zone_id)
        async def nxt(i): await show_results(i,owner,category,query,page+1,zone_id)
        v.button("Previous",prev,2,disabled=page==0);v.button("Next",nxt,2,disabled=page>=last)
    await replace_message(interaction,e,v)


class LootNameModal(discord.ui.Modal):
    def __init__(self, owner, mob_id, filters, back):
        super().__init__(title='Filter loot by name or ID')
        self.owner=owner; self.mob_id=mob_id; self.filters=dict(filters); self.back=back
        self.query=discord.ui.TextInput(label='Name or ID (blank clears filter)', required=False,
            default=filters.get('query',''), max_length=100)
        self.add_item(self.query)

    async def on_submit(self, interaction):
        if interaction.user.id != self.owner:
            await interaction.response.send_message('Open your own menu with /grimoire.',ephemeral=True)
            return
        await show_loot(interaction,self.owner,self.mob_id,dict(self.filters,query=str(self.query.value).strip()),back=self.back)


async def show_loot(interaction,owner,mob_id,filters=None,page=0,back=None):
    filters=dict(filters or {})
    mobs=fetch('SELECT name FROM mobs WHERE id=?',(mob_id,))
    name=mobs[0]['name'] if mobs else str(mob_id)
    all_rows=loot_rows(mob_id)
    rows=filter_loot(all_rows,filters)
    pages=loot_pages(mob_id,name,rows,filters,len(all_rows))
    page=max(0,min(page,len(pages)-1))
    v=Menu(owner)
    async def boss(i): await show_detail(i,owner,'mob',mob_id,back=back)
    async def search(i): await i.response.send_modal(LootNameModal(owner,mob_id,filters,back))
    async def clear(i): await show_loot(i,owner,mob_id,back=back)
    content=loot_export(mob_id,name,rows,filters,len(all_rows))
    filename=f'grimoire-loot-{mob_id}.txt'
    async def share(i): await share_record(i,pages,page,content,filename)
    async def copy(i): await copy_record(i,content,filename)
    v.button('Boss Stats',boss);v.button('Filter Name',search,style=discord.ButtonStyle.primary)
    v.button('Clear',clear);v.button('Share',share,style=discord.ButtonStyle.success);v.button('Copy Text',copy)
    def add_filter(key,label,values,row):
        values=list(values)
        opts=[discord.SelectOption(label=f'All {label}',value='__all__',default=not filters.get(key))]
        opts.extend(discord.SelectOption(label=x[:100],value=x,default=filters.get(key)==x) for x in values)
        async def chosen(i,x):
            await show_loot(i,owner,mob_id,dict(filters,**{key:'' if x=='__all__' else x}),back=back)
        v.select(opts,chosen,row,placeholder=f'Filter by {label.lower()}')
    add_filter('tier','Tiers',[t for t in LOOT_TIERS if any(r['tier']==t for r in all_rows)],1)
    add_filter('class','Classes',[c for c in LOOT_CLASSES if any(c in r['classes'] or (c=='No listed class' and not r['classes']) for r in all_rows)],2)
    add_filter('slot','Slots',sorted({r['slot'] for r in all_rows}),3)
    visible=rows[page*LOOT_PAGE_SIZE:(page+1)*LOOT_PAGE_SIZE]
    opts=[]
    if page>0: opts.append(discord.SelectOption(label='← Previous page',value='prev'))
    if page<len(pages)-1: opts.append(discord.SelectOption(label='Next page →',value='next'))
    opts.extend(discord.SelectOption(label=r['name'][:100],value=str(r['id']),description=f"ID {r['id']} • {r['slot']}"[:100]) for r in visible if r['id'] is not None)
    if opts:
        async def chosen_item(i,x):
            if x in ('prev','next'):
                await show_loot(i,owner,mob_id,filters,page+(-1 if x=='prev' else 1),back)
            else:
                await show_detail(i,owner,'item',int(x),loot_back=(mob_id,filters,page,back))
        v.select(opts,chosen_item,4,placeholder='Open item stats or change page')
    await replace_message(interaction,pages[page],v)


async def show_detail(interaction,owner,category,record_id,section='stats',page=0,back=None,loot_back=None):
    if category=='mob' and section=='drops':
        await show_loot(interaction,owner,record_id,back=back)
        return
    if category=='item': pages=source_pages(record_id) if section=='sources' else item_pages(record_id)
    elif category=='mob': pages=mob_pages(record_id,section)
    elif category=='skill': pages=skill_pages(record_id)
    else: pages=zone_pages(record_id)
    page=max(0,min(page,len(pages)-1));v=Menu(owner);v.home_button();v.search_button(category)
    if loot_back is not None:
        async def go_loot(i): await show_loot(i,owner,*loot_back)
        v.button("Back to Loot",go_loot)
    elif back is not None:
        async def go_back(i): await show_results(i,owner,*back)
        v.button("Back to Results",go_back)
    content=export_pages(pages)
    filename=f'grimoire-{category}-{record_id}-{section}.txt'
    async def share(i): await share_record(i,pages,page,content,filename)
    async def copy(i): await copy_record(i,content,filename)
    v.button('Share',share,style=discord.ButtonStyle.success)
    v.button('Copy Text',copy)
    def section_button(label,key):
        async def go(i): await show_detail(i,owner,category,record_id,key,0,back,loot_back)
        v.button(label,go,1,discord.ButtonStyle.primary if section==key else discord.ButtonStyle.secondary,disabled=section==key)
    if category=='item':
        section_button('Stats','stats');section_button('Drop Sources','sources')
    elif category=='mob':
        for label,key in [('Stats','stats'),('Loot','drops'),('Spawns','spawns'),('Mechanics','mechanics')]: section_button(label,key)
    elif category=='zone':
        async def browse(i): await show_results(i,owner,'mob',f'Zone {record_id}',zone_id=record_id)
        v.button('Browse Mobs',browse,1,discord.ButtonStyle.primary)
    if len(pages)>1:
        async def prev(i): await show_detail(i,owner,category,record_id,section,page-1,back,loot_back)
        async def nxt(i): await show_detail(i,owner,category,record_id,section,page+1,back,loot_back)
        v.button('Previous',prev,2,disabled=page==0);v.button('Next',nxt,2,disabled=page==len(pages)-1)
    await replace_message(interaction,pages[page],v)


@bot.tree.command(name="grimoire",description="Open the interactive Celtic Heroes encyclopedia")
async def grimoire(interaction: discord.Interaction):
    e,v=home(interaction.user.id)
    await interaction.response.send_message(embed=e,view=v,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} • /grimoire interactive menu",flush=True)


if __name__ == "__main__":
    bot.run(TOKEN)
