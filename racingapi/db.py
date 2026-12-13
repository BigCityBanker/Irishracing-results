"""Supabase storage for The Racing API results. New tables only (tra_*): nothing else is touched."""
import json
import re

import psycopg2
import psycopg2.extras

SCHEMA_SQL = """
create schema if not exists racing;

create table if not exists racing.tra_race (
    race_id              text primary key,
    race_date            date not null,
    region               text,
    course               text,
    course_id            text,
    off_time             text,
    off_dt               timestamptz,
    actual_off           text,
    race_name            text,
    race_type            text,
    race_class           text,
    pattern              text,
    rating_band          text,
    age_band             text,
    sex_rest             text,
    dist                 text,
    dist_y               int,
    dist_m               int,
    dist_f               text,
    going                text,
    surface              text,
    jumps                text,
    winning_time_detail  text,
    comments             text,
    non_runners          text,
    tote_win             text,
    tote_pl              text,
    tote_ex              text,
    tote_csf             text,
    tote_tricast         text,
    tote_trifecta        text,
    runners              int,
    raw                  jsonb,
    fetched_at           timestamptz default now()
);
create index if not exists tra_race_date_idx on racing.tra_race (race_date);

create table if not exists racing.tra_runner (
    race_id              text references racing.tra_race(race_id) on delete cascade,
    row_index            int,
    horse_id             text,
    horse                text,
    position             text,
    position_num         int,
    number               int,
    draw                 int,
    btn                  text,
    ovr_btn              text,
    age                  int,
    sex                  text,
    weight               text,
    weight_lbs           int,
    headgear             text,
    finish_time          text,
    official_rating      int,
    rpr                  int,
    tsr                  int,
    sp                   text,
    sp_dec               double precision,
    bsp                  double precision,
    prize                text,
    prize_currency       text,
    jockey               text,
    jockey_id            text,
    jockey_claim_lbs     int,
    trainer              text,
    trainer_id           text,
    owner                text,
    owner_id             text,
    sire                 text,
    sire_id              text,
    dam                  text,
    dam_id               text,
    damsire              text,
    damsire_id           text,
    comment              text,
    silk_url             text,
    performance_rating   text,
    speed_rating         text,
    primary key (race_id, row_index)
);
create index if not exists tra_runner_horse_idx on racing.tra_runner (horse_id);

create table if not exists racing.tra_day (
    race_date    date primary key,
    races_saved  int,
    done         boolean default false,
    error        text,
    updated_at   timestamptz default now()
);
"""

# race column -> API field
RACE_MAP = {
    "race_id": "race_id", "race_date": "date", "region": "region", "course": "course",
    "course_id": "course_id", "off_time": "off", "off_dt": "off_dt", "actual_off": "actual_off",
    "race_name": "race_name", "race_type": "type", "race_class": "class", "pattern": "pattern",
    "rating_band": "rating_band", "age_band": "age_band", "sex_rest": "sex_rest", "dist": "dist",
    "dist_y": "dist_y", "dist_m": "dist_m", "dist_f": "dist_f", "going": "going",
    "surface": "surface", "jumps": "jumps", "winning_time_detail": "winning_time_detail",
    "comments": "comments", "non_runners": "non_runners", "tote_win": "tote_win",
    "tote_pl": "tote_pl", "tote_ex": "tote_ex", "tote_csf": "tote_csf",
    "tote_tricast": "tote_tricast", "tote_trifecta": "tote_trifecta",
}
RACE_INT = {"dist_y", "dist_m"}

# runner column -> API field
RUNNER_MAP = {
    "horse_id": "horse_id", "horse": "horse", "position": "position", "number": "number",
    "draw": "draw", "btn": "btn", "ovr_btn": "ovr_btn", "age": "age", "sex": "sex",
    "weight": "weight", "weight_lbs": "weight_lbs", "headgear": "headgear",
    "finish_time": "time", "official_rating": "or", "rpr": "rpr", "tsr": "tsr", "sp": "sp",
    "sp_dec": "sp_dec", "bsp": "bsp", "prize": "prize", "prize_currency": "prize_currency",
    "jockey": "jockey", "jockey_id": "jockey_id", "jockey_claim_lbs": "jockey_claim_lbs",
    "trainer": "trainer", "trainer_id": "trainer_id", "owner": "owner", "owner_id": "owner_id",
    "sire": "sire", "sire_id": "sire_id", "dam": "dam", "dam_id": "dam_id",
    "damsire": "damsire", "damsire_id": "damsire_id", "comment": "comment",
    "silk_url": "silk_url", "performance_rating": "performance_rating",
    "speed_rating": "speed_rating",
}
RUNNER_INT = {"number", "draw", "age", "weight_lbs", "official_rating", "rpr", "tsr",
              "jockey_claim_lbs"}
RUNNER_FLOAT = {"sp_dec", "bsp"}

RACE_COLS = list(RACE_MAP) + ["runners", "raw"]
RUNNER_COLS = ["race_id", "row_index"] + list(RUNNER_MAP) + ["position_num"]


def to_int(v):
    if v is None:
        return None
    s = str(v).strip()
    return int(s) if re.fullmatch(r"-?\d+", s) else None


def to_float(v):
    try:
        f = float(str(v).strip())
        return f if f == f else None   # drop NaN
    except (TypeError, ValueError):
        return None


def blank_to_none(v):
    if v is None:
        return None
    s = str(v).strip()
    return s if s and s not in ("–", "-") else None


def race_row(r):
    row = {}
    for col, key in RACE_MAP.items():
        v = r.get(key)
        row[col] = to_int(v) if col in RACE_INT else blank_to_none(v)
    row["race_id"] = r["race_id"]
    row["race_date"] = r["date"]
    runners = r.get("runners") or []
    row["runners"] = len(runners)
    row["raw"] = json.dumps({k: v for k, v in r.items() if k != "runners"})
    return row


def runner_rows(r):
    out = []
    for i, ru in enumerate(r.get("runners") or []):
        row = {"race_id": r["race_id"], "row_index": i}
        for col, key in RUNNER_MAP.items():
            v = ru.get(key)
            if col in RUNNER_INT:
                row[col] = to_int(v)
            elif col in RUNNER_FLOAT:
                row[col] = to_float(v)
            else:
                row[col] = blank_to_none(v)
        row["position_num"] = to_int(ru.get("position"))
        out.append(row)
    return out


def connect(url):
    extra = {"sslmode": "require"} if "supabase" in url and "sslmode" not in url else {}
    conn = psycopg2.connect(url, connect_timeout=30, **extra)
    conn.autocommit = False
    return conn


def ensure_schema(conn):
    with conn.cursor() as cur:
        cur.execute(SCHEMA_SQL)
    conn.commit()


def done_days(conn):
    with conn.cursor() as cur:
        cur.execute("select race_date from racing.tra_day where done")
        return {r[0] for r in cur.fetchall()}


def save_day(conn, d, races):
    """Replace all stored races for one day with `races`, in a single transaction."""
    with conn.cursor() as cur:
        cur.execute("delete from racing.tra_race where race_date = %s", (d,))
        if races:
            rows = [[race_row(r)[c] for c in RACE_COLS] for r in races]
            psycopg2.extras.execute_values(
                cur, f"insert into racing.tra_race ({','.join(RACE_COLS)}) values %s", rows)
            runners = [[ru[c] for c in RUNNER_COLS] for r in races for ru in runner_rows(r)]
            if runners:
                psycopg2.extras.execute_values(
                    cur, f"insert into racing.tra_runner ({','.join(RUNNER_COLS)}) values %s",
                    runners, page_size=1000)
        cur.execute("""
            insert into racing.tra_day (race_date, races_saved, done, error, updated_at)
            values (%s, %s, true, null, now())
            on conflict (race_date) do update set races_saved = excluded.races_saved,
                done = true, error = null, updated_at = now()""", (d, len(races)))
    conn.commit()


def mark_failed(conn, d, error):
    with conn.cursor() as cur:
        cur.execute("""
            insert into racing.tra_day (race_date, done, error, updated_at)
            values (%s, false, %s, now())
            on conflict (race_date) do update set done = false, error = excluded.error,
                updated_at = now()""", (d, error[:500]))
    conn.commit()
