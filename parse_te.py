#!/usr/bin/env python3
"""
Falcon BMS 4.38 Tactical Engagement (.tac) Parser

Extracts mission metadata, teams, diplomatic stances, air flights (aircraft type,
count, altitude, mission role, weapon loadouts), naval task forces, and ground
units directly from a Falcon BMS .tac binary archive using the local BMS XML
object database.

Usage:
    python parse_te.py <tac_name_or_path> [--bms-dir "<BMS_DIR>"] [--enemies-only] [--details] [--json]
"""

import argparse
import json
import os
import re
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

DEFAULT_BMS_DIR = os.environ.get("BMS_DIR", r"C:\Falcon BMS 4.38")

MISSIONS = {
    0: "NONE", 1: "BARCAP", 2: "BARCAP2", 3: "HAVCAP", 4: "TARCAP", 5: "RESCAP",
    6: "AMBUSHCAP", 7: "SWEEP", 8: "ALERT", 9: "INTERCEPT", 10: "ESCORT",
    11: "SEAD_STRIKE", 12: "SEAD_ESCORT", 13: "OCA_STRIKE", 14: "INT_STRIKE",
    15: "STRIKE", 16: "DEEP_STRIKE", 17: "STSTRIKE", 18: "STRAT_BOMB",
    19: "FAC", 20: "ONCALL_CAS", 21: "PRPLANCAS", 22: "CAS", 23: "SAD",
    24: "INT", 25: "BAI", 26: "AWACS", 27: "JSTAR", 28: "TANKER", 29: "RECON",
    30: "BDA", 31: "ECM", 32: "AIRCAV", 33: "AIRLIFT", 34: "SAR", 35: "ASW",
    36: "ASHIP", 37: "PATROL", 38: "RECONPATROL", 39: "ABORT", 40: "TRAINING",
}

UNIT_TYPE_NAMES = {
    ("2", "1"): "Flight",
    ("2", "2"): "Package",
    ("2", "3"): "Squadron",
    ("3", "1"): "Battalion",
    ("3", "2"): "Brigade",
    ("4", "1"): "TaskForce",
}

DEFAULT_KOREA_TEAMS = {
    0: "Neutral",
    1: "Team 1 (US / Coalition)",
    2: "Team 2 (ROK)",
    3: "Team 3 (Japan)",
    4: "Team 4 (CIS / Russia)",
    5: "Team 5 (PRC / China)",
    6: "Team 6 (DPRK / North Korea)",
    7: "Team 7 (GORN / Other)",
}

WEATHER_NAMES = {0: "SUNNY", 1: "FAIR", 2: "POOR", 3: "INCLEMENT"}

STANCE_NAMES = {
    0: "NEUTRAL",
    1: "ALLY",
    2: "FRIENDLY",
    3: "NEUTRAL",
    4: "HOSTILE",
    5: "ENEMY",
}


def f4_lzss_expand(buf: bytes, out_size: int) -> bytes:
    """Decompress a Falcon 4 / BMS LZSS stream.

    Format:
      - 1-byte flag mask, consumed LSB-first (bit 0..7).
      - Flag bit == 1: 1 literal byte.
      - Flag bit == 0: 2-byte big-endian backreference:
          length = ((val >> 12) & 0xF) + 2
          offset = val & 0xFFF  (absolute index into 4096-byte ring buffer)
      - Ring buffer is zero-initialized with initial cursor at index 1.
    """
    window = bytearray(4096)
    cur = 1
    out = bytearray()
    i = 0
    n = len(buf)
    while i < n and len(out) < out_size:
        flags = buf[i]
        i += 1
        for bit in range(8):
            if len(out) >= out_size or i >= n:
                break
            if (flags >> bit) & 1:
                c = buf[i]
                i += 1
                out.append(c)
                window[cur] = c
                cur = (cur + 1) & 4095
            else:
                if i + 1 >= n:
                    break
                v = (buf[i] << 8) | buf[i + 1]
                i += 2
                mlen = ((v >> 12) & 0xF) + 2
                mpos = v & 0xFFF
                for k in range(mlen):
                    c = window[(mpos + k) & 4095]
                    out.append(c)
                    window[cur] = c
                    cur = (cur + 1) & 4095
                    if len(out) >= out_size:
                        break
    return bytes(out)


def unpack_tac(tac_path: Path) -> dict[str, bytes]:
    """Read the embedded file table of a .tac / .cam archive."""
    data = tac_path.read_bytes()
    table_off = struct.unpack_from("<I", data, 0)[0]
    num_files = struct.unpack_from("<I", data, table_off)[0]
    pos = table_off + 4
    files = {}
    for _ in range(num_files):
        name_len = data[pos]
        pos += 1
        name = data[pos : pos + name_len].decode("ascii", errors="replace")
        pos += name_len
        off, sz = struct.unpack_from("<II", data, pos)
        pos += 8
        ext = Path(name).suffix.lower()
        files[ext] = data[off : off + sz]
    return files


def load_bms_db(bms_dir: Path):
    """Load Falcon4_CT.xml, Falcon4_UCD.xml, Falcon4_VCD.xml, Falcon4_WCD.xml."""
    obj_dir = bms_dir / "Data" / "Terrdata" / "objects"
    ct_by_idx = {}
    for elem in ET.parse(obj_dir / "Falcon4_CT.xml").getroot():
        idx = int(elem.attrib["Num"])
        ct_by_idx[idx] = {
            "Domain": (elem.findtext("Domain") or "").strip(),
            "Class": (elem.findtext("Class") or "").strip(),
            "Type": (elem.findtext("Type") or "").strip(),
            "SubType": (elem.findtext("SubType") or "").strip(),
            "Specific": (elem.findtext("Specific") or "").strip(),
        }

    ucd_by_ct = {}
    for elem in ET.parse(obj_dir / "Falcon4_UCD.xml").getroot():
        d = {c.tag: (c.text or "").strip() for c in elem}
        if "CtIdx" in d and d["CtIdx"].isdigit():
            ucd_by_ct[int(d["CtIdx"])] = d

    vcd_by_ct = {}
    for elem in ET.parse(obj_dir / "Falcon4_VCD.xml").getroot():
        ct_txt = (elem.findtext("CtIdx") or "").strip()
        if ct_txt.isdigit():
            vcd_by_ct[int(ct_txt)] = {
                "Name": (elem.findtext("Name") or "").strip(),
                "NCTR": (elem.findtext("NCTR") or "").strip(),
            }

    wcd_by_idx = {}
    for elem in ET.parse(obj_dir / "Falcon4_WCD.xml").getroot():
        wcd_by_idx[int(elem.attrib["Num"])] = (elem.findtext("Name") or "").strip()

    return ct_by_idx, ucd_by_ct, vcd_by_ct, wcd_by_idx


def parse_te_text(te_bytes: bytes) -> dict[int, str]:
    """Parse team names from the plain-text .te embedded file."""
    teams = {}
    lines = [ln.strip() for ln in te_bytes.decode("ascii", errors="replace").splitlines()]
    i = 0
    cur_team = None
    while i < len(lines):
        if lines[i] == ":Team" and i + 1 < len(lines):
            parts = lines[i + 1].split()
            if parts and parts[0].isdigit():
                cur_team = int(parts[0])
            i += 2
        elif lines[i] == ":TeamName" and i + 1 < len(lines) and cur_team is not None:
            name = lines[i + 1]
            if name and name != "---":
                teams[cur_team] = name
            i += 2
        else:
            i += 1
    return teams


def parse_tea_stances(tea_bytes: bytes) -> dict[int, tuple[int, ...]]:
    """Extract the 8-team diplomatic stance matrix from the .tea embedded file."""
    stances: dict[int, tuple[int, ...]] = {}
    if len(tea_bytes) < 40:
        return stances
    et = tea_bytes[10:12]
    p = 2
    while p < len(tea_bytes) - 40:
        idx = tea_bytes.find(et, p)
        if idx == -1 or idx < 8:
            break
        vu_num, vu_cr = struct.unpack_from("<II", tea_bytes, idx - 8)
        who, cteam, _ = struct.unpack_from("<BBH", tea_bytes, idx + 2)
        if vu_cr == 0 and 0 < vu_num < 100000 and who <= 7 and who == cteam:
            stances[who] = struct.unpack_from("<8H", tea_bytes, idx + 14)
            p = idx + 100
        else:
            p = idx + 1
    return stances


def count_roster(roster: int) -> int:
    """Count total active elements across the 16 2-bit roster slots."""
    return sum((roster >> (s * 2)) & 3 for s in range(16))


def parse_flight_details(chunk: bytes, package_vu_ids: set[bytes], wcd_by_idx: dict[int, str]):
    """Extract mission role, package ID, squadron ID, and weapon loadouts from a Flight record."""
    pidx = -1
    for pkg_bytes in package_vu_ids:
        pos = chunk.rfind(pkg_bytes, max(0, len(chunk) - 120))
        if pos != -1:
            pidx = pos
            break

    if pidx == -1 or pidx < 7:
        return {"mission": "UNKNOWN", "package_vu": None, "squadron_vu": None, "loadouts": []}

    pkg_id, _ = struct.unpack_from("<II", chunk, pidx)
    sq_id, _ = struct.unpack_from("<II", chunk, pidx + 8)
    mission_code = chunk[pidx - 7]
    mission_name = MISSIONS.get(mission_code, f"MISSION_{mission_code}")

    # Loadouts precede the 7-byte mission block:
    # [num_loadouts: u8] followed by num_loadouts * (WeaponID[16]: u16 + WeaponCount[16]: u8 = 48 bytes)
    loadouts = []
    for k in (1, 2, 3, 4):
        idx = pidx - 7 - 48 * k - 1
        if idx >= 74 and chunk[idx] == k:
            valid = True
            parsed = []
            for li in range(k):
                base = idx + 1 + li * 48
                wids = struct.unpack_from("<16H", chunk, base)
                wcnts = struct.unpack_from("<16B", chunk, base + 32)
                counts: dict[str, int] = {}
                for w, cnt in zip(wids, wcnts):
                    if w > 0 and cnt > 0:
                        if w not in wcd_by_idx:
                            valid = False
                            break
                        wname = wcd_by_idx[w]
                        if wname.startswith("20mm") or wname.startswith("30mm") or "Gun" in wname or "Cannon" in wname:
                            counts[wname] = 1
                        else:
                            counts[wname] = counts.get(wname, 0) + cnt
                if not valid:
                    break
                parsed.append(counts)
            if valid:
                loadouts = parsed
                break

    return {
        "mission": mission_name,
        "package_vu": pkg_id,
        "squadron_vu": sq_id,
        "loadouts": loadouts,
        "last_dir": chunk[pidx - 5],
        "slots": list(chunk[pidx + 24 : pidx + 28]) if pidx + 43 <= len(chunk) else [],
        "plane_stats": list(chunk[pidx + 32 : pidx + 36]) if pidx + 43 <= len(chunk) else [],
        "callsign_id": chunk[pidx + 41] if pidx + 43 <= len(chunk) else None,
        "callsign_num": chunk[pidx + 42] if pidx + 43 <= len(chunk) else None,
    }


def decode_flight_waypoints(chunk: bytes, cur_time_ms: int) -> tuple[list[dict], dict]:
    """Decode BMS 4.38 WayPointClass stream + 50-byte post-waypoint block from a Flight chunk."""
    n_wp = struct.unpack_from("<H", chunk, 72)[0]
    pos = 74
    wps = []
    for i in range(n_wp):
        if pos + 18 > len(chunk):
            break
        haves = chunk[pos]
        pos += 1
        gx, gy, gz = struct.unpack_from("<hhh", chunk, pos)
        pos += 6
        arrive = struct.unpack_from("<I", chunk, pos)[0]
        pos += 4
        act, ract, form = struct.unpack_from("<BBB", chunk, pos)
        pos += 3
        flags = struct.unpack_from("<I", chunk, pos)[0]
        pos += 4
        targets = []
        if haves & 0x02:
            for _ in range(5):
                t_vu, _, t_bld = struct.unpack_from("<IIB", chunk, pos)
                pos += 9
                if t_vu:
                    targets.append(t_vu)
        depart = None
        if haves & 0x01:
            depart = struct.unpack_from("<I", chunk, pos)[0]
            pos += 4
        wps.append({
            "wp": i + 1,
            "grid": [gx, gy],
            "alt_ft": gz * 10,
            "arrive_min": round((arrive - cur_time_ms) / 60000.0, 1),
            "depart_min": round((depart - cur_time_ms) / 60000.0, 1) if depart is not None else None,
            "action": act,
            "route_action": ract,
            "formation": hex(form),
            "flags": hex(flags),
            "targets": targets,
        })
    post = {}
    if pos + 50 <= len(chunk):
        pos_z, fuel_burnt = struct.unpack_from("<fI", chunk, pos)
        fuels = struct.unpack_from("<4I", chunk, pos + 8)
        post = {"pos_z": int(round(-pos_z)), "fuel_burnt": fuel_burnt, "fuel_max": fuels[0]}
    return wps, post


def decode_twx(twx_path: Path) -> dict | None:
    """Decode a Falcon BMS 4.38 companion .twx weather/date sidecar (ver=8, 728 bytes)."""
    if not twx_path.exists() or twx_path.stat().st_size < 24:
        return None
    raw = twx_path.read_bytes()
    ver, yr, mo, dy, tms, wtype = struct.unpack_from("<6I", raw, 0)
    info: dict = {
        "version": ver,
        "date": f"{yr:04d}-{mo:02d}-{dy:02d}",
        "time_ms": tms,
        "weather": WEATHER_NAMES.get(wtype, f"TYPE_{wtype}"),
        "weather_id": wtype,
    }
    if ver == 8 and len(raw) >= 728:
        wtype2 = struct.unpack_from("<I", raw, 24)[0]
        ceil_ft, base_ft, _, top_ft = struct.unpack_from("<4i", raw, 48)
        cover = round(struct.unpack_from("<f", raw, 88)[0], 3)
        forecasts = [WEATHER_NAMES.get(struct.unpack_from("<i", raw, o)[0], "?") for o in (248, 256, 264, 272, 280, 288)]
        wind_dir, wind_sfc = struct.unpack_from("<2i", raw, 296)
        temps = struct.unpack_from("<4i", raw, 696)
        press = struct.unpack_from("<4i", raw, 712)
        idx = wtype if 0 <= wtype <= 3 else 0
        info.update({
            "weather_2": WEATHER_NAMES.get(wtype2, f"TYPE_{wtype2}"),
            "cloud_base_ft": base_ft,
            "cloud_top_ft": top_ft,
            "ceiling_ft": ceil_ft,
            "cloud_cover": cover,
            "wind_dir_deg": wind_dir,
            "wind_sfc_kt": wind_sfc,
            "temp_c": temps[idx],
            "pressure_hpa": press[idx],
            "temps_by_type": list(temps),
            "pressure_by_type": list(press),
            "forecast_6step": forecasts,
        })
    return info


def parse_tac(tac_path: Path, bms_dir: Path) -> dict:
    ct_by_idx, ucd_by_ct, vcd_by_ct, wcd_by_idx = load_bms_db(bms_dir)
    files = unpack_tac(tac_path)

    version = files.get(".ver", b"").decode("ascii", errors="replace").strip()
    te_teams = parse_te_text(files[".te"]) if ".te" in files else {}
    tea_stances = parse_tea_stances(files[".tea"]) if ".tea" in files else {}

    briefing = ""
    cur_time_ms = 0
    if ".cmp" in files:
        cmp_b = files[".cmp"]
        _, usize = struct.unpack_from("<II", cmp_b, 0)
        cmp_raw = f4_lzss_expand(cmp_b[8:], usize)
        cur_time_ms = struct.unpack_from("<I", cmp_raw, 0)[0]
        m = re.search(rb"[\x20-\x7e]{12,}", cmp_raw[360:1900])
        if m:
            briefing = m.group(0).decode("ascii", errors="replace").strip()

    evt_count = 0
    if ".evt" in files and len(files[".evt"]) >= 2:
        evt_count = struct.unpack_from("<H", files[".evt"], 0)[0]

    uni_b = files[".uni"]
    _, n_units, usize = struct.unpack_from("<IHI", uni_b, 0)
    uni = f4_lzss_expand(uni_b[10:], usize)

    headers = []
    last_off = -100
    for off in range(0, len(uni) - 40):
        if off < last_off + 70:
            continue
        t1 = struct.unpack_from("<H", uni, off)[0]
        t2 = struct.unpack_from("<H", uni, off + 10)[0]
        if t1 == t2 and t1 >= 100:
            ct_idx = t1 - 100
            ct = ct_by_idx.get(ct_idx)
            if ct and ct["Class"] == "6":
                vu_num, vu_creator = struct.unpack_from("<II", uni, off + 2)
                x, y = struct.unpack_from("<hh", uni, off + 12)
                z = struct.unpack_from("<f", uni, off + 16)[0]
                owner = uni[off + 28]
                camp_id = struct.unpack_from("<H", uni, off + 29)[0]
                if (
                    0 < vu_num < 1_000_000
                    and vu_creator < 10
                    and 0 <= x <= 2048
                    and 0 <= y <= 2048
                    and -120000.0 <= z <= 100.0
                    and owner <= 7
                    and camp_id > 0
                ):
                    headers.append((off, ct_idx, vu_num, vu_creator))
                    last_off = off

    package_vu_ids = set()
    for off, ct_idx, vu_num, vu_creator in headers:
        ct = ct_by_idx[ct_idx]
        if ct["Domain"] == "2" and ct["Type"] == "2":
            package_vu_ids.add(struct.pack("<II", vu_num, vu_creator))

    units = []
    for idx, (off, ct_idx, vu_num, vu_creator) in enumerate(headers):
        next_off = headers[idx + 1][0] if idx + 1 < len(headers) else len(uni)
        ct = ct_by_idx[ct_idx]
        ucd = ucd_by_ct.get(ct_idx, {})
        utype = UNIT_TYPE_NAMES.get((ct["Domain"], ct["Type"]), f"Dom{ct['Domain']}/Typ{ct['Type']}")

        x, y = struct.unpack_from("<hh", uni, off + 12)
        z = struct.unpack_from("<f", uni, off + 16)[0]
        owner = uni[off + 28]
        camp_id = struct.unpack_from("<H", uni, off + 29)[0]
        roster = struct.unpack_from("<I", uni, off + 35)[0]

        entry = {
            "unit_type": utype,
            "team": owner,
            "team_name": te_teams.get(owner, DEFAULT_KOREA_TEAMS.get(owner, f"Team {owner}")),
            "camp_id": camp_id,
            "vu_id": vu_num,
            "ct_idx": ct_idx,
            "ucd_name": ucd.get("Name", ""),
            "grid": [x, y],
            "altitude_ft": int(round(-z)),
            "count": count_roster(roster),
        }

        if utype == "Flight":
            vct = int(ucd.get("VehicleCtIdx_0", "0") or "0")
            vcd = vcd_by_ct.get(vct, {})
            entry["aircraft"] = vcd.get("Name", f"CT#{vct}")
            entry["nctr"] = vcd.get("NCTR", "")
            entry["cur_wp"] = struct.unpack_from("<H", uni, off + 66)[0]
            details = parse_flight_details(uni[off:next_off], package_vu_ids, wcd_by_idx)
            entry.update(details)
            wps, post = decode_flight_waypoints(uni[off:next_off], cur_time_ms)
            entry["waypoints"] = wps
            entry.update(post)
        elif utype == "Squadron":
            vct = int(ucd.get("VehicleCtIdx_0", "0") or "0")
            vcd = vcd_by_ct.get(vct, {})
            entry["aircraft"] = vcd.get("Name", f"CT#{vct}")
        elif utype in ("TaskForce", "Battalion", "Brigade"):
            elements = []
            for slot in range(16):
                alive = (roster >> (slot * 2)) & 3
                if alive > 0:
                    vct = int(ucd.get(f"VehicleCtIdx_{slot}", "0") or "0")
                    vcd = vcd_by_ct.get(vct, {})
                    el_name = ucd.get(f"ElementName_{slot}", "")
                    prefix = ucd.get(f"ElementNamePrefix_{slot}", "")
                    full_name = f"{prefix} {el_name}".strip() if el_name else vcd.get("Name", f"CT#{vct}")
                    elements.append({"name": full_name, "vehicle": vcd.get("Name", ""), "count": alive})
            entry["elements"] = elements

        units.append(entry)

    twx_info = decode_twx(tac_path.with_suffix(".twx"))

    return {
        "file": str(tac_path),
        "version": version,
        "time_utc_ms": cur_time_ms,
        "time_utc": f"{(cur_time_ms // 3_600_000) % 24:02d}:{(cur_time_ms // 60_000) % 60:02d}Z",
        "time_kst": f"{((cur_time_ms // 3_600_000) + 9) % 24:02d}:{(cur_time_ms // 60_000) % 60:02d} KST",
        "twx": twx_info,
        "briefing": briefing,
        "event_count": evt_count,
        "expected_units": n_units,
        "parsed_units": len(units),
        "teams": te_teams,
        "stances": {str(k): list(v) for k, v in tea_stances.items()},
        "units": units,
    }


def print_report(result: dict, enemies_only: bool = False, details: bool = False):
    print(f"=== {Path(result['file']).name} (v{result['version']}) ===")
    twx = result.get("twx")
    twx_str = f" | Date: {twx['date']} ({twx['weather']})" if twx else " | No .twx (uses PC date)"
    print(f"Time     : {result.get('time_kst', '?')} ({result.get('time_utc', '?')}){twx_str}")
    if details and twx and "cloud_base_ft" in twx:
        fc = "/".join(w[:3] for w in twx["forecast_6step"])
        print(
            f"Weather  : base={twx['cloud_base_ft']:,} ft, tops={twx['cloud_top_ft']:,} ft, "
            f"cover={int(round(twx['cloud_cover']*100))}%, wind={twx['wind_dir_deg']:03d}@{twx['wind_sfc_kt']}kt, "
            f"temp={twx['temp_c']}C, QNH={twx['pressure_hpa']} hPa, forecast=[{fc}]"
        )
    if result["briefing"]:
        print(f"Briefing : {result['briefing']}")
    print(f"Units    : {result['parsed_units']}/{result['expected_units']} | Triggered Events: {result['event_count']}")

    friendly_team = min(result["teams"].keys()) if result["teams"] else 1
    player_stances = result.get("stances", {}).get(str(friendly_team))

    teams_present = sorted({u["team"] for u in result["units"]})
    for team in teams_present:
        if team == friendly_team:
            side_tag = "PLAYER"
            is_enemy = False
        elif player_stances and team < len(player_stances):
            st = player_stances[team]
            side_tag = STANCE_NAMES.get(st, f"STANCE_{st}")
            is_enemy = st >= 4
        else:
            side_tag = "NEUTRAL" if team == 0 else "ENEMY"
            is_enemy = team != 0

        if enemies_only and not is_enemy:
            continue
        team_units = [u for u in result["units"] if u["team"] == team]
        tname = team_units[0]["team_name"]
        print(f"\n--- [{side_tag}] Team {team}: {tname} ---")

        flights = [u for u in team_units if u["unit_type"] == "Flight"]
        surface = [u for u in team_units if u["unit_type"] in ("TaskForce", "Battalion", "Brigade")]
        squadrons = [u for u in team_units if u["unit_type"] == "Squadron"]

        if flights:
            total_ac = sum(f["count"] for f in flights)
            print(f"  Flights ({len(flights)} flights, {total_ac} aircraft total):")
            for f in flights:
                nctr = f" [NCTR: {f['nctr']}]" if f.get("nctr") else ""
                print(
                    f"    - {f['count']}x {f['aircraft']}{nctr} | Role: {f['mission']} | "
                    f"Alt: {f['altitude_ft']:,} ft | Grid: ({f['grid'][0]}, {f['grid'][1]}) | Pkg: {f['package_vu']}"
                )
                for idx, lo in enumerate(f.get("loadouts", [])):
                    if lo:
                        wpn_str = ", ".join(f"{cnt}x {w}" for w, cnt in lo.items())
                        label = "Loadout (each)" if len(f["loadouts"]) == 1 else f"Loadout #{idx+1}"
                        print(f"        {label}: {wpn_str}")
                if details:
                    print(
                        f"        Details: cur_wp={f.get('cur_wp')}/{len(f.get('waypoints', []))} | "
                        f"dir={f.get('last_dir')} | fuel={f.get('fuel_max', 0) - f.get('fuel_burnt', 0):,}/{f.get('fuel_max', 0):,} lbs | "
                        f"slots={f.get('slots')} | plane_stats={f.get('plane_stats')} | cs=({f.get('callsign_id')},{f.get('callsign_num')})"
                    )
                    for wp in f.get("waypoints", []):
                        dep = f" dep={wp['depart_min']:+.1f}m" if wp["depart_min"] is not None else ""
                        tgt = f" tgt={wp['targets']}" if wp["targets"] else ""
                        mark = "*" if wp["wp"] == f.get("cur_wp") else " "
                        print(
                            f"         {mark}WP{wp['wp']}: ({wp['grid'][0]:4d},{wp['grid'][1]:4d}) "
                            f"alt={wp['alt_ft']:5,d}ft arr={wp['arrive_min']:+6.1f}m{dep} "
                            f"act={wp['action']:2d} ract={wp['route_action']:2d} flg={wp['flags']}{tgt}"
                        )

        if surface:
            print(f"  Surface / Ground Units ({len(surface)}):")
            for s in surface:
                el_summary = ", ".join(f"{e['count']}x {e['name']}" for e in s.get("elements", []))
                print(f"    - {s['unit_type']} ({s['ucd_name']}, {s['count']} active): {el_summary}")

        if squadrons and not enemies_only:
            sq_str = ", ".join(f"{sq['aircraft']} (id={sq['vu_id']})" for sq in squadrons)
            print(f"  Parent Squadrons: {sq_str}")


def main():
    ap = argparse.ArgumentParser(description="Inspect units and enemies in a Falcon BMS 4.38 .tac file.")
    ap.add_argument("tac_file", help="Path to the .tac file (or filename inside Data\\Campaign)")
    ap.add_argument("--bms-dir", default=DEFAULT_BMS_DIR, help=f"Falcon BMS install directory (default: {DEFAULT_BMS_DIR})")
    ap.add_argument("--enemies-only", action="store_true", help="Only show enemy teams and units")
    ap.add_argument("--details", action="store_true", help="Show flight waypoints, fuel, slots, plane_stats, and callsign IDs")
    ap.add_argument("--json", action="store_true", dest="as_json", help="Output machine-readable JSON")
    args = ap.parse_args()

    bms_dir = Path(args.bms_dir)
    tac_path = Path(args.tac_file)
    if not tac_path.exists():
        candidate = bms_dir / "Data" / "Campaign" / args.tac_file
        if not candidate.exists() and not args.tac_file.lower().endswith(".tac"):
            candidate = bms_dir / "Data" / "Campaign" / (args.tac_file + ".tac")
        if candidate.exists():
            tac_path = candidate
        else:
            print(f"Error: TAC file not found: {args.tac_file}", file=sys.stderr)
            sys.exit(1)

    result = parse_tac(tac_path, bms_dir)
    if args.as_json:
        print(json.dumps(result, indent=2))
    else:
        print_report(result, enemies_only=args.enemies_only, details=args.details)


if __name__ == "__main__":
    main()
