#!/usr/bin/env python3
"""
Falcon BMS 4.38 Multi-Flight Tactical Engagement (.tac) Builder

A general-purpose, zero-dependency Python library and CLI for synthesizing
custom Falcon BMS 4.38 KTO Tactical Engagements with:
  - Arbitrary numbers of Squadrons, Packages, and Flights (1-ship to 4-ship)
  - Multi-squadron player selection (e.g. freely hop into F-16 or F/A-18E in 2D)
  - Airborne spawns in tight multi-flight formations with exact heading & airspeed
  - Exact WayPointClass (5-target BMS 4.38 format), FlightClass (synced
    plane_stats[4] so there are never ghost 2D slots), PackageClass,
    SquadronClass, TaskForceClass (steaming carriers), and .cmp SquadronInfo
  - Automatic Falcon4_WLD.xml pylon loadout validation & round-trip parse_te.py check

CLI Presets:
    python te_builder.py carrier-landing --name TE_Super_Hornet_Carrier_Landing
    python te_builder.py mountain-dogfight --name TE_24v24_Mountain_Guns_Only
    python te_builder.py carrier-strike --name TE_3Carrier_Coastal_Strike
"""

import argparse
import math
import struct
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import parse_te
from make_te import (
    KM_TO_NM,
    f4_lzss_compress_literal,
    find_unit_headers,
    get_aircraft_fuel_weight,
    pack_tac,
    resolve_exact_aircraft,
    set_null_terminated_field,
    unpack_tac_ordered,
    validate_loadout,
)
from query_bms_db import load_wld

FEET_PER_KM = 3280.8399  # KTO grid cell (1 km) in Falcon world feet
KTO_TIMEZONE = 9         # Data\Terrdata\korea\weather\Weather.ini: TimeZone 9 (KST = UTC+9)
KTO_WEATHER_LAT = 37.0   # Weather.ini Latitude 37
KTO_WEATHER_LON = 126.0  # Weather.ini Longitude 126


def solar_sunset_utc_ms(year: int, month: int, day: int, lat_deg: float = KTO_WEATHER_LAT, lon_deg: float = KTO_WEATHER_LON) -> int:
    """Compute astronomical sunset time in UTC milliseconds for a given date and lat/lon."""
    doy = (date(year, month, day) - date(year, 1, 1)).days + 1
    gamma = 2.0 * math.pi / 365.0 * (doy - 1)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma)
        - 0.040849 * math.sin(2 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma)
        + 0.00148 * math.sin(3 * gamma)
    )
    lat = math.radians(lat_deg)
    cos_ha = (math.cos(math.radians(90.833)) / (math.cos(lat) * math.cos(decl))) - math.tan(lat) * math.tan(decl)
    ha_deg = math.degrees(math.acos(max(-1.0, min(1.0, cos_ha))))
    noon_utc_min = 720.0 - 4.0 * lon_deg - eqtime
    sunset_utc_min = (noon_utc_min + 4.0 * ha_deg) % 1440.0
    return int(round(sunset_utc_min * 60_000.0))


def parse_time_spec_utc_ms(
    time_spec: str,
    year: int,
    month: int,
    day: int,
    tz_offset: int = KTO_TIMEZONE,
    lat_deg: float = KTO_WEATHER_LAT,
    lon_deg: float = KTO_WEATHER_LON,
) -> int:
    """Parse a time specification into Falcon BMS .cmp CurrentTime (UTC milliseconds).

    Accepts:
      - 'noon'             -> 12:00 local (03:00Z in KTO)
      - 'sunset'           -> astronomical sunset on (year, month, day)
      - 'sunset-30' / '+N' -> N minutes before/after sunset
      - 'HH:MM'            -> local theater time (converted to UTC via tz_offset)
      - 'HH:MMZ'           -> explicit UTC (Zulu) time
    """
    s = time_spec.strip().lower()
    if s == "noon":
        return ((12 - tz_offset) % 24) * 3_600_000
    if s.startswith("sunset"):
        base_ms = solar_sunset_utc_ms(year, month, day, lat_deg, lon_deg)
        rest = s[len("sunset"):].strip()
        if rest:
            offset_min = int(rest)  # e.g. '-30' or '+15'
            base_ms = (base_ms + offset_min * 60_000) % 86_400_000
        # Round to nearest whole minute for crisp clock display
        return int(round(base_ms / 60_000.0)) * 60_000
    is_utc = s.endswith("z")
    if is_utc:
        s = s[:-1]
    hh, mm = (int(p) for p in s.split(":"))
    if not is_utc:
        hh = (hh - tz_offset) % 24
    return (hh * 3600 + mm * 60) * 1000


def set_cmp_current_time(cmp_raw: bytearray, new_time_ms: int):
    """Update .cmp CurrentTime (UTC ms) at offset +0 and all matching news-log timestamps."""
    old_time_ms = struct.unpack_from("<I", cmp_raw, 0)[0]
    struct.pack_into("<I", cmp_raw, 0, new_time_ms)
    # Also update matching timestamps in the .cmp event/news table (~2100..2800)
    old_pat = struct.pack("<I", old_time_ms)
    pos = 2100
    while pos < min(3000, len(cmp_raw) - 4):
        idx = cmp_raw.find(old_pat, pos, min(3000, len(cmp_raw)))
        if idx == -1:
            break
        struct.pack_into("<I", cmp_raw, idx, new_time_ms)
        pos = idx + 4


def write_companion_twx(
    bms_dir: Path,
    output_tac: Path,
    year: int,
    month: int,
    day: int,
    time_ms: int,
    weather_type: int = 0,
    inclement_temp_c: int | None = None,
    cloud_base_ft: int | None = None,
    lock_forecast: bool = False,
):
    """Write a companion .twx weather/date sidecar (ver=8) so BMS locks exact date & weather.

    weather_type: 0 = SUNNY, 1 = FAIR, 2 = POOR, 3 = INCLEMENT.
    Selects a matching stock BMS 4.38 .twx template:
      - 0: TE_BMS_02_F-15C_Defense.twx  (SUNNY)
      - 1: TE_BMS_01_Low_Level.twx      (FAIR)
      - 2: TE_BMS_06_F-18C_QRA.twx      (POOR)
      - 3: TE_BMS_07_Deep Strike.twx    (INCLEMENT — 99% overcast, rain, 994 hPa, carrier-safe sea state;
                                         NOTE: TE_BMS_00_Benchmark_Test.twx uses 952 hPa extreme swell
                                         that causes +/-2 deg carrier deck roll/pitch at spawn!)
    """
    camp_dir = bms_dir / "Data" / "Campaign"
    tmpl_by_wtype = {
        0: camp_dir / "TE_BMS_02_F-15C_Defense.twx",
        1: camp_dir / "TE_BMS_01_Low_Level.twx",
        2: camp_dir / "TE_BMS_06_F-18C_QRA.twx",
        3: camp_dir / "TE_BMS_07_Deep Strike.twx",
    }
    tmpl_twx = tmpl_by_wtype.get(weather_type, camp_dir / "TE_BMS_01_Low_Level.twx")
    if not tmpl_twx.exists():
        tmpl_twx = camp_dir / "TE_BMS_01_Low_Level.twx"
    raw = bytearray(tmpl_twx.read_bytes())
    old_t = struct.unpack_from("<I", raw, 16)[0]
    # Patch header: version=8, year, month, day, time_ms_utc, wtype (+20), wtype2 (+24)
    struct.pack_into("<7I", raw, 0, 8, year, month, day, time_ms, weather_type, weather_type)
    # Patch any secondary occurrence of old_t in the 728-byte weather struct (e.g. +244)
    old_pat = struct.pack("<I", old_t)
    pos = 28
    while True:
        idx = raw.find(old_pat, pos)
        if idx == -1:
            break
        struct.pack_into("<I", raw, idx, time_ms)
        pos = idx + 4
    # Lock all 6 forecast slots (+248, +256, +264, +272, +280, +288) to weather_type if requested
    if lock_forecast and len(raw) >= 292:
        for foff in (248, 256, 264, 272, 280, 288):
            struct.pack_into("<i", raw, foff, weather_type)
    # Optional stratus cloud base override in feet (+52, +184 float -base, +652)
    if cloud_base_ft is not None and len(raw) >= 656:
        struct.pack_into("<i", raw, 52, cloud_base_ft)
        struct.pack_into("<f", raw, 184, float(-cloud_base_ft))
        struct.pack_into("<i", raw, 652, cloud_base_ft)
    # Optional temperature override for INCLEMENT (+708 = temps[3] in deg C, e.g. +10 for heavy rain vs -6 snow)
    if inclement_temp_c is not None and weather_type == 3 and len(raw) >= 712:
        struct.pack_into("<i", raw, 708, inclement_temp_c)
    twx_path = output_tac.with_suffix(".twx")
    twx_path.write_bytes(bytes(raw))
    return twx_path

# Verified Falcon BMS 4.38 callsign IDs (Strings.txt = 2000 + cs_id)
CALLSIGNS = {
    "Panther": 13,
    "Spade": 15,
    "Viper": 16,
    "Mako": 18,
    "Cobra": 20,
    "Hornet": 25,
    "Vulture": 30,
    "Tiger": 51,
    "Ramrod": 53,
    "Devil": 56,
    "Lancer": 57,
    "Eagle": 61,
    "Rapier": 98,
    "Poacher": 102,
    "Cowboy": 109,
    "Lobo": 117,
    "Hunter": 122,
    "Fury": 130,
    "Texaco": 143,
    "Chalice": 145,
    "Sentry": 146,
    "Magic": 148,
    "Shark": 158,
}

# Verified KTO static airbases from Te_New_Nt.tac + CampObjData.XML (matching team owners)
KTO_AIRBASES = {
    "Osan": {"vu": 1395, "grid": (469, 354), "team": 1, "name": "Osan AB (RKSO)"},
    "Gunsan": {"vu": 998, "grid": (432, 224), "team": 1, "name": "Gunsan AB (RKJK)"},
    "Gangneung": {"vu": 934, "grid": (638, 429), "team": 2, "name": "Gangneung AB (RKNN)"},
    "Sunan": {"vu": 1202, "grid": (353, 593), "team": 6, "name": "Sunan Intl Airport (ZKPY)"},
    "Kuum-Ni": {"vu": 1432, "grid": (546, 552), "team": 6, "name": "Kuum-Ni Airbase"},
    "Kalma": {"vu": 967, "grid": (509, 584), "team": 6, "name": "Kalma Airport (ZKWS)"},
}

# Verified Falcon BMS 4.38 US Navy CVN Carrier Strike Group TaskForce CtIdx & full-strength ship rosters
USN_CVN_CSGS = {
    "CVN-71": {"ct": 1767, "roster": 0x00055555, "name": "USS Theodore Roosevelt (CVN-71)"},
    "CVN-70": {"ct": 2155, "roster": 0x00055555, "name": "USS Carl Vinson (CVN-70)"},
    "CVN-65": {"ct": 2279, "roster": 0x00015555, "name": "USS Enterprise (CVN-65)"},
}


@dataclass
class WaypointSpec:
    gx: int
    gy: int
    alt_ft: int
    arrive_ms: int
    action: int = 0
    route_action: int = 0
    formation: int = 0x41  # 0x41 = Wedge, 0x80 = Finger Four / Combat Spread
    flags: int = 0
    target_vu: int | None = None
    target_building: int = 255
    depart_ms: int | None = None


@dataclass
class FlightSpec:
    vu_id: int
    camp_id: int
    pkg_vu: int
    pkg_camp_id: int
    sq_vu: int
    team: int
    aircraft: str
    count: int  # 1..4
    slot_start: int  # starting 2-bit slot index in Squadron roster (0, 2, 4, ...)
    spawn_grid: tuple[int, int]
    spawn_alt_ft: int
    cur_wp: int  # 1-indexed next waypoint
    mission: int  # e.g. 7=SWEEP, 9=INTERCEPT, 40=TRAINING
    last_dir: int  # 0=N, 1=NE, 2=E, 3=SE, 4=S, 5=SW, 6=W, 7=NW, 8=Here(ground)
    callsign_id: int
    callsign_num: int
    loadout: dict[int, tuple[int, int]]
    waypoints: list[WaypointSpec]
    fuel_burnt: int = 0
    tot_ms: int = 0
    mot_ms: int = 0
    mission_target: int = 0
    pkg_target_grid: tuple[int, int] = (0, 0)
    pkg_target_vu: int = 0
    priority: int = 180
    uflags: int = 0x00101080


@dataclass
class SquadronSpec:
    vu_id: int
    camp_id: int
    team: int
    aircraft: str
    airbase_vu: int
    airbase_grid: tuple[int, int]
    display_name: str
    roster: int = 0xAAAAAAAA  # 32 aircraft across all 16 2-bit slots (supports up to 8x 4-ships)
    strength: int = 24
    specialty: int = 1  # 1 = Air-to-Air Fighter
    pilot_skill: int = 4  # 0=Recruit, 1=Cadet, 2=Rookie, 3=Veteran, 4=Ace


def compass_dir(dx: float, dy: float) -> int:
    """Convert a (dx, dy) KTO grid delta into Falcon 4 CampaignDirection (0=N..7=NW)."""
    if dx == 0 and dy == 0:
        return 8
    # Angle clockwise from North (+Y)
    ang = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
    return int(((ang + 22.5) % 360.0) // 45.0)


def travel_time_ms(p1: tuple[int, int], p2: tuple[int, int], speed_ktas: float) -> int:
    """Compute flight time in milliseconds between two KTO grid points at speed_ktas."""
    dist_nm = math.hypot(p2[0] - p1[0], p2[1] - p1[1]) * KM_TO_NM
    hours = dist_nm / max(speed_ktas, 50.0)
    return int(round(hours * 3_600_000.0))


def encode_waypoint(wp: WaypointSpec) -> bytes:
    """Encode a single Falcon BMS 4.38 WayPointClass record."""
    haves = 0
    if wp.depart_ms is not None:
        haves |= 0x01
    if wp.target_vu is not None:
        haves |= 0x02

    out = bytearray()
    out.append(haves)
    out.extend(struct.pack("<hhh", wp.gx, wp.gy, int(round(wp.alt_ft / 10.0))))
    out.extend(struct.pack("<I", wp.arrive_ms))
    out.extend(struct.pack("<BBB", wp.action, wp.route_action, wp.formation))
    out.extend(struct.pack("<I", wp.flags))
    if haves & 0x02:
        # BMS 4.38 stores 5 target slots of (VU_ID: u32, u32 + TargetBuilding: u8) = 45 bytes
        out.extend(struct.pack("<IIB", wp.target_vu, 0, wp.target_building))
        for _ in range(4):
            out.extend(struct.pack("<IIB", 0, 0, 255))
    if haves & 0x01:
        out.extend(struct.pack("<I", wp.depart_ms))
    return bytes(out)


def compute_flight_roster_and_slots(count: int, slot_start: int) -> tuple[int, list[int]]:
    """Compute UnitClass.roster (u32) and FlightClass.slots[4] for 1..4 aircraft."""
    if count not in (1, 2, 3, 4):
        raise ValueError(f"Flight count must be 1..4, got {count}")
    if count <= 2:
        roster = count << (slot_start * 2)
        slots = [slot_start, 255, 255, 255]
    elif count == 3:
        roster = (2 << (slot_start * 2)) | (1 << ((slot_start + 1) * 2))
        slots = [slot_start, slot_start + 1, 255, 255]
    else:  # 4-ship: 2 aircraft in slot_start + 2 aircraft in slot_start + 1
        roster = (2 << (slot_start * 2)) | (2 << ((slot_start + 1) * 2))
        slots = [slot_start, slot_start + 1, 255, 255]
    return roster, slots


def build_flight_record(
    spec: FlightSpec,
    fl_ct_idx: int,
    fuel_weight: int,
    cur_time_ms: int,
) -> bytes:
    """Synthesize a complete, byte-exact Falcon BMS 4.38 FlightClass binary record."""
    et = fl_ct_idx + 100
    roster, slots = compute_flight_roster_and_slots(spec.count, spec.slot_start)

    # 1. 74-byte UnitClass base header
    hdr = bytearray(74)
    struct.pack_into("<H", hdr, 0, et)
    struct.pack_into("<II", hdr, 2, spec.vu_id, 0)
    struct.pack_into("<H", hdr, 10, et)
    struct.pack_into("<hh", hdr, 12, spec.spawn_grid[0], spec.spawn_grid[1])
    struct.pack_into("<f", hdr, 16, float(-spec.spawn_alt_ft))
    hdr[28] = spec.team
    struct.pack_into("<H", hdr, 29, spec.camp_id)
    struct.pack_into("<I", hdr, 35, roster)
    struct.pack_into("<I", hdr, 39, spec.uflags)
    struct.pack_into("<H", hdr, 66, spec.cur_wp)
    struct.pack_into("<H", hdr, 68, spec.camp_id)
    struct.pack_into("<H", hdr, 72, len(spec.waypoints))

    # 2. Waypoints stream
    wp_bytes = b"".join(encode_waypoint(wp) for wp in spec.waypoints)

    # 3. 50-byte post-waypoint Flight block
    tot = spec.tot_ms or cur_time_ms
    mot = spec.mot_ms or tot
    post_wp = struct.pack(
        "<fI4I4H4IH",
        float(-spec.spawn_alt_ft),  # pos_z
        spec.fuel_burnt,            # fuel_burnt
        fuel_weight, fuel_weight, fuel_weight, fuel_weight,  # fuel[4]
        1688, 1688, 1688, 1688,     # laser_code[4]
        cur_time_ms,                # last_move
        0,                          # last_combat
        tot,                        # time_on_target
        mot,                        # mission_over_time
        spec.mission_target,        # mission_target
    )
    assert len(post_wp) == 50

    # 4. Loadout block (num_loadouts = 1, 48-byte LoadoutStruct shared by all aircraft in flight)
    wids = [0] * 16
    wcnts = [0] * 16
    for hp, (wid, cnt) in spec.loadout.items():
        wids[hp] = wid
        wcnts[hp] = cnt
    lo_bytes = bytes([1]) + struct.pack("<16H16B", *wids, *wcnts)
    assert len(lo_bytes) == 49

    # 5. 7-byte pre-package mission block
    pre_pkg = struct.pack(
        "<7B",
        spec.mission,
        spec.mission,
        spec.last_dir,
        spec.priority,
        0,  # mission_id
        0,  # eval_flags
        0,  # mission_context
    )

    # 6. 75-byte Flight tail (Package VU, Squadron VU, slots, pilots, plane_stats, callsign...)
    tail = bytearray(75)
    struct.pack_into("<II", tail, 0, spec.pkg_vu, 0)
    struct.pack_into("<II", tail, 8, spec.sq_vu, 0)
    struct.pack_into("<II", tail, 16, 0, 0)
    tail[24:28] = bytes(slots)
    tail[28:32] = bytes([255, 255, 255, 255])  # pilots[4]
    tail[32:36] = bytes([4 if i < spec.count else 0 for i in range(4)])  # plane_stats[4] - exact!
    tail[36:40] = bytes([255, 255, 255, 255])  # player_slots[4]
    tail[40] = 4  # last_player_slot
    tail[41] = spec.callsign_id
    tail[42] = spec.callsign_num

    return bytes(hdr) + wp_bytes + post_wp + lo_bytes + pre_pkg + bytes(tail)


def build_multi_flight_package_record(
    template_pkg: bytes,
    pkg_vu: int,
    pkg_camp_id: int,
    team: int,
    flight_vus: list[int],
    mission: int,
    target_grid: tuple[int, int],
    target_vu: int,
    tot_ms: int,
) -> bytes:
    """Create a final PackageClass record (74 + 1 + n_el*8 + 72 bytes) for 1..N flights.

    Verified BMS 4.38 tail72 offsets (immediately after element VU_ID list):
      +45 (u8)  : primary mission type
      +49 (2xI) : primary target VU_ID (num, creator)
      +57 (2xI) : secondary/request target VU_ID (num, creator)
      +65 (u32) : package TOT (ms)
      +69..71   : 00 ff 00 trailer
    """
    assert len(template_pkg) == 155, f"Expected 155-byte package template, got {len(template_pkg)}"
    assert len(flight_vus) >= 1
    hdr = bytearray(template_pkg[:74])
    struct.pack_into("<II", hdr, 2, pkg_vu, 0)
    struct.pack_into("<hh", hdr, 12, target_grid[0], target_grid[1])
    hdr[28] = team
    struct.pack_into("<H", hdr, 29, pkg_camp_id)
    struct.pack_into("<H", hdr, 68, pkg_camp_id)

    elems = bytearray([len(flight_vus)])
    for fvu in flight_vus:
        elems.extend(struct.pack("<II", fvu, 0))

    tail = bytearray(template_pkg[83:155])
    assert len(tail) == 72
    tail[45] = mission
    struct.pack_into("<II", tail, 49, target_vu, 0)
    struct.pack_into("<II", tail, 57, target_vu, 0)
    struct.pack_into("<I", tail, 65, tot_ms)
    tail[69:72] = b"\x00\xff\x00"
    return bytes(hdr) + bytes(elems) + bytes(tail)


def build_package_record(template_pkg: bytes, spec: FlightSpec, cur_time_ms: int) -> bytes:
    """Create a 155-byte single-element PackageClass record from a 155-byte template."""
    tgt_grid = spec.pkg_target_grid if spec.pkg_target_grid != (0, 0) else spec.spawn_grid
    return build_multi_flight_package_record(
        template_pkg=template_pkg,
        pkg_vu=spec.pkg_vu,
        pkg_camp_id=spec.pkg_camp_id,
        team=spec.team,
        flight_vus=[spec.vu_id],
        mission=spec.mission,
        target_grid=tgt_grid,
        target_vu=spec.pkg_target_vu,
        tot_ms=spec.tot_ms or cur_time_ms,
    )


def build_taskforce_record(
    template_tf: bytes,
    tf_ct_idx: int,
    vu_id: int,
    camp_id: int,
    team: int,
    grid: tuple[int, int],
    roster: int,
    waypoints: list[WaypointSpec] | None = None,
    cur_wp: int = 2,
) -> bytes:
    """Synthesize a Naval TaskForceClass record (stock 76B stationary or steaming with waypoints).

    IMPORTANT FOR CARRIER DECK TAKEOFFS:
    Always pass `waypoints=None` for carriers hosting deck-launch flights! Every stock BMS 4.38
    carrier takeoff TE (TR_BMS_23, TE_BMS_06, TE_BMS_07, Save0.cam) uses a 76-byte TaskForce
    with n_wp=0, cur_wp=0, uflags=0x00100020, orders=0. BMS's 3D Naval Ops code automatically
    accelerates the carrier from 0 kt to ~19.3 kt and turns it into the wind while keeping
    parked aircraft rigidly locked to the deck. Injecting moving waypoints (n_wp>0, cur_wp=2)
    spawns the carrier already translating at 20 kt at t+0.3s, which slams parked player aircraft
    sideways on spawn and breaks landing-gear deck attachment!
    """
    assert len(template_tf) >= 76
    et = tf_ct_idx + 100
    hdr = bytearray(template_tf[:74])
    tail = template_tf[-2:]
    struct.pack_into("<H", hdr, 0, et)
    struct.pack_into("<II", hdr, 2, vu_id, 0)
    struct.pack_into("<H", hdr, 10, et)
    struct.pack_into("<hh", hdr, 12, grid[0], grid[1])
    # Preserve exact stock -0.0 float (0x80000000) at +16 from template_tf
    hdr[28] = team
    struct.pack_into("<H", hdr, 29, camp_id)
    struct.pack_into("<I", hdr, 35, roster)
    struct.pack_into("<H", hdr, 68, camp_id)
    if waypoints:
        return add_taskforce_waypoints(bytes(hdr) + tail, waypoints, cur_wp=cur_wp)
    struct.pack_into("<I", hdr, 39, 0x00100020)
    hdr[63] = 0
    struct.pack_into("<H", hdr, 66, 0)
    struct.pack_into("<H", hdr, 72, 0)
    return bytes(hdr) + tail


def build_battalion_record(
    template_bat: bytes,
    vu_id: int,
    camp_id: int,
    team: int,
    grid: tuple[int, int],
    assigned_obj_vu: int,
    cur_time_ms: int,
) -> bytes:
    """Clone a ground Battalion (SAM/AAA) template into a deployed stationary 115-byte record."""
    n_wp_old = struct.unpack_from("<H", template_bat, 72)[0]
    wp_pos = 74
    for _ in range(n_wp_old):
        hv = template_bat[wp_pos]
        wp_pos += 18
        if hv & 0x02:
            wp_pos += 45
        if hv & 0x01:
            wp_pos += 4
    tail = bytearray(template_bat[wp_pos:])
    assert len(tail) == 41, f"Expected 41-byte Battalion tail, got {len(tail)}"

    hdr = bytearray(template_bat[:74])
    struct.pack_into("<II", hdr, 2, vu_id, 0)
    struct.pack_into("<hh", hdr, 12, grid[0], grid[1])
    struct.pack_into("<f", hdr, 16, 0.0)
    hdr[28] = team
    struct.pack_into("<H", hdr, 29, camp_id)
    struct.pack_into("<H", hdr, 66, 0)  # cur_wp = 0 (deployed stationary)
    struct.pack_into("<H", hdr, 68, camp_id)
    struct.pack_into("<H", hdr, 72, 0)  # n_wp = 0

    struct.pack_into("<II", tail, 3, assigned_obj_vu, 0)
    struct.pack_into("<I", tail, 11, cur_time_ms)
    return bytes(hdr) + bytes(tail)


def build_squadron_record(template_sq: bytes, spec: SquadronSpec, sq_ct_idx: int) -> bytes:
    """Create a 1696-byte SquadronClass record from a 1696-byte fighter squadron template."""
    assert len(template_sq) == 1696, f"Expected 1696-byte squadron template, got {len(template_sq)}"
    sq = bytearray(template_sq)
    et = sq_ct_idx + 100
    struct.pack_into("<H", sq, 0, et)
    struct.pack_into("<II", sq, 2, spec.vu_id, 0)
    struct.pack_into("<H", sq, 10, et)
    struct.pack_into("<hh", sq, 12, spec.airbase_grid[0], spec.airbase_grid[1])
    struct.pack_into("<f", sq, 16, 0.0)
    sq[28] = spec.team
    struct.pack_into("<H", sq, 29, spec.camp_id)
    struct.pack_into("<I", sq, 35, spec.roster)
    struct.pack_into("<H", sq, 68, spec.camp_id)
    # Upgrade all 48 PilotClass records (offset 1095, stride 10, byte +2 = pilot_skill_and_rating)
    if spec.pilot_skill is not None:
        skill_byte = max(0, min(4, spec.pilot_skill))
        for k in range(48):
            sq[1095 + k * 10 + 2] = skill_byte
    struct.pack_into("<II", sq, 1639, spec.airbase_vu, 0)
    sq[1655] = spec.specialty
    return bytes(sq)


def boost_tea_air_experience(
    tea_bytes: bytes,
    teams: tuple[int, ...] = (1, 5, 6),
    air_exp: int = 100,
    team_names: dict[int, str] | None = None,
    team_motto: dict[int, str] | None = None,
) -> bytes:
    """Update TeamClass fields in .tea for selected teams.

    Verified TeamClass offsets relative to repeated entity_type (`idx`):
      +38  (u8)       : airExperience (0..100)
      +445 (char[20]) : teamName (emitted as Tacview `Coalition=...`)
      +465 (char[200]): teamMotto (TE briefing copy preserved across Auto Save)
    """
    tea = bytearray(tea_bytes)
    if len(tea) < 48:
        return bytes(tea)
    et = bytes(tea[10:12])
    p = 2
    while p < len(tea) - 42:
        idx = tea.find(et, p)
        if idx == -1 or idx < 8:
            break
        vu_num, vu_cr = struct.unpack_from("<II", tea, idx - 8)
        who, cteam, _ = struct.unpack_from("<BBH", tea, idx + 2)
        if vu_cr == 0 and 0 < vu_num < 100000 and who <= 7 and who == cteam:
            if who in teams:
                tea[idx + 38] = max(0, min(100, air_exp))
            if team_names and who in team_names and idx + 465 <= len(tea):
                set_null_terminated_field(tea, idx + 445, 20, team_names[who])
            if team_motto and who in team_motto and idx + 665 <= len(tea):
                set_null_terminated_field(tea, idx + 465, 200, team_motto[who])
            p = idx + 100
        else:
            p = idx + 1
    return bytes(tea)


def build_squadron_info_record(template_sq_info: bytes, spec: SquadronSpec, sq_ct_idx: int) -> bytes:
    """Create a 196-byte .cmp SquadronInfo record from a template."""
    assert len(template_sq_info) == 196
    rec = bytearray(template_sq_info)
    # Falcon 4 world coords: x = North (grid_y * ft_per_km), y = East (grid_x * ft_per_km)
    wx = float(spec.airbase_grid[1]) * FEET_PER_KM
    wy = float(spec.airbase_grid[0]) * FEET_PER_KM
    struct.pack_into("<ff", rec, 0, wx, wy)
    struct.pack_into("<II", rec, 8, spec.vu_id, 0)
    struct.pack_into("<HH", rec, 16, sq_ct_idx, spec.camp_id)
    rec[25] = spec.strength
    rec[26] = spec.team
    set_null_terminated_field(rec, 27, 40, spec.display_name)
    # camp_id is duplicated at +112 in SquadronInfo
    struct.pack_into("<H", rec, 112, spec.camp_id)
    return bytes(rec)


def add_taskforce_waypoints(tf_chunk: bytes, waypoints: list[WaypointSpec], cur_wp: int = 2) -> bytes:
    """Attach a steaming waypoint route to a 76-byte stationary TaskForceClass record."""
    hdr = bytearray(tf_chunk[:74])
    tail = tf_chunk[-2:]  # 2-byte supply trailer (e.g. 0x00, 0x64)
    struct.pack_into("<I", hdr, 39, 0x00104060)  # Active moving naval TaskForce flags
    hdr[63] = 0x0B  # Naval patrol/steaming orders
    struct.pack_into("<H", hdr, 66, cur_wp)
    struct.pack_into("<H", hdr, 72, len(waypoints))
    wp_bytes = b"".join(encode_waypoint(wp) for wp in waypoints)
    return bytes(hdr) + wp_bytes + tail


def replace_cmp_squadron_table(
    cmp_raw: bytearray,
    new_sq_infos: list[bytes],
    briefing: str,
    new_name: str,
    team_points: dict[int, int] | None = None,
    cur_time_ms: int | None = None,
) -> bytes:
    """Update CurrentTime, briefing, save name, team points, and trailing SquadronInfo table in .cmp."""
    if cur_time_ms is not None:
        set_cmp_current_time(cmp_raw, cur_time_ms)
    set_null_terminated_field(cmp_raw, 372, 256, briefing)
    set_null_terminated_field(cmp_raw, 2030, 40, new_name)

    if team_points:
        # In .cmp[24..55]: 8x u32 team strength/points (indexed by team 0..7)
        for team_id, pts in team_points.items():
            if 0 <= team_id <= 7:
                struct.pack_into("<I", cmp_raw, 24 + team_id * 4, pts)

    # Locate existing SquadronInfo table: ends 17 bytes before EOF, preceded by count (u16).
    # Must check n_sq >= 1 first (bytes -19..-17 inside a SquadronInfo tail are 0x0000!).
    trailer = bytes(cmp_raw[-17:])
    table_start = None
    for n_sq in range(1, 64):
        off = len(cmp_raw) - 17 - 2 - n_sq * 196
        if off > 15000 and struct.unpack_from("<H", cmp_raw, off)[0] == n_sq:
            first_vu = struct.unpack_from("<I", cmp_raw, off + 2 + 8)[0]
            if 1000 <= first_vu < 1_000_000:
                table_start = off
                break
    if table_start is None:
        raise RuntimeError("Could not locate SquadronInfo table in .cmp")

    prefix = bytes(cmp_raw[:table_start])
    new_table = struct.pack("<H", len(new_sq_infos)) + b"".join(new_sq_infos)
    return prefix + new_table + trailer


def extract_template_records(tac_path: Path, bms_dir: Path):
    """Extract raw .cmp, .uni unit templates (Squadron, Package, TaskForce), and SquadronInfo template."""
    ct, _, _, _ = parse_te.load_bms_db(bms_dir)
    ordered = unpack_tac_ordered(tac_path)
    file_map = dict(ordered)

    _, cmp_usize = struct.unpack_from("<II", file_map[".cmp"], 0)
    cmp_raw = parse_te.f4_lzss_expand(file_map[".cmp"][8:], cmp_usize)
    cur_time = struct.unpack_from("<I", cmp_raw, 0)[0]

    # Grab first 196-byte SquadronInfo record from .cmp
    sq_info_tmpl = None
    for n_sq in range(1, 64):
        off = len(cmp_raw) - 17 - 2 - n_sq * 196
        if off > 15000 and struct.unpack_from("<H", cmp_raw, off)[0] == n_sq:
            first_vu = struct.unpack_from("<I", cmp_raw, off + 2 + 8)[0]
            if 1000 <= first_vu < 1_000_000:
                sq_info_tmpl = cmp_raw[off + 2 : off + 2 + 196]
                break

    _, _, uni_usize = struct.unpack_from("<IHI", file_map[".uni"], 0)
    uni_raw = parse_te.f4_lzss_expand(file_map[".uni"][10:], uni_usize)
    headers = find_unit_headers(uni_raw, ct)

    units_by_vu = {}
    pkg_tmpl = None
    sq_tmpl = None
    for idx, (off, ct_idx, vu_num, _) in enumerate(headers):
        end = headers[idx + 1][0] if idx + 1 < len(headers) else len(uni_raw)
        chunk = uni_raw[off:end]
        units_by_vu[vu_num] = chunk
        c = ct[ct_idx]
        if c["Domain"] == "2" and c["Type"] == "2" and len(chunk) == 155 and pkg_tmpl is None:
            pkg_tmpl = chunk
        if c["Domain"] == "2" and c["Type"] == "3" and len(chunk) == 1696 and sq_tmpl is None:
            sq_tmpl = chunk

    return ordered, file_map, cmp_raw, cur_time, sq_info_tmpl, pkg_tmpl, sq_tmpl, units_by_vu


def write_and_verify_tac(
    bms_dir: Path,
    ordered_files: list[tuple[str, bytes]],
    file_map: dict[str, bytes],
    new_cmp_raw: bytes,
    unit_records: list[bytes],
    new_name: str,
    output_path: Path,
):
    """LZSS-compress .cmp & .uni, pack .tac, write to disk, and verify with parse_te.py."""
    cmp_lzss = f4_lzss_compress_literal(new_cmp_raw)
    assert parse_te.f4_lzss_expand(cmp_lzss, len(new_cmp_raw)) == new_cmp_raw
    file_map[".cmp"] = struct.pack("<II", len(cmp_lzss), len(new_cmp_raw)) + cmp_lzss

    uni_raw = b"".join(unit_records)
    uni_lzss = f4_lzss_compress_literal(uni_raw)
    assert parse_te.f4_lzss_expand(uni_lzss, len(uni_raw)) == uni_raw
    file_map[".uni"] = struct.pack("<IHI", len(uni_lzss), len(unit_records), len(uni_raw)) + uni_lzss

    new_ordered = [(ext, file_map[ext]) for ext, _ in ordered_files]
    tac_bytes = pack_tac(new_name, new_ordered)
    output_path.write_bytes(tac_bytes)

    print(f"Wrote {output_path} ({len(tac_bytes):,} bytes, {len(unit_records)} units)\n")
    result = parse_te.parse_tac(output_path, bms_dir)
    if result["parsed_units"] != result["expected_units"]:
        raise RuntimeError(
            f"Verification mismatch: parsed {result['parsed_units']}/{result['expected_units']} units!"
        )
    parse_te.print_report(result)


# ---------------------------------------------------------------------------
# Preset 1: Super Hornet Carrier Landing Practice (5 NM Astern of CVN-71)
# ---------------------------------------------------------------------------

def build_carrier_landing_te(
    bms_dir: Path,
    new_name: str,
    output_path: Path,
    aircraft: str = "F/A-18E",
    distance_nm: float = 5.0,
    altitude_ft: int = 1500,
    speed_ktas: float = 250.0,
    fuel_lbs: int = 8000,
    time_spec: str = "sunset-30",
    date_str: str = "2026-12-03",
    weather_type: int = 0,
):
    """Build a solo Super Hornet carrier landing practice TE ~5 NM astern of CVN-71."""
    template_path = bms_dir / "Data" / "Campaign" / "TE_BMS_06_F-18C_QRA.tac"
    ordered, file_map, cmp_raw, _, sq_info_tmpl, pkg_tmpl, _, units_by_vu = extract_template_records(
        template_path, bms_dir
    )
    yr, mo, dy = (int(p) for p in date_str.split("-"))
    cur_time = parse_time_spec_utc_ms(time_spec, yr, mo, dy, lat_deg=36.84, lon_deg=125.36)
    _, _, _, wcd = parse_te.load_bms_db(bms_dir)
    wld = load_wld(bms_dir, wcd)

    fl_ct, sq_ct = resolve_exact_aircraft(bms_dir, aircraft)
    fuel_max = get_aircraft_fuel_weight(bms_dir, aircraft) or 14400
    fuel_burnt = max(0, fuel_max - fuel_lbs)

    # Clean landing loadout: 20mm gun + 2x wingtip AIM-9X (light trap weight)
    loadout = {
        0: (492, 40),   # 20mm M61
        1: (176, 1),    # AIM-9X Sidewinder (wingtip L)
        11: (176, 1),   # AIM-9X Sidewinder (wingtip R)
    }
    validate_loadout(bms_dir, aircraft, loadout, wcd, wld)

    # Carrier USS Theodore Roosevelt CVN-71 (vu=8005) at (310, 329), already underway North (BRC 000)
    cvn_grid = (310, 329)
    cvn_wps = [
        WaypointSpec(gx=310, gy=325, alt_ft=0, arrive_ms=cur_time - 600_000, action=0, flags=0x10),
        WaypointSpec(gx=310, gy=410, alt_ft=0, arrive_ms=cur_time + 7_200_000, action=0, flags=0x1010),
    ]
    csg_record = add_taskforce_waypoints(units_by_vu[8005], cvn_wps, cur_wp=2)
    sag_record = units_by_vu[8007]  # Escort SAG at (316, 332), clear to starboard

    # Spawn aircraft directly astern (South) of CVN-71 heading straight North (000)
    offset_km = max(1, int(round(distance_nm / KM_TO_NM)))
    spawn_grid = (cvn_grid[0], cvn_grid[1] - offset_km)
    actual_nm = offset_km * KM_TO_NM
    entry_grid = (cvn_grid[0], spawn_grid[1] - 5)

    t_to_boat = travel_time_ms(spawn_grid, cvn_grid, speed_ktas)
    t_entry = travel_time_ms(entry_grid, spawn_grid, speed_ktas)

    wps = [
        # WP1: Past takeoff from CVN-71
        WaypointSpec(
            gx=cvn_grid[0], gy=cvn_grid[1], alt_ft=0,
            arrive_ms=cur_time - 600_000, action=1, route_action=0, formation=0x41,
            flags=0x100080, target_vu=8005,
        ),
        # WP2: Past astern approach gate (sets clean 000 heading line)
        WaypointSpec(
            gx=entry_grid[0], gy=entry_grid[1], alt_ft=altitude_ft,
            arrive_ms=cur_time - t_entry, action=0, route_action=0, formation=0x41,
            flags=0x202800,
        ),
        # WP3 (CURRENT WP): Land on USS Theodore Roosevelt CVN-71!
        WaypointSpec(
            gx=cvn_grid[0], gy=cvn_grid[1], alt_ft=0,
            arrive_ms=cur_time + t_to_boat, action=7, route_action=0, formation=0x41,
            flags=0x202900, target_vu=8005,
        ),
        # WP4: Alternate divert -> Gunsan AB (RKJK)
        WaypointSpec(
            gx=432, gy=224, alt_ft=0,
            arrive_ms=cur_time + t_to_boat, action=7, route_action=7, formation=0x41,
            flags=0x0D00, target_vu=998,
        ),
    ]

    sq_spec = SquadronSpec(
        vu_id=8010,
        camp_id=7001,
        team=1,
        aircraft=aircraft,
        airbase_vu=8005,
        airbase_grid=cvn_grid,
        display_name=f"Carrier - {aircraft}",
        roster=0x8888882A,
        strength=18,
    )
    fl_spec = FlightSpec(
        vu_id=20009,
        camp_id=7003,
        pkg_vu=12008,
        pkg_camp_id=7002,
        sq_vu=8010,
        team=1,
        aircraft=aircraft,
        count=1,
        slot_start=0,
        spawn_grid=spawn_grid,
        spawn_alt_ft=altitude_ft,
        cur_wp=3,
        mission=40,  # TRAINING
        last_dir=0,  # Straight North (000) toward CVN-71
        callsign_id=CALLSIGNS["Hornet"],
        callsign_num=1,
        loadout=loadout,
        waypoints=wps,
        fuel_burnt=fuel_burnt,
        tot_ms=cur_time + t_to_boat,
        mot_ms=cur_time + t_to_boat,
        pkg_target_grid=cvn_grid,
    )

    sq_tmpl = units_by_vu[8010]
    sq_rec = build_squadron_record(sq_tmpl, sq_spec, sq_ct)
    pkg_rec = build_package_record(pkg_tmpl, fl_spec, cur_time)
    fl_rec = build_flight_record(fl_spec, fl_ct, fuel_max, cur_time)
    sq_info = build_squadron_info_record(sq_info_tmpl, sq_spec, sq_ct)

    kst_min = ((cur_time // 60_000) + KTO_TIMEZONE * 60) % 1440
    kst_str = f"{kst_min // 60:02d}:{kst_min % 60:02d} KST"
    briefing = (
        f"Carrier landing practice ({kst_str}, ~30 min before sunset): {aircraft} airborne {actual_nm:.1f} NM astern of "
        f"USS Theodore Roosevelt (CVN-71, BRC 000) at {altitude_ft:,} ft, {fuel_lbs:,} lbs fuel."
    )
    new_cmp = replace_cmp_squadron_table(
        bytearray(cmp_raw),
        [sq_info],
        briefing=briefing,
        new_name=new_name,
        team_points={1: 25, 5: 0},
        cur_time_ms=cur_time,
    )

    # Clean .te text (Team 1 only active)
    te_txt = file_map[".te"].decode("ascii", errors="replace").replace("5 48 0", "5 0 0")
    file_map[".te"] = te_txt.encode("ascii")

    unit_records = [csg_record, sag_record, pkg_rec, sq_rec, fl_rec]
    write_companion_twx(bms_dir, output_path, yr, mo, dy, cur_time, weather_type=weather_type)
    write_and_verify_tac(bms_dir, ordered, file_map, new_cmp, unit_records, new_name, output_path)



# ---------------------------------------------------------------------------
# Preset 2: Massive 24v24 Guns-Only Mountain Dogfight (F-16 + F/A-18E vs Enemy)
# ---------------------------------------------------------------------------

def build_mountain_dogfight_te(
    bms_dir: Path,
    new_name: str,
    output_path: Path,
    flights_per_type: int = 3,  # 3x4 F-16 + 3x4 F/A-18E = 24 vs 3x4 MiG-29S + 3x4 Su-27 = 24
    separation_nm: float = 30.0,
    base_alt_ft: int = 16000,
    speed_ktas: float = 445.0,
    f16_aircraft: str = "F-16CM-52",
    f18_aircraft: str = "F/A-18E",
    enemy1_aircraft: str = "MiG-29S",
    enemy2_aircraft: str = "Su-27",
    time_spec: str = "noon",
    date_str: str = "2025-06-15",
    weather_type: int = 0,
    commit_mode: str = "catm",
):
    """Build a 24v24+ guns-only airborne formation dogfight over the KTO Hamgyong mountains.

    commit_mode:
      - 'catm'      : Inert non-lethal CATM-9X (W#766, IsCATM=1, Strength=0) on wingtips +
                      live internal cannon; keeps combat strictly guns-only while preventing
                      instant 30 NM Winchester RTB.
      - 'rear-ir'   : 1950s rear-aspect-only 1-NM missiles (AIM-9B / AA-2C, Pk=0.15, Str>0) +
                      live cannon (cannot fire head-on, forces head-on merge even if 2D checks Str>0).
      - 'guns-only' : Slick cannon-only (zero wingtip stores).
    """
    template_path = bms_dir / "Data" / "Campaign" / "TE_BMS_01_Low_Level.tac"
    ordered, file_map, cmp_raw, _, sq_info_tmpl, pkg_tmpl, sq_tmpl, _ = extract_template_records(
        template_path, bms_dir
    )
    yr, mo, dy = (int(p) for p in date_str.split("-"))
    cur_time = parse_time_spec_utc_ms(time_spec, yr, mo, dy, lat_deg=40.5, lon_deg=127.6)
    _, _, _, wcd = parse_te.load_bms_db(bms_dir)
    wld = load_wld(bms_dir, wcd)

    # Resolve aircraft CtIdx, FuelWeight, internal Gun, and outer IR wingtip hardpoints from Falcon4_VCD.xml
    from query_bms_db import get_aircraft_hardpoints
    obj_dir = bms_dir / "Data" / "Terrdata" / "objects"
    vcd_gun = {}
    for elem in ET.parse(obj_dir / "Falcon4_VCD.xml").getroot():
        nm = (elem.findtext("Name") or "").strip()
        if nm in (f16_aircraft, f18_aircraft, enemy1_aircraft, enemy2_aircraft):
            wid = int((elem.findtext("WpnOrHpIdx_0") or "0").strip() or "0")
            wcnt = int((elem.findtext("WpnCount_0") or "0").strip() or "0")
            vcd_gun[nm] = (wid, wcnt)

    ac_info = {}
    for nm in (f16_aircraft, f18_aircraft, enemy1_aircraft, enemy2_aircraft):
        fl_ct, sq_ct = resolve_exact_aircraft(bms_dir, nm)
        fuel_w = get_aircraft_fuel_weight(bms_dir, nm) or 10000
        _, hps = get_aircraft_hardpoints(bms_dir, nm, wcd, wld)
        lo = {0: vcd_gun[nm]}
        validate_loadout(bms_dir, nm, lo, wcd, wld)

        # Find outer symmetric IR wingtip rails (first & last pylon allowing IR missiles)
        ir_hps = [
            hp for hp, info in sorted(hps.items())
            if info["type"] == "wld"
            and any(any(k in wn for k in ("AIM-9", "AA-11", "AA-8", "PL-10", "CATM-9")) for _, _, wn in info["weapons"])
        ]
        if commit_mode == "catm" and len(ir_hps) >= 2:
            # W#766 CATM-9X: IsCATM=1, Strength=0, DamageType=10 (completely inert/non-lethal)
            lo[ir_hps[0]] = (766, 1)
            lo[ir_hps[-1]] = (766, 1)
        elif commit_mode == "rear-ir" and len(ir_hps) >= 2:
            # 1950s rear-aspect-only 1-2 NM IR missiles (cannot fire head-on, Str>0 prevents Winchester)
            wid_rear = 168 if nm in (f16_aircraft, f18_aircraft) else 122  # AIM-9B / AA-2C
            lo[ir_hps[0]] = (wid_rear, 1)
            lo[ir_hps[-1]] = (wid_rear, 1)

        ac_info[nm] = (fl_ct, sq_ct, fuel_w, lo)

    # Mountain merge zone: Nangnim / Hamgyong Range in KTO, center (520, 750)
    # Terrain peaks up to 7,999 ft, valleys down to 829 ft (avg ~4,869 ft)
    center_x, center_y = 520, 750
    half_sep_km = max(10, int(round((separation_nm / 2.0) / KM_TO_NM)))  # 30 NM -> half = 28 km (56 km = 30.2 NM)
    friendly_y = center_y - half_sep_km  # 722
    enemy_y = center_y + half_sep_km     # 778
    actual_nm = (enemy_y - friendly_y) * KM_TO_NM

    # Allocate IDs cleanly (camp_ids >= 7001 avoid all 5,998 KTO static objectives)
    next_cid = 7001
    def alloc_cid():
        nonlocal next_cid
        c = next_cid
        next_cid += 1
        return c

    # 4 Squadrons (ALL ACE pilots, skill=4): 2 Friendly (Team 1 U.S.) + 2 Enemy (Team 6 DPRK)
    sq_specs = [
        SquadronSpec(
            vu_id=8005, camp_id=alloc_cid(), team=1, aircraft=f16_aircraft,
            airbase_vu=KTO_AIRBASES["Osan"]["vu"], airbase_grid=KTO_AIRBASES["Osan"]["grid"],
            display_name=f"{KTO_AIRBASES['Osan']['name']} - {f16_aircraft}",
            roster=0xAAAAAAAA, strength=24, pilot_skill=4,
        ),
        SquadronSpec(
            vu_id=8006, camp_id=alloc_cid(), team=1, aircraft=f18_aircraft,
            airbase_vu=KTO_AIRBASES["Gunsan"]["vu"], airbase_grid=KTO_AIRBASES["Gunsan"]["grid"],
            display_name=f"{KTO_AIRBASES['Gunsan']['name']} - {f18_aircraft}",
            roster=0xAAAAAAAA, strength=24, pilot_skill=4,
        ),
        SquadronSpec(
            vu_id=8007, camp_id=alloc_cid(), team=6, aircraft=enemy1_aircraft,
            airbase_vu=KTO_AIRBASES["Sunan"]["vu"], airbase_grid=KTO_AIRBASES["Sunan"]["grid"],
            display_name=f"{KTO_AIRBASES['Sunan']['name']} - {enemy1_aircraft}",
            roster=0xAAAAAAAA, strength=24, pilot_skill=4,
        ),
        SquadronSpec(
            vu_id=8008, camp_id=alloc_cid(), team=6, aircraft=enemy2_aircraft,
            airbase_vu=KTO_AIRBASES["Kuum-Ni"]["vu"], airbase_grid=KTO_AIRBASES["Kuum-Ni"]["grid"],
            display_name=f"{KTO_AIRBASES['Kuum-Ni']['name']} - {enemy2_aircraft}",
            roster=0xAAAAAAAA, strength=24, pilot_skill=4,
        ),
    ]

    unit_records: list[bytes] = []
    sq_infos: list[bytes] = []
    for sq in sq_specs:
        _, sq_ct, _, _ = ac_info[sq.aircraft]
        unit_records.append(build_squadron_record(sq_tmpl, sq, sq_ct))
        sq_infos.append(build_squadron_info_record(sq_info_tmpl, sq, sq_ct))

    # Pre-assign Flight VU_IDs so each Friendly 4-ship directly INTERCEPT-targets its paired Enemy 4-ship (and vice versa!)
    n_f = flights_per_type
    blue_vus = [20006 + i for i in range(2 * n_f)]
    red_vus = [20006 + 2 * n_f + i for i in range(2 * n_f)]

    next_pkg_vu = 12006

    def add_group(
        sq: SquadronSpec,
        cs_id: int,
        offsets: list[tuple[int, int, int]],
        heading_north: bool,
        own_vus: list[int],
        target_vus: list[int],
    ):
        nonlocal next_pkg_vu
        fl_ct, _, fuel_w, gun_lo = ac_info[sq.aircraft]
        for idx, (dx, dy, d_alt) in enumerate(offsets):
            fl_vu = own_vus[idx]
            tgt_vu = target_vus[idx]
            pkg_vu = next_pkg_vu; next_pkg_vu += 1
            fl_cid = alloc_cid()
            pkg_cid = alloc_cid()

            if heading_north:
                sx, sy = center_x + dx, friendly_y + dy
                back_y = sy - 10
                tgt_y = enemy_y - dy  # exact opposing flight position
                merge_y = center_y
                egress_y = sy - 25
                ldir = 0  # North
            else:
                sx, sy = center_x + dx, enemy_y - dy
                back_y = sy + 10
                tgt_y = friendly_y + dy  # exact opposing flight position
                merge_y = center_y
                egress_y = sy + 25
                ldir = 4  # South

            alt = base_alt_ft + d_alt
            t_back = travel_time_ms((sx, back_y), (sx, sy), speed_ktas)
            t_merge_thru = travel_time_ms((sx, sy), (sx, tgt_y), speed_ktas)
            t_to_loiter = travel_time_ms((sx, tgt_y), (center_x, merge_y), speed_ktas)

            wps = [
                # WP1: Past takeoff from home airbase
                WaypointSpec(
                    gx=sq.airbase_grid[0], gy=sq.airbase_grid[1], alt_ft=0,
                    arrive_ms=cur_time - 1_200_000, action=1, route_action=0, formation=0x41,
                    flags=0x100080, target_vu=sq.airbase_vu,
                ),
                # WP2: Past formation push point directly behind spawn
                WaypointSpec(
                    gx=sx, gy=back_y, alt_ft=alt,
                    arrive_ms=cur_time - t_back, action=0, route_action=0, formation=0x80,
                    flags=0x0,
                ),
                # WP3 (CURRENT WP): Direct INTERCEPT locked onto paired opposing 4-ship!
                WaypointSpec(
                    gx=sx, gy=tgt_y, alt_ft=alt,
                    arrive_ms=cur_time + t_merge_thru, action=13, route_action=0, formation=0x80,
                    flags=0x2001, target_vu=tgt_vu,
                ),
                # WP4: CAP/Furball loiter over the mountain merge box for 35 min so survivors keep fighting
                WaypointSpec(
                    gx=center_x, gy=merge_y, alt_ft=alt,
                    arrive_ms=cur_time + t_merge_thru + t_to_loiter,
                    depart_ms=cur_time + t_merge_thru + t_to_loiter + 2_100_000,
                    action=12, route_action=0, formation=0x80,
                    flags=0x2061,
                ),
                # WP5: Egress
                WaypointSpec(
                    gx=sx, gy=egress_y, alt_ft=alt + 4000,
                    arrive_ms=cur_time + t_merge_thru + t_to_loiter + 2_400_000,
                    action=0, route_action=0, formation=0x41,
                    flags=0x202800,
                ),
                # WP6: Land at home airbase
                WaypointSpec(
                    gx=sq.airbase_grid[0], gy=sq.airbase_grid[1], alt_ft=0,
                    arrive_ms=cur_time + t_merge_thru + t_to_loiter + 3_600_000,
                    action=7, route_action=0, formation=0x41,
                    flags=0x202900, target_vu=sq.airbase_vu,
                ),
            ]

            fl_spec = FlightSpec(
                vu_id=fl_vu,
                camp_id=fl_cid,
                pkg_vu=pkg_vu,
                pkg_camp_id=pkg_cid,
                sq_vu=sq.vu_id,
                team=sq.team,
                aircraft=sq.aircraft,
                count=4,
                slot_start=idx * 2,  # 2 slots per 4-ship (0/1, 2/3, 4/5, ...)
                spawn_grid=(sx, sy),
                spawn_alt_ft=alt,
                cur_wp=3,
                mission=9,  # INTERCEPT (explicit paired flight target!)
                last_dir=ldir,
                callsign_id=cs_id,
                callsign_num=idx + 1,
                loadout=gun_lo,
                waypoints=wps,
                fuel_burnt=0,  # 100% full internal tanks (zero Bingo pressure!)
                tot_ms=cur_time + t_merge_thru,
                mot_ms=cur_time + t_merge_thru + 2_100_000,
                mission_target=tgt_vu,
                pkg_target_grid=(sx, tgt_y),
                pkg_target_vu=tgt_vu,
                priority=255,
            )
            unit_records.append(build_package_record(pkg_tmpl, fl_spec, cur_time))
            unit_records.append(build_flight_record(fl_spec, fl_ct, fuel_w, cur_time))

    # Build staggered formation offsets (dx km, dy km, d_alt ft) — tight visual wall with safe separation
    west_offsets = [(-2 - i * 2, -i, i * 1000) for i in range(n_f)]
    east_offsets = [(+2 + i * 2, -i, i * 1000) for i in range(n_f)]

    add_group(sq_specs[0], CALLSIGNS["Viper"],  west_offsets, True,  blue_vus[:n_f], red_vus[:n_f])
    add_group(sq_specs[1], CALLSIGNS["Hornet"], east_offsets, True,  blue_vus[n_f:], red_vus[n_f:])
    add_group(sq_specs[2], CALLSIGNS["Cobra"],  west_offsets, False, red_vus[:n_f],  blue_vus[:n_f])
    add_group(sq_specs[3], CALLSIGNS["Shark"],  east_offsets, False, red_vus[n_f:],  blue_vus[n_f:])

    per_side = n_f * 2 * 4
    briefing = (
        f"Massive {per_side}v{per_side} guns-only furball over the KTO Hamgyong Mountains (ACE AI)! "
        f"Fly {f16_aircraft} (Viper) or {f18_aircraft} (Hornet) heading North into {per_side} "
        f"{enemy1_aircraft}/{enemy2_aircraft} bandits {actual_nm:.0f} NM ahead."
    )
    new_cmp = replace_cmp_squadron_table(
        bytearray(cmp_raw),
        sq_infos,
        briefing=briefing,
        new_name=new_name,
        team_points={1: 50, 6: 50},
        cur_time_ms=cur_time,
    )

    # Boost Team 1 & Team 6 airExperience to 100 in .tea
    file_map[".tea"] = boost_tea_air_experience(file_map[".tea"], teams=(1, 6), air_exp=100)

    # Update .te so both Team 1 (U.S.) and Team 6 (DPRK) are active
    te_txt = file_map[".te"].decode("ascii", errors="replace").replace("6 0 0", "6 50 0")
    file_map[".te"] = te_txt.encode("ascii")

    write_companion_twx(bms_dir, output_path, yr, mo, dy, cur_time, weather_type=weather_type)
    write_and_verify_tac(bms_dir, ordered, file_map, new_cmp, unit_records, new_name, output_path)


# ---------------------------------------------------------------------------
# Preset 3: 3-Carrier 80 NM Coastal Airbase Strike (Very Inclement Weather)
# ---------------------------------------------------------------------------

def build_carrier_strike_te(
    bms_dir: Path,
    new_name: str,
    output_path: Path,
    distance_nm: float = 80.0,
    time_spec: str = "11:00",
    date_str: str = "2025-10-15",
    weather_type: int = 3,
    inclement_temp_c: int = 8,
):
    """Build a massive 3-carrier (CVN-71, CVN-70, CVN-65) 80 NM coastal base strike TE.

    - 3 US Navy CVN Carrier Strike Groups (29 warships) steaming North (BRC 000) directly
      into a 000 storm gale in verified 0 ft open Sea of Japan, 80 NM East of the coast.
    - 36 Super Hornets (24x F/A-18E + 12x F/A-18F) across all 3 carriers — 100% fragged
      strictly as either Strike on Kalma Airport (ZKWS) or Air-to-Air Escort.
    - Full carrier support wing: 4x EA-18G Growlers (SEAD Strike + Standoff ECM),
      2x E-2C Hawkeyes (airborne AWACS), 2x MH-60R Seahawks (plane guard), and
      1x KC-10 Extender (airborne drogue+boom Tanker with A/A TACAN).
    - Defending coastal base forces at Kalma Airport (ZKWS): 16x DPRK fighters
      (8x MiG-29S + 8x Su-27 split between airborne coastal BARCAP & runway QRA scrambles)
      plus coastal SA-10, SA-3, and AAA Air Defense Battalions.
    - Very inclement weather (wtype=3 locked across all 5 forecast slots, 1,000 ft overcast
      ceiling, 42,000-45,000 ft storm tops, 99% cloud cover, 952 hPa cyclonic storm).
    """
    # Use TE_BMS_01_Low_Level.tac as base so all 7 KTO coalitions have proper names
    # (Team 1 = "U.S.", Team 2 = "ROK", Team 6 = "DPRK") — avoiding TE_BMS_03's "PILOTS"/"---"
    # placeholder names that confuse Tacview / BMS Companion friend-or-foe coloring!
    base_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_01_Low_Level.tac"
    dead_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_03_F-16_DEAD.tac"
    qra_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_06_F-18C_QRA.tac"

    ordered, file_map, cmp_raw, _, sq_info_tmpl, pkg_tmpl, sq_tmpl, _ = extract_template_records(
        base_tmpl, bms_dir
    )
    _, _, _, _, _, _, _, dead_units = extract_template_records(dead_tmpl, bms_dir)
    _, _, _, _, _, _, _, qra_units = extract_template_records(qra_tmpl, bms_dir)
    tf_tmpl = qra_units[8005]        # 76-byte stationary CVN TaskForceClass template
    sa10_tmpl = dead_units[8005]     # Team 6 SA-10 (S-300P) Battalion
    sa3_tmpl = dead_units[8006]      # Team 6 SA-3 (S-125) Battalion
    aaa_tmpl = dead_units[8007]      # Team 6 AAA Battalion

    yr, mo, dy = (int(p) for p in date_str.split("-"))
    cur_time = parse_time_spec_utc_ms(time_spec, yr, mo, dy, lat_deg=39.17, lon_deg=127.49)
    _, _, _, wcd = parse_te.load_bms_db(bms_dir)
    wld = load_wld(bms_dir, wcd)

    # Resolve all aircraft types & validate every loadout against Falcon4_WLD.xml
    ac_types = ("F/A-18E", "F/A-18F", "EA-18G", "E-2C", "MH-60R", "KC-10", "MiG-29S", "Su-27")
    ac_db = {}
    for nm in ac_types:
        fl_ct, sq_ct = resolve_exact_aircraft(bms_dir, nm)
        fuel_w = get_aircraft_fuel_weight(bms_dir, nm) or 10000
        ac_db[nm] = (fl_ct, sq_ct, fuel_w)

    # Verified all-weather Strike & Escort loadouts (GPS JDAM / JSOW-C ideal for heavy overcast!)
    lo_rhino_jdam_he = {
        0: (492, 40),   # 20mm M61
        1: (176, 1),    # AIM-9X
        2: (159, 1),    # AIM-120C
        3: (297, 1),    # GBU-31(v)2/B /HE (2000 lb JDAM)
        4: (304, 2),    # 2x GBU-38/B /HE (500 lb JDAM)
        5: (192, 1),    # AN/ASQ-228 ATFLIR
        6: (99, 1),     # Tank 480gal
        7: (159, 1),    # AIM-120C
        8: (304, 2),    # 2x GBU-38/B /HE
        9: (297, 1),    # GBU-31(v)2/B /HE
        10: (159, 1),   # AIM-120C
        11: (176, 1),   # AIM-9X
    }
    lo_rhino_jdam_ap = {**lo_rhino_jdam_he, 3: (299, 1), 9: (299, 1)}  # GBU-31(v)4/B /AP penetrator
    lo_rhino_jsow = {**lo_rhino_jdam_he, 3: (141, 1), 9: (141, 1)}     # AGM-154C JSOW-C standoff
    lo_rhino_escort = {
        0: (492, 40),   # 20mm M61
        1: (176, 1),    # AIM-9X
        2: (159, 1),    # AIM-120C
        3: (159, 2),    # 2x AIM-120C
        4: (159, 2),    # 2x AIM-120C
        5: (192, 1),    # AN/ASQ-228 ATFLIR
        6: (99, 1),     # Tank 480gal
        7: (159, 1),    # AIM-120C
        8: (159, 2),    # 2x AIM-120C
        9: (159, 2),    # 2x AIM-120C
        10: (159, 1),   # AIM-120C
        11: (176, 1),   # AIM-9X
    }
    lo_growler_sead = {
        1: (157, 1),    # AGM-88 HARM
        2: (190, 1),    # AN/ALQ-99
        3: (99, 1),     # Tank 480gal
        4: (159, 1),    # AIM-120C
        5: (99, 1),     # Tank 480gal
        6: (159, 1),    # AIM-120C
        7: (99, 1),     # Tank 480gal
        8: (190, 1),    # AN/ALQ-99
        9: (157, 1),    # AGM-88 HARM
    }
    lo_growler_ecm = {
        1: (157, 1),    # AGM-88 HARM
        2: (190, 1),    # AN/ALQ-99
        3: (99, 1),     # Tank 480gal
        4: (159, 1),    # AIM-120C
        5: (190, 1),    # AN/ALQ-99
        6: (159, 1),    # AIM-120C
        7: (99, 1),     # Tank 480gal
        8: (190, 1),    # AN/ALQ-99
        9: (157, 1),    # AGM-88 HARM
    }
    lo_mh60r = {
        1: (349, 1),    # Mk-50
        2: (131, 4),    # 4x AGM-114 Hellfire
        3: (349, 1),    # Mk-50
    }
    lo_mig29s = {
        0: (511, 15),   # 30mm GSH-30-1
        1: (119, 1),    # AA-11 (R-73)
        2: (120, 1),    # AA-12 (R-77)
        3: (120, 1),    # AA-12 (R-77)
        4: (378, 1),    # PTB-1500
        5: (120, 1),    # AA-12 (R-77)
        6: (120, 1),    # AA-12 (R-77)
        7: (119, 1),    # AA-11 (R-73)
    }
    lo_su27 = {
        0: (511, 15),   # 30mm GSH-30-1
        1: (436, 1),    # Sorbtsiya ECM Pod
        2: (119, 1),    # AA-11 (R-73)
        3: (117, 1),    # AA-10C (R-27ER)
        4: (120, 1),    # AA-12 (R-77)
        5: (120, 2),    # 2x AA-12 (R-77)
        6: (120, 1),    # AA-12 (R-77)
        7: (117, 1),    # AA-10C (R-27ER)
        8: (119, 1),    # AA-11 (R-73)
        9: (436, 1),    # Sorbtsiya ECM Pod
    }

    for ac_nm, lo in (
        ("F/A-18E", lo_rhino_jdam_he),
        ("F/A-18E", lo_rhino_jsow),
        ("F/A-18E", lo_rhino_escort),
        ("F/A-18F", lo_rhino_jdam_he),
        ("F/A-18F", lo_rhino_jdam_ap),
        ("F/A-18F", lo_rhino_escort),
        ("EA-18G", lo_growler_sead),
        ("EA-18G", lo_growler_ecm),
        ("MH-60R", lo_mh60r),
        ("MiG-29S", lo_mig29s),
        ("Su-27", lo_su27),
    ):
        validate_loadout(bms_dir, ac_nm, lo, wcd, wld)

    # Geometry: Coastal Target Kalma Airport (ZKWS) at (509, 584), coastline at (512, 584)
    kalma = KTO_AIRBASES["Kalma"]
    kalma_vu = kalma["vu"]
    kalma_grid = kalma["grid"]
    coast_x = 512
    divert = KTO_AIRBASES["Gangneung"]
    divert_vu = divert["vu"]
    divert_grid = divert["grid"]

    dist_km = max(50, int(round(distance_nm / KM_TO_NM)))  # 80.0 NM -> 148 km
    flag_x, flag_y = coast_x + dist_km, kalma_grid[1]      # (660, 584) = 79.9 NM East of coast
    actual_coast_nm = (flag_x - coast_x) * KM_TO_NM
    actual_base_nm = (flag_x - kalma_grid[0]) * KM_TO_NM

    cvn_defs = [
        ("CVN-71", 8005, (flag_x, flag_y)),           # Center Flagship (660, 584)
        ("CVN-70", 8006, (flag_x + 3, flag_y + 8)),   # 4.6 NM NNE (663, 592)
        ("CVN-65", 8007, (flag_x + 3, flag_y - 8)),   # 4.6 NM SSE (663, 576)
    ]

    next_cid = 7001
    def alloc_cid():
        nonlocal next_cid
        c = next_cid
        next_cid += 1
        return c

    unit_records: list[bytes] = []
    sq_infos: list[bytes] = []

    # 1. Build 3 stock-identical 76-byte US Navy CVN CSGs (29 warships; n_wp=0 so BMS's 3D
    # Naval Ops controller smoothly accelerates each CVN from 0 -> 19 kt into the wind without
    # slamming parked player aircraft off the deck at spawn!)
    for key, tf_vu, (cx, cy) in cvn_defs:
        info = USN_CVN_CSGS[key]
        unit_records.append(
            build_taskforce_record(
                tf_tmpl, info["ct"], tf_vu, alloc_cid(), team=1,
                grid=(cx, cy), roster=info["roster"], waypoints=None,
            )
        )

    # 2. Build 3 Defending Coastal DPRK Air Defense Battalions around Kalma Airport (verified land elevations)
    sa10_vu, sa3_vu, aaa_vu = 8008, 8009, 8010
    unit_records.append(build_battalion_record(sa10_tmpl, sa10_vu, alloc_cid(), 6, (505, 582), kalma_vu, cur_time))
    unit_records.append(build_battalion_record(sa3_tmpl, sa3_vu, alloc_cid(), 6, (513, 580), kalma_vu, cur_time))
    unit_records.append(build_battalion_record(aaa_tmpl, aaa_vu, alloc_cid(), 6, kalma_grid, kalma_vu, cur_time))

    # 3. Build 11 Squadrons (9 Blue Carrier/Support + 2 Red Coastal Defenders; all ACE pilots, specialty=0)
    cvn71_g, cvn70_g, cvn65_g = cvn_defs[0][2], cvn_defs[1][2], cvn_defs[2][2]
    sq_specs = {
        "cvn71_f18e": SquadronSpec(8011, alloc_cid(), 1, "F/A-18E", 8005, cvn71_g, "CVN-71 (VFA-31) - F/A-18E", roster=0x0000AAAA, strength=16, specialty=0, pilot_skill=4),
        "cvn71_ea18g": SquadronSpec(8012, alloc_cid(), 1, "EA-18G", 8005, cvn71_g, "CVN-71 (VAQ-132) - EA-18G", roster=0x000000AA, strength=6, specialty=0, pilot_skill=4),
        "cvn71_e2c": SquadronSpec(8013, alloc_cid(), 1, "E-2C", 8005, cvn71_g, "CVN-71 (VAW-124) - E-2C", roster=0x00000055, strength=4, specialty=0, pilot_skill=4),
        "cvn70_f18e": SquadronSpec(8014, alloc_cid(), 1, "F/A-18E", 8006, cvn70_g, "CVN-70 (VFA-113) - F/A-18E", roster=0x0000AAAA, strength=16, specialty=0, pilot_skill=4),
        "cvn70_ea18g": SquadronSpec(8015, alloc_cid(), 1, "EA-18G", 8006, cvn70_g, "CVN-70 (VAQ-136) - EA-18G", roster=0x000000AA, strength=6, specialty=0, pilot_skill=4),
        "cvn70_mh60r": SquadronSpec(8016, alloc_cid(), 1, "MH-60R", 8006, cvn70_g, "CVN-70 (HSM-78) - MH-60R", roster=0x000000AA, strength=6, specialty=0, pilot_skill=4),
        "cvn65_f18f": SquadronSpec(8017, alloc_cid(), 1, "F/A-18F", 8007, cvn65_g, "CVN-65 (VFA-103) - F/A-18F", roster=0x0000AAAA, strength=16, specialty=0, pilot_skill=4),
        "cvn65_e2c": SquadronSpec(8018, alloc_cid(), 1, "E-2C", 8007, cvn65_g, "CVN-65 (VAW-123) - E-2C", roster=0x00000055, strength=4, specialty=0, pilot_skill=4),
        "tanker_kc10": SquadronSpec(8019, alloc_cid(), 1, "KC-10", divert_vu, divert_grid, "Gangneung AB - KC-10", roster=0x00000055, strength=4, specialty=0, pilot_skill=4),
        "kalma_mig29": SquadronSpec(8020, alloc_cid(), 6, "MiG-29S", kalma_vu, kalma_grid, "Kalma Airport (ZKWS) - MiG-29S", roster=0x0000AAAA, strength=16, specialty=0, pilot_skill=4),
        "kalma_su27": SquadronSpec(8021, alloc_cid(), 6, "Su-27", kalma_vu, kalma_grid, "Kalma Airport (ZKWS) - Su-27", roster=0x0000AAAA, strength=16, specialty=0, pilot_skill=4),
    }
    for sq in sq_specs.values():
        _, sq_ct, _ = ac_db[sq.aircraft]
        unit_records.append(build_squadron_record(sq_tmpl, sq, sq_ct))
        sq_infos.append(build_squadron_info_record(sq_info_tmpl, sq, sq_ct))

    # Helper builders for carrier Strike / Escort / SEAD / ECM and airborne support / CAP flights
    next_fl_vu = 20006
    next_pkg_vu = 12006
    def alloc_fl_vu():
        nonlocal next_fl_vu
        v = next_fl_vu
        next_fl_vu += 1
        return v
    def alloc_pkg_vu():
        nonlocal next_pkg_vu
        v = next_pkg_vu
        next_pkg_vu += 1
        return v

    def make_carrier_combat_flight(
        fl_vu: int,
        pkg_vu: int,
        pkg_cid: int,
        sq: SquadronSpec,
        count: int,
        slot_start: int,
        mission: int,
        cs_name: str,
        cs_num: int,
        loadout: dict[int, tuple[int, int]],
        takeoff_offset_min: float,
        lane_dy: int,
        cruise_alt_ft: int,
        target_grid: tuple[int, int],
        target_vu: int | None,
        target_bldg: int,
        target_act: int,
        route_act: int,
        target_flags: int,
        speed_ktas: float = 420.0,
        loiter_min: float = 0.0,
    ) -> tuple[FlightSpec, int]:
        cx, cy = sq.airbase_grid
        t_to = cur_time + int(round(takeoff_offset_min * 60_000))
        climb_pt = (cx - 32, cy + lane_dy)
        ip_pt = (coast_x + 30, kalma_grid[1] + lane_dy)  # ~16 NM offshore IP
        egr_pt = (cx - 58, cy + lane_dy)
        marshal_pt = (cx, cy - 12)

        t_climb = t_to + travel_time_ms((cx, cy), climb_pt, speed_ktas * 0.85) + 90_000
        t_ip = t_climb + travel_time_ms(climb_pt, ip_pt, speed_ktas)
        t_tgt = t_ip + travel_time_ms(ip_pt, target_grid, speed_ktas)
        t_dep = t_tgt + int(round(loiter_min * 60_000)) if loiter_min > 0 else None
        t_egr_base = t_dep if t_dep is not None else t_tgt
        t_egr = t_egr_base + travel_time_ms(target_grid, egr_pt, speed_ktas)
        t_mar = t_egr + travel_time_ms(egr_pt, marshal_pt, speed_ktas * 0.85)
        t_land = t_mar + travel_time_ms(marshal_pt, (cx, cy), 250.0)

        wps = [
            # WP1 (*Current*): Carrier Catapult Takeoff
            WaypointSpec(
                gx=cx, gy=cy, alt_ft=0, arrive_ms=t_to,
                action=1, route_action=0, formation=0x41, flags=0x104080, target_vu=sq.airbase_vu,
            ),
            # WP2: Climb / Push West across Sea of Japan
            WaypointSpec(
                gx=climb_pt[0], gy=climb_pt[1], alt_ft=cruise_alt_ft, arrive_ms=t_climb,
                action=0, route_action=route_act, formation=0x80, flags=0x0,
            ),
            # WP3: Coastal Ingress / IP (~16 NM offshore)
            WaypointSpec(
                gx=ip_pt[0], gy=ip_pt[1], alt_ft=cruise_alt_ft, arrive_ms=t_ip,
                action=0, route_action=route_act, formation=0x80, flags=0x102008,
            ),
            # WP4: Target / Combat Action over Kalma Airport
            WaypointSpec(
                gx=target_grid[0], gy=target_grid[1], alt_ft=cruise_alt_ft, arrive_ms=t_tgt,
                depart_ms=t_dep,
                action=target_act, route_action=route_act, formation=0x80,
                flags=target_flags, target_vu=target_vu, target_building=target_bldg,
            ),
            # WP5: Egress East over Sea of Japan
            WaypointSpec(
                gx=egr_pt[0], gy=egr_pt[1], alt_ft=cruise_alt_ft + 2000, arrive_ms=t_egr,
                action=3, route_action=0, formation=0x41, flags=0x202802,
            ),
            # WP6: Case III Carrier Marshal South of Boat
            WaypointSpec(
                gx=marshal_pt[0], gy=marshal_pt[1], alt_ft=8000, arrive_ms=t_mar,
                action=0, route_action=0, formation=0x41, flags=0x202800,
            ),
            # WP7: Carrier Recovery (Home CVN)
            WaypointSpec(
                gx=cx, gy=cy, alt_ft=0, arrive_ms=t_land,
                action=7, route_action=0, formation=0x41, flags=0x202900, target_vu=sq.airbase_vu,
            ),
            # WP8: Alternate Divert -> Gangneung AB (RKNN)
            WaypointSpec(
                gx=divert_grid[0], gy=divert_grid[1], alt_ft=0, arrive_ms=t_land,
                action=7, route_action=7, formation=0x41, flags=0x0D00, target_vu=divert_vu,
            ),
        ]

        fl = FlightSpec(
            vu_id=fl_vu,
            camp_id=alloc_cid(),
            pkg_vu=pkg_vu,
            pkg_camp_id=pkg_cid,
            sq_vu=sq.vu_id,
            team=1,
            aircraft=sq.aircraft,
            count=count,
            slot_start=slot_start,
            spawn_grid=(cx, cy),
            spawn_alt_ft=0,
            cur_wp=1,
            mission=mission,
            last_dir=8,  # On carrier deck
            callsign_id=CALLSIGNS[cs_name],
            callsign_num=cs_num,
            loadout=loadout,
            waypoints=wps,
            fuel_burnt=0,
            tot_ms=t_tgt,
            mot_ms=t_egr_base,
            mission_target=target_vu or 0,
            pkg_target_grid=target_grid,
            pkg_target_vu=target_vu or 0,
            priority=220,
            uflags=0x00101080,
        )
        return fl, t_tgt

    # Pre-allocate Hornet 2 & Mako 2 VU_IDs so Red QRA scrambles lock straight onto them!
    spade1_vu = alloc_fl_vu()
    hornet1_vu = alloc_fl_vu()
    hornet2_vu = alloc_fl_vu()
    hornet3_vu = alloc_fl_vu()

    lancer1_vu = alloc_fl_vu()
    mako1_vu = alloc_fl_vu()
    mako2_vu = alloc_fl_vu()
    mako3_vu = alloc_fl_vu()

    vulture1_vu = alloc_fl_vu()
    vulture2_vu = alloc_fl_vu()
    vulture3_vu = alloc_fl_vu()

    # --- Package 1 (CVN-71 USS Theodore Roosevelt): 12x F/A-18E (8 Strike + 4 Escort) + 2x EA-18G SEAD ---
    p1_vu, p1_cid = alloc_pkg_vu(), alloc_cid()
    p1_flights = [
        make_carrier_combat_flight(
            spade1_vu, p1_vu, p1_cid, sq_specs["cvn71_ea18g"], 2, 0,
            mission=11, cs_name="Spade", cs_num=1, loadout=lo_growler_sead,
            takeoff_offset_min=18.0, lane_dy=-2, cruise_alt_ft=24000,
            target_grid=(505, 582), target_vu=sa10_vu, target_bldg=255,
            target_act=14, route_act=0, target_flags=0x2001, speed_ktas=430.0,
        ),
        make_carrier_combat_flight(
            hornet1_vu, p1_vu, p1_cid, sq_specs["cvn71_f18e"], 4, 0,
            mission=10, cs_name="Hornet", cs_num=1, loadout=lo_rhino_escort,
            takeoff_offset_min=20.0, lane_dy=0, cruise_alt_ft=28000,
            target_grid=kalma_grid, target_vu=None, target_bldg=255,
            target_act=10, route_act=10, target_flags=0x6001, speed_ktas=450.0, loiter_min=10.0,
        ),
        make_carrier_combat_flight(
            hornet2_vu, p1_vu, p1_cid, sq_specs["cvn71_f18e"], 4, 2,
            mission=15, cs_name="Hornet", cs_num=2, loadout=lo_rhino_jdam_he,
            takeoff_offset_min=23.0, lane_dy=0, cruise_alt_ft=21000,
            target_grid=kalma_grid, target_vu=kalma_vu, target_bldg=0,
            target_act=17, route_act=0, target_flags=0x2001, speed_ktas=420.0,
        ),
        make_carrier_combat_flight(
            hornet3_vu, p1_vu, p1_cid, sq_specs["cvn71_f18e"], 4, 4,
            mission=15, cs_name="Hornet", cs_num=3, loadout=lo_rhino_jsow,
            takeoff_offset_min=28.0, lane_dy=2, cruise_alt_ft=22000,
            target_grid=kalma_grid, target_vu=kalma_vu, target_bldg=1,
            target_act=17, route_act=0, target_flags=0x2001, speed_ktas=420.0,
        ),
    ]
    unit_records.append(
        build_multi_flight_package_record(
            pkg_tmpl, p1_vu, p1_cid, team=1,
            flight_vus=[f.vu_id for f, _ in p1_flights],
            mission=15, target_grid=kalma_grid, target_vu=kalma_vu, tot_ms=p1_flights[2][1],
        )
    )
    for fl, _ in p1_flights:
        fl_ct, _, fuel_w = ac_db[fl.aircraft]
        unit_records.append(build_flight_record(fl, fl_ct, fuel_w, cur_time))

    # --- Package 2 (CVN-70 USS Carl Vinson): 12x F/A-18E (4 Strike + 8 Escort) + 2x EA-18G Standoff ECM ---
    p2_vu, p2_cid = alloc_pkg_vu(), alloc_cid()
    # Build Lancer 1 Standoff ECM N-S racetrack 28 NM East of Kalma Airport: (564, 598) <-> (564, 570)
    lancer_fl, _ = make_carrier_combat_flight(
        lancer1_vu, p2_vu, p2_cid, sq_specs["cvn70_ea18g"], 2, 0,
        mission=31, cs_name="Lancer", cs_num=1, loadout=lo_growler_ecm,
        takeoff_offset_min=18.0, lane_dy=4, cruise_alt_ft=25000,
        target_grid=(564, 570), target_vu=None, target_bldg=255,
        target_act=26, route_act=26, target_flags=0x2061, speed_ktas=410.0, loiter_min=45.0,
    )
    # Place WP3 cleanly at the North anchor of the ECM racetrack (no backtracking!)
    lancer_fl.waypoints[2] = WaypointSpec(
        gx=564, gy=598, alt_ft=25000,
        arrive_ms=lancer_fl.waypoints[1].arrive_ms + travel_time_ms((631, 596), (564, 598), 410.0),
        action=26, route_action=26, formation=0x80, flags=0x2021,
    )
    t_ecm_leg = travel_time_ms((564, 598), (564, 570), 410.0)
    lancer_fl.waypoints[3].arrive_ms = lancer_fl.waypoints[2].arrive_ms + t_ecm_leg
    lancer_fl.waypoints[3].depart_ms = lancer_fl.waypoints[3].arrive_ms + 45 * 60_000
    p2_flights = [
        (lancer_fl, lancer_fl.tot_ms),
        make_carrier_combat_flight(
            mako1_vu, p2_vu, p2_cid, sq_specs["cvn70_f18e"], 4, 0,
            mission=10, cs_name="Mako", cs_num=1, loadout=lo_rhino_escort,
            takeoff_offset_min=20.0, lane_dy=6, cruise_alt_ft=29000,
            target_grid=kalma_grid, target_vu=None, target_bldg=255,
            target_act=10, route_act=10, target_flags=0x6001, speed_ktas=450.0, loiter_min=10.0,
        ),
        make_carrier_combat_flight(
            mako2_vu, p2_vu, p2_cid, sq_specs["cvn70_f18e"], 4, 2,
            mission=15, cs_name="Mako", cs_num=2, loadout=lo_rhino_jsow,
            takeoff_offset_min=23.0, lane_dy=6, cruise_alt_ft=22000,
            target_grid=kalma_grid, target_vu=kalma_vu, target_bldg=2,
            target_act=17, route_act=0, target_flags=0x2001, speed_ktas=420.0,
        ),
        make_carrier_combat_flight(
            mako3_vu, p2_vu, p2_cid, sq_specs["cvn70_f18e"], 4, 4,
            mission=10, cs_name="Mako", cs_num=3, loadout=lo_rhino_escort,
            takeoff_offset_min=27.0, lane_dy=4, cruise_alt_ft=30000,
            target_grid=kalma_grid, target_vu=None, target_bldg=255,
            target_act=10, route_act=10, target_flags=0x6001, speed_ktas=450.0, loiter_min=15.0,
        ),
    ]
    unit_records.append(
        build_multi_flight_package_record(
            pkg_tmpl, p2_vu, p2_cid, team=1,
            flight_vus=[f.vu_id for f, _ in p2_flights],
            mission=15, target_grid=kalma_grid, target_vu=kalma_vu, tot_ms=p2_flights[2][1],
        )
    )
    for fl, _ in p2_flights:
        fl_ct, _, fuel_w = ac_db[fl.aircraft]
        unit_records.append(build_flight_record(fl, fl_ct, fuel_w, cur_time))

    # --- Package 3 (CVN-65 USS Enterprise): 12x F/A-18F (8 Strike + 4 Escort) ---
    p3_vu, p3_cid = alloc_pkg_vu(), alloc_cid()
    p3_flights = [
        make_carrier_combat_flight(
            vulture1_vu, p3_vu, p3_cid, sq_specs["cvn65_f18f"], 4, 0,
            mission=10, cs_name="Vulture", cs_num=1, loadout=lo_rhino_escort,
            takeoff_offset_min=20.0, lane_dy=-6, cruise_alt_ft=27000,
            target_grid=kalma_grid, target_vu=None, target_bldg=255,
            target_act=10, route_act=10, target_flags=0x6001, speed_ktas=450.0, loiter_min=10.0,
        ),
        make_carrier_combat_flight(
            vulture2_vu, p3_vu, p3_cid, sq_specs["cvn65_f18f"], 4, 2,
            mission=15, cs_name="Vulture", cs_num=2, loadout=lo_rhino_jdam_ap,
            takeoff_offset_min=23.0, lane_dy=-6, cruise_alt_ft=20000,
            target_grid=kalma_grid, target_vu=kalma_vu, target_bldg=3,
            target_act=17, route_act=0, target_flags=0x2001, speed_ktas=420.0,
        ),
        make_carrier_combat_flight(
            vulture3_vu, p3_vu, p3_cid, sq_specs["cvn65_f18f"], 4, 4,
            mission=15, cs_name="Vulture", cs_num=3, loadout=lo_rhino_jdam_he,
            takeoff_offset_min=28.0, lane_dy=-4, cruise_alt_ft=21000,
            target_grid=kalma_grid, target_vu=kalma_vu, target_bldg=255,
            target_act=17, route_act=0, target_flags=0x2001, speed_ktas=420.0,
        ),
    ]
    unit_records.append(
        build_multi_flight_package_record(
            pkg_tmpl, p3_vu, p3_cid, team=1,
            flight_vus=[f.vu_id for f, _ in p3_flights],
            mission=15, target_grid=kalma_grid, target_vu=kalma_vu, tot_ms=p3_flights[1][1],
        )
    )
    for fl, _ in p3_flights:
        fl_ct, _, fuel_w = ac_db[fl.aircraft]
        unit_records.append(build_flight_record(fl, fl_ct, fuel_w, cur_time))

    # --- Airborne Support Flights (Active on Station at T=0!) ---
    def add_orbit_flight(
        sq: SquadronSpec,
        count: int,
        slot_start: int,
        mission: int,
        cs_name: str,
        cs_num: int,
        loadout: dict[int, tuple[int, int]],
        orbit_p1: tuple[int, int],
        orbit_p2: tuple[int, int],
        alt_ft: int,
        speed_ktas: float,
        wp_act: int,
        wp_ract: int,
        loiter_min: float,
        divert_ab: tuple[int, tuple[int, int]] | None = None,
    ):
        fl_vu, pkg_vu = alloc_fl_vu(), alloc_pkg_vu()
        pkg_cid = alloc_cid()
        fl_ct, _, fuel_w = ac_db[sq.aircraft]
        t_leg = travel_time_ms(orbit_p1, orbit_p2, speed_ktas)
        t_loit = int(round(loiter_min * 60_000))
        t_ret = travel_time_ms(orbit_p2, sq.airbase_grid, speed_ktas)
        ldir = compass_dir(orbit_p2[0] - orbit_p1[0], orbit_p2[1] - orbit_p1[1])
        wps = [
            WaypointSpec(
                gx=sq.airbase_grid[0], gy=sq.airbase_grid[1], alt_ft=0,
                arrive_ms=cur_time - 1_200_000, action=1, route_action=0,
                formation=0x41, flags=0x100080, target_vu=sq.airbase_vu,
            ),
            WaypointSpec(
                gx=orbit_p1[0], gy=orbit_p1[1], alt_ft=alt_ft,
                arrive_ms=cur_time, action=wp_act, route_action=wp_ract,
                formation=0x41, flags=0x6021,
            ),
            WaypointSpec(
                gx=orbit_p2[0], gy=orbit_p2[1], alt_ft=alt_ft,
                arrive_ms=cur_time + t_leg, depart_ms=cur_time + t_leg + t_loit,
                action=wp_act, route_action=wp_ract, formation=0x41, flags=0x2061,
            ),
            WaypointSpec(
                gx=sq.airbase_grid[0], gy=sq.airbase_grid[1], alt_ft=0,
                arrive_ms=cur_time + t_leg + t_loit + t_ret,
                action=7, route_action=0, formation=0x41, flags=0x202900, target_vu=sq.airbase_vu,
            ),
        ]
        if divert_ab is not None:
            wps.append(
                WaypointSpec(
                    gx=divert_ab[1][0], gy=divert_ab[1][1], alt_ft=0,
                    arrive_ms=cur_time + t_leg + t_loit + t_ret,
                    action=7, route_action=7, formation=0x41, flags=0x0D00, target_vu=divert_ab[0],
                )
            )
        fl = FlightSpec(
            vu_id=fl_vu, camp_id=alloc_cid(), pkg_vu=pkg_vu, pkg_camp_id=pkg_cid,
            sq_vu=sq.vu_id, team=sq.team, aircraft=sq.aircraft, count=count,
            slot_start=slot_start, spawn_grid=orbit_p1, spawn_alt_ft=alt_ft,
            cur_wp=2, mission=mission, last_dir=ldir,
            callsign_id=CALLSIGNS[cs_name], callsign_num=cs_num,
            loadout=loadout, waypoints=wps,
            fuel_burnt=int(fuel_w * 0.04),
            tot_ms=cur_time, mot_ms=cur_time + t_leg + t_loit,
            pkg_target_grid=orbit_p1, priority=200, uflags=0x00100080,
        )
        unit_records.append(build_package_record(pkg_tmpl, fl, cur_time))
        unit_records.append(build_flight_record(fl, fl_ct, fuel_w, cur_time))

    # 1x E-2C Hawkeye AWACS (CVN-71) orbiting SE of CSG at 26,000 ft
    add_orbit_flight(
        sq_specs["cvn71_e2c"], 1, 0, mission=26, cs_name="Chalice", cs_num=1, loadout={},
        orbit_p1=(flag_x + 15, flag_y - 25), orbit_p2=(flag_x + 15, flag_y + 25),
        alt_ft=26000, speed_ktas=280.0, wp_act=20, wp_ract=20, loiter_min=240.0,
        divert_ab=(divert_vu, divert_grid),
    )
    # 1x E-2C Hawkeye AWACS (CVN-65) orbiting NW of CSG at 28,000 ft
    add_orbit_flight(
        sq_specs["cvn65_e2c"], 1, 0, mission=26, cs_name="Magic", cs_num=1, loadout={},
        orbit_p1=(flag_x - 20, flag_y + 32), orbit_p2=(flag_x - 20, flag_y - 28),
        alt_ft=28000, speed_ktas=280.0, wp_act=20, wp_ract=20, loiter_min=240.0,
        divert_ab=(divert_vu, divert_grid),
    )
    # 1x KC-10 Extender Tanker (REFUEL_BOTH boom + drogue, TACAN_TANKER!) orbiting 24 NM South of CSG at 20,000 ft
    add_orbit_flight(
        sq_specs["tanker_kc10"], 1, 0, mission=28, cs_name="Texaco", cs_num=1, loadout={},
        orbit_p1=(flag_x - 10, flag_y - 44), orbit_p2=(flag_x - 55, flag_y - 44),
        alt_ft=20000, speed_ktas=270.0, wp_act=24, wp_ract=24, loiter_min=240.0,
    )
    # 2x MH-60R Seahawks (CVN-70) airborne Carrier Plane Guard / Maritime Patrol at 600 ft
    add_orbit_flight(
        sq_specs["cvn70_mh60r"], 2, 0, mission=37, cs_name="Hunter", cs_num=1, loadout=lo_mh60r,
        orbit_p1=(flag_x - 3, flag_y + 6), orbit_p2=(flag_x + 8, flag_y - 6),
        alt_ft=600, speed_ktas=120.0, wp_act=0, wp_ract=0, loiter_min=180.0,
    )

    # --- Team 6 (DPRK) Defending Coastal Base Aircraft at Kalma Airport (ZKWS) ---
    # 1) Airborne Coastal BARCAP: 4x MiG-29S (Cobra 1) at 22,000 ft, 14 NM East of Kalma
    add_orbit_flight(
        sq_specs["kalma_mig29"], 4, 0, mission=2, cs_name="Cobra", cs_num=1, loadout=lo_mig29s,
        orbit_p1=(coast_x + 24, kalma_grid[1] + 12), orbit_p2=(coast_x + 24, kalma_grid[1] - 12),
        alt_ft=22000, speed_ktas=420.0, wp_act=12, wp_ract=0, loiter_min=90.0,
    )
    # 2) Airborne Outer BARCAP: 4x Su-27 (Shark 1) at 26,000 ft, 26 NM East of Kalma
    add_orbit_flight(
        sq_specs["kalma_su27"], 4, 0, mission=2, cs_name="Shark", cs_num=1, loadout=lo_su27,
        orbit_p1=(coast_x + 48, kalma_grid[1] - 14), orbit_p2=(coast_x + 48, kalma_grid[1] + 14),
        alt_ft=26000, speed_ktas=440.0, wp_act=12, wp_ract=0, loiter_min=90.0,
    )

    # 3) & 4) Runway QRA Interceptors scrambling directly off Kalma Airport to defend the base!
    def add_red_qra_intercept(sq: SquadronSpec, slot_start: int, cs_name: str, cs_num: int, loadout: dict[int, tuple[int, int]], to_min: float, target_vu: int, alt_ft: int):
        fl_vu, pkg_vu = alloc_fl_vu(), alloc_pkg_vu()
        pkg_cid = alloc_cid()
        fl_ct, _, fuel_w = ac_db[sq.aircraft]
        t_to = cur_time + int(round(to_min * 60_000))
        climb_pt = (coast_x + 25, kalma_grid[1])
        int_pt = (coast_x + 70, kalma_grid[1])
        t_cl = t_to + travel_time_ms(kalma_grid, climb_pt, 400.0) + 60_000
        t_int = t_cl + travel_time_ms(climb_pt, int_pt, 460.0)
        t_cap = t_int + 1_800_000
        t_land = t_cap + travel_time_ms(int_pt, kalma_grid, 400.0)
        wps = [
            WaypointSpec(
                gx=kalma_grid[0], gy=kalma_grid[1], alt_ft=0, arrive_ms=t_to,
                action=1, route_action=0, formation=0x41, flags=0x104080, target_vu=kalma_vu,
            ),
            WaypointSpec(
                gx=climb_pt[0], gy=climb_pt[1], alt_ft=alt_ft, arrive_ms=t_cl,
                action=0, route_action=0, formation=0x80, flags=0x0,
            ),
            WaypointSpec(
                gx=int_pt[0], gy=int_pt[1], alt_ft=alt_ft, arrive_ms=t_int,
                action=13, route_action=0, formation=0x80, flags=0x2001, target_vu=target_vu,
            ),
            WaypointSpec(
                gx=coast_x + 20, gy=kalma_grid[1], alt_ft=alt_ft, arrive_ms=t_int + 240_000,
                depart_ms=t_cap, action=12, route_action=0, formation=0x80, flags=0x2061,
            ),
            WaypointSpec(
                gx=kalma_grid[0], gy=kalma_grid[1], alt_ft=0, arrive_ms=t_land,
                action=7, route_action=0, formation=0x41, flags=0x202900, target_vu=kalma_vu,
            ),
        ]
        fl = FlightSpec(
            vu_id=fl_vu, camp_id=alloc_cid(), pkg_vu=pkg_vu, pkg_camp_id=pkg_cid,
            sq_vu=sq.vu_id, team=6, aircraft=sq.aircraft, count=4, slot_start=slot_start,
            spawn_grid=kalma_grid, spawn_alt_ft=0, cur_wp=1, mission=9, last_dir=8,
            callsign_id=CALLSIGNS[cs_name], callsign_num=cs_num, loadout=loadout,
            waypoints=wps, fuel_burnt=0, tot_ms=t_int, mot_ms=t_cap,
            mission_target=target_vu, pkg_target_grid=int_pt, pkg_target_vu=target_vu,
            priority=240, uflags=0x00101080,
        )
        unit_records.append(build_package_record(pkg_tmpl, fl, cur_time))
        unit_records.append(build_flight_record(fl, fl_ct, fuel_w, cur_time))

    add_red_qra_intercept(sq_specs["kalma_mig29"], 2, "Cobra", 2, lo_mig29s, 23.0, hornet2_vu, 24000)
    add_red_qra_intercept(sq_specs["kalma_su27"], 2, "Shark", 2, lo_su27, 26.0, mako2_vu, 27000)

    kst_min = ((cur_time // 60_000) + KTO_TIMEZONE * 60) % 1440
    kst_str = f"{kst_min // 60:02d}:{kst_min % 60:02d} KST"
    briefing = (
        f"3-Carrier Strike (CVN-71/70/65) {actual_coast_nm:.0f} NM off coast vs Kalma AB in heavy storm "
        f"({kst_str}, 1,200 ft overcast). 36 Super Hornets (20 Strike, 16 Escort) + support vs 16 MiG-29S/Su-27 & SAMs."
    )
    new_cmp = replace_cmp_squadron_table(
        bytearray(cmp_raw),
        sq_infos,
        briefing=briefing,
        new_name=new_name,
        team_points={1: 100, 6: 60},
        cur_time_ms=cur_time,
    )
    file_map[".tea"] = boost_tea_air_experience(
        file_map[".tea"], teams=(1, 6), air_exp=100, team_motto={1: briefing}
    )

    # Update .te team points cleanly (Team 1 U.S. vs Team 6 DPRK)
    te_txt = file_map[".te"].decode("ascii", errors="replace")
    te_txt = te_txt.replace("1 25 25", "1 100 0").replace("6 0 0", "6 60 0")
    file_map[".te"] = te_txt.encode("ascii")

    write_companion_twx(
        bms_dir, output_path, yr, mo, dy, cur_time,
        weather_type=weather_type, inclement_temp_c=inclement_temp_c,
        cloud_base_ft=1200 if weather_type == 3 else None,
        lock_forecast=(weather_type == 3),
    )
    write_and_verify_tac(bms_dir, ordered, file_map, new_cmp, unit_records, new_name, output_path)


def main():
    ap = argparse.ArgumentParser(description="Build multi-flight Falcon BMS 4.38 KTO Tactical Engagements.")
    ap.add_argument("--bms-dir", default=parse_te.DEFAULT_BMS_DIR, help="Falcon BMS 4.38 install directory")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_land = sub.add_parser("carrier-landing", help="Solo Super Hornet airborne ~5 NM astern of CVN-71")
    p_land.add_argument("--name", default="TE_Super_Hornet_Carrier_Landing")
    p_land.add_argument("--aircraft", default="F/A-18E")
    p_land.add_argument("--distance-nm", type=float, default=5.0)
    p_land.add_argument("--alt", type=int, default=1500)
    p_land.add_argument("--speed", type=float, default=250.0)
    p_land.add_argument("--fuel", type=int, default=8000)
    p_land.add_argument("--time", default="sunset-30", help="Time spec: 'noon', 'sunset-30', 'HH:MM' (KST), or 'HH:MMZ'")
    p_land.add_argument("--date", default="2026-12-03", help="Calendar date YYYY-MM-DD written to .twx")
    p_land.add_argument("--weather", type=int, default=0, help="Weather type: 0=SUNNY, 1=FAIR, 2=POOR, 3=INCLEMENT")

    p_dog = sub.add_parser("mountain-dogfight", help="24v24+ guns-only airborne formation dogfight over mountains")
    p_dog.add_argument("--name", default="TE_24v24_Mountain_Guns_Only")
    p_dog.add_argument("--flights-per-type", type=int, default=3, help="4-ship flights per aircraft type (default 3 = 24v24)")
    p_dog.add_argument("--separation-nm", type=float, default=30.0)
    p_dog.add_argument("--alt", type=int, default=16000)
    p_dog.add_argument("--speed", type=float, default=445.0)
    p_dog.add_argument("--f16", default="F-16CM-52")
    p_dog.add_argument("--f18", default="F/A-18E")
    p_dog.add_argument("--enemy1", default="MiG-29S")
    p_dog.add_argument("--enemy2", default="Su-27")
    p_dog.add_argument("--time", default="noon", help="Time spec: 'noon', 'sunset-30', 'HH:MM' (KST), or 'HH:MMZ'")
    p_dog.add_argument("--date", default="2025-06-15", help="Calendar date YYYY-MM-DD written to .twx")
    p_dog.add_argument("--weather", type=int, default=0, help="Weather type: 0=SUNNY, 1=FAIR, 2=POOR, 3=INCLEMENT")
    p_dog.add_argument(
        "--commit-mode",
        choices=("catm", "rear-ir", "guns-only"),
        default="catm",
        help="Anti-Winchester AI commit mode: 'catm' (inert CATM-9X, default), 'rear-ir' (1-NM rear-aspect AIM-9B/AA-2C), or 'guns-only'",
    )

    p_strike = sub.add_parser("carrier-strike", help="3-carrier 80 NM coastal airbase strike in very inclement weather")
    p_strike.add_argument("--name", default="TE_3Carrier_Coastal_Strike")
    p_strike.add_argument("--distance-nm", type=float, default=80.0, help="Distance in NM from flagship CVN-71 to coast (default 80)")
    p_strike.add_argument("--time", default="11:00", help="Time spec: 'noon', 'sunset-30', 'HH:MM' (KST), or 'HH:MMZ'")
    p_strike.add_argument("--date", default="2025-10-15", help="Calendar date YYYY-MM-DD written to .twx")
    p_strike.add_argument("--weather", type=int, default=3, help="Weather type: 0=SUNNY, 1=FAIR, 2=POOR, 3=INCLEMENT (default 3)")
    p_strike.add_argument("--temp", type=int, default=8, help="Inclement temperature in C (+8 = heavy rain/storm, -6 = snow)")

    args = ap.parse_args()
    bms_dir = Path(args.bms_dir)
    out_path = bms_dir / "Data" / "Campaign" / f"{args.name}.tac"

    if args.cmd == "carrier-landing":
        build_carrier_landing_te(
            bms_dir=bms_dir,
            new_name=args.name,
            output_path=out_path,
            aircraft=args.aircraft,
            distance_nm=args.distance_nm,
            altitude_ft=args.alt,
            speed_ktas=args.speed,
            fuel_lbs=args.fuel,
            time_spec=args.time,
            date_str=args.date,
            weather_type=args.weather,
        )
    elif args.cmd == "mountain-dogfight":
        build_mountain_dogfight_te(
            bms_dir=bms_dir,
            new_name=args.name,
            output_path=out_path,
            flights_per_type=args.flights_per_type,
            separation_nm=args.separation_nm,
            base_alt_ft=args.alt,
            speed_ktas=args.speed,
            f16_aircraft=args.f16,
            f18_aircraft=args.f18,
            enemy1_aircraft=args.enemy1,
            enemy2_aircraft=args.enemy2,
            time_spec=args.time,
            date_str=args.date,
            weather_type=args.weather,
            commit_mode=args.commit_mode,
        )
    elif args.cmd == "carrier-strike":
        build_carrier_strike_te(
            bms_dir=bms_dir,
            new_name=args.name,
            output_path=out_path,
            distance_nm=args.distance_nm,
            time_spec=args.time,
            date_str=args.date,
            weather_type=args.weather,
            inclement_temp_c=args.temp,
        )


if __name__ == "__main__":
    main()
