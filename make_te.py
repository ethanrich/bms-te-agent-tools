#!/usr/bin/env python3
"""
Falcon BMS 4.38 Tactical Engagement (.tac) Builder

Creates a new KTO carrier-based 1v1 intercept Tactical Engagement (.tac) by
cloning a known-good BMS 4.38 carrier template, patching the binary .cmp and
.uni streams (aircraft types, validated pylon loadouts, enemy position/altitude,
briefing, save name, and SquadronInfo metadata), recompressing with Falcon 4
LZSS, repacking the .tac archive, and verifying the result with parse_te.py.

Usage:
    # Build a custom Super Hornet vs J-16 TE (100 NM WNW, packed AMRAAMs + Sidewinders)
    python make_te.py --name TE_Super_Hornet_1v1_Intercept

    # Customize adversary aircraft, loadout, position, and altitude
    python make_te.py --name TE_Custom_Intercept ^
        --enemy-aircraft "Su-35S" ^
        --enemy-loadout "0:511:15,1:845:1,2:119:1,3:120:1,5:120:1,7:120:1,9:120:1,10:119:1,11:845:1" ^
        --enemy-grid 125,350 --enemy-alt 28000 ^
        --briefing "Launch from CVN-71 and intercept the inbound Su-35S 100 NM WNW."
"""

import argparse
import math
import struct
import sys
from pathlib import Path

import parse_te
from query_bms_db import find_aircraft_records, get_aircraft_hardpoints, load_wld

KM_TO_NM = 0.5399568

DEFAULT_PLAYER_LOADOUT = {
    0:  (492, 40),  # 20mm M61
    1:  (176,  1),  # AIM-9X Sidewinder (wingtip L)
    2:  (176,  1),  # AIM-9X Sidewinder (outboard L)
    3:  (159,  2),  # AIM-120C AMRAAM x2 (midboard L)
    4:  (159,  2),  # AIM-120C AMRAAM x2 (inboard L)
    5:  (159,  1),  # AIM-120C AMRAAM (cheek L)
    6:  (99,   1),  # Tank 480gal (centerline)
    7:  (159,  1),  # AIM-120C AMRAAM (cheek R)
    8:  (159,  2),  # AIM-120C AMRAAM x2 (inboard R)
    9:  (159,  2),  # AIM-120C AMRAAM x2 (midboard R)
    10: (176,  1),  # AIM-9X Sidewinder (outboard R)
    11: (176,  1),  # AIM-9X Sidewinder (wingtip R)
}

DEFAULT_ENEMY_LOADOUT = {
    0:  (511, 15),  # 30mm GSH-30-1
    1:  (18,   1),  # PL-10E (wingtip L)
    3:  (45,   2),  # PL-12 x2 (midboard L)
    5:  (706,  1),  # PL-15 (intake L)
    7:  (706,  1),  # PL-15 (intake R)
    9:  (45,   2),  # PL-12 x2 (midboard R)
    11: (18,   1),  # PL-10E (wingtip R)
}


def f4_lzss_compress_literal(raw: bytes) -> bytes:
    """Encode raw bytes as a valid Falcon 4 / BMS LZSS stream using literal blocks.

    Every group is preceded by flag byte 0xFF (all 8 LSB-first bits = 1 -> literal).
    This is 100% compliant with BMS's LZSS_Expand without ring-buffer edge cases.
    """
    out = bytearray()
    n = len(raw)
    i = 0
    while i < n:
        out.append(0xFF)
        out.extend(raw[i : i + 8])
        i += 8
    return bytes(out)


def unpack_tac_ordered(tac_path: Path) -> list[tuple[str, bytes]]:
    """Unpack a .tac archive preserving original embedded file order."""
    data = tac_path.read_bytes()
    table_off = struct.unpack_from("<I", data, 0)[0]
    num_files = struct.unpack_from("<I", data, table_off)[0]
    pos = table_off + 4
    ordered: list[tuple[str, bytes]] = []
    for _ in range(num_files):
        nlen = data[pos]
        pos += 1
        fname = data[pos : pos + nlen].decode("ascii", errors="replace")
        pos += nlen
        off, sz = struct.unpack_from("<II", data, pos)
        pos += 8
        ext = Path(fname).suffix.lower()
        ordered.append((ext, data[off : off + sz]))
    return ordered


def pack_tac(new_stem: str, files_in_order: list[tuple[str, bytes]]) -> bytes:
    """Pack embedded campaign sub-files into a valid Falcon BMS .tac archive."""
    body = bytearray(4)  # placeholder for table_off
    entries = []
    for ext, content in files_in_order:
        fname = f"{new_stem}{ext}"
        off = len(body)
        body.extend(content)
        entries.append((fname, off, len(content)))

    table_off = len(body)
    struct.pack_into("<I", body, 0, table_off)
    body.extend(struct.pack("<I", len(entries)))
    for fname, off, sz in entries:
        fb = fname.encode("ascii")
        body.append(len(fb))
        body.extend(fb)
        body.extend(struct.pack("<II", off, sz))
    return bytes(body)


def set_null_terminated_field(buf: bytearray, offset: int, max_len: int, text: str):
    """Write a null-terminated ASCII string into a fixed-length binary buffer slot."""
    enc = text.encode("ascii")
    if len(enc) >= max_len:
        raise ValueError(f"Text too long ({len(enc)} >= {max_len}): {text!r}")
    buf[offset : offset + max_len] = enc + b"\x00" * (max_len - len(enc))


def parse_loadout_spec(spec: str) -> dict[int, tuple[int, int]]:
    """Parse 'hp:wid:cnt,hp:wid:cnt,...' into {hp: (wid, cnt)}."""
    out: dict[int, tuple[int, int]] = {}
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        parts = item.split(":")
        if len(parts) != 3:
            raise ValueError(f"Invalid loadout item {item!r}; expected hp:wid:cnt")
        hp, wid, cnt = int(parts[0]), int(parts[1]), int(parts[2])
        if not (0 <= hp < 16):
            raise ValueError(f"Hardpoint out of range (0..15): {hp}")
        out[hp] = (wid, cnt)
    return out


def validate_loadout(bms_dir: Path, aircraft_name: str, loadout: dict[int, tuple[int, int]], wcd: dict, wld: dict):
    """Validate that every (hp, wid, cnt) is legal in Falcon4_VCD.xml / Falcon4_WLD.xml."""
    vct, hps = get_aircraft_hardpoints(bms_dir, aircraft_name, wcd, wld)
    if vct is None:
        raise ValueError(f"Aircraft {aircraft_name!r} not found in Falcon4_VCD.xml")
    for hp, (wid, cnt) in loadout.items():
        if hp not in hps:
            raise ValueError(f"{aircraft_name}: Hardpoint {hp} does not exist")
        allowed = {w_id: max_c for w_id, max_c, _ in hps[hp]["weapons"]}
        if wid not in allowed:
            raise ValueError(
                f"{aircraft_name} HP {hp}: Weapon {wid} ({wcd.get(wid, '?')}) is not allowed on this station"
            )
        if cnt > allowed[wid]:
            raise ValueError(
                f"{aircraft_name} HP {hp}: Count {cnt} exceeds max {allowed[wid]} for {wcd.get(wid, wid)}"
            )


def resolve_exact_aircraft(bms_dir: Path, aircraft_name: str) -> tuple[int, int]:
    """Return (flight_ct_idx, squadron_ct_idx) for an exact aircraft name."""
    matches = find_aircraft_records(bms_dir, aircraft_name)
    exact = [m for m in matches if m["name"].lower() == aircraft_name.lower()]
    if not exact:
        names = ", ".join(m["name"] for m in matches[:10])
        raise ValueError(f"Exact aircraft {aircraft_name!r} not found. Close matches: {names or 'none'}")
    m = exact[0]
    if not m["flights"] or not m["squadrons"]:
        raise ValueError(f"Aircraft {aircraft_name!r} is missing Flight or Squadron UCD entries")
    return m["flights"][0][0], m["squadrons"][0][0]


def find_unit_headers(uni_raw: bytes, ct_by_idx: dict) -> list[tuple[int, int, int, int]]:
    """Locate (offset, ct_idx, vu_num, vu_creator) for every unit in a decompressed .uni buffer."""
    headers = []
    last_off = -100
    for off in range(0, len(uni_raw) - 40):
        if off < last_off + 70:
            continue
        t1 = struct.unpack_from("<H", uni_raw, off)[0]
        t2 = struct.unpack_from("<H", uni_raw, off + 10)[0]
        if t1 == t2 and t1 >= 100:
            ct_idx = t1 - 100
            c = ct_by_idx.get(ct_idx)
            if c and c["Class"] == "6":
                vu_num, vu_cr = struct.unpack_from("<II", uni_raw, off + 2)
                x, y = struct.unpack_from("<hh", uni_raw, off + 12)
                z = struct.unpack_from("<f", uni_raw, off + 16)[0]
                owner = uni_raw[off + 28]
                camp_id = struct.unpack_from("<H", uni_raw, off + 29)[0]
                if (
                    0 < vu_num < 1_000_000
                    and vu_cr < 10
                    and 0 <= x <= 2048
                    and 0 <= y <= 2048
                    and -120000.0 <= z <= 100.0
                    and owner <= 7
                    and camp_id > 0
                ):
                    headers.append((off, ct_idx, vu_num, vu_cr))
                    last_off = off
    return headers


def set_flight_loadout(uni: bytearray, unit_off: int, unit_end: int, pkg_vu: int, loadout: dict[int, tuple[int, int]]):
    """Write a 48-byte LoadoutStruct for a single-loadout Flight record."""
    pkg_pat = struct.pack("<II", pkg_vu, 0)
    pidx = uni.rfind(pkg_pat, max(unit_off, unit_end - 120), unit_end)
    if pidx == -1:
        raise RuntimeError(f"Package VU_ID {pkg_vu} not found in flight record at {unit_off}")
    lo_cnt_off = pidx - 7 - 48 - 1
    if uni[lo_cnt_off] != 1:
        raise RuntimeError(f"Expected num_loadouts == 1 at {lo_cnt_off}, found {uni[lo_cnt_off]}")
    wids = [0] * 16
    wcnts = [0] * 16
    for hp, (wid, cnt) in loadout.items():
        wids[hp] = wid
        wcnts[hp] = cnt
    base = lo_cnt_off + 1
    struct.pack_into("<16H", uni, base, *wids)
    struct.pack_into("<16B", uni, base + 32, *wcnts)
    return pidx, lo_cnt_off


def sync_flight_plane_stats_and_fuel(
    uni: bytearray,
    unit_off: int,
    pidx: int,
    lo_cnt_off: int,
    ac_count: int,
    fuel_lbs: int | None = None,
    alt_ft: int | None = None,
):
    """Sync FlightClass plane_stats[4] (eliminating ghost 2D slots), fuel[4], and pos_z."""
    # plane_stats[0..3] at pidx + 32: 4 = AIRCRAFT_AVAILABLE, 0 = AIRCRAFT_NOT_ASSIGNED
    stats = [4 if i < ac_count else 0 for i in range(4)]
    uni[pidx + 32 : pidx + 36] = bytes(stats)
    # 50-byte post-waypoint block ends right at lo_cnt_off:
    # +0: pos_z(f32), +4: fuel_burnt(u32), +8: fuel[4](4x u32), +24: laser[4](4x u16), ...
    post_wp = lo_cnt_off - 50
    if alt_ft is not None:
        struct.pack_into("<f", uni, post_wp, float(-alt_ft))
    if fuel_lbs is not None:
        struct.pack_into("<4I", uni, post_wp + 8, fuel_lbs, fuel_lbs, fuel_lbs, fuel_lbs)


def get_aircraft_fuel_weight(bms_dir: Path, aircraft_name: str) -> int | None:
    """Look up internal FuelWeight (lbs) for an exact VCD aircraft name."""
    import xml.etree.ElementTree as ET
    obj_dir = bms_dir / "Data" / "Terrdata" / "objects"
    for elem in ET.parse(obj_dir / "Falcon4_VCD.xml").getroot():
        if (elem.findtext("Name") or "").strip().lower() == aircraft_name.lower():
            fw = (elem.findtext("FuelWeight") or "").strip()
            if fw.isdigit():
                return int(fw)
    return None


def patch_squadron_info_in_cmp(cmp_raw: bytearray, sq_vu: int, new_sq_ct: int):
    """Update descriptionIndex (CtIdx) for a squadron VU_ID in .cmp's trailing SquadronInfo table."""
    # Search for the SquadronInfo record containing (vu_num=sq_vu, vu_creator=0) in the tail of .cmp.
    # Each SquadronInfo record is 196 bytes: x(f32), y(f32), vu_num(u32), vu_creator(u32), desc_idx(u16), camp_id(u16)...
    pat = struct.pack("<II", sq_vu, 0)
    search_start = max(0, len(cmp_raw) - 32 * 196 - 64)
    pos = search_start
    while True:
        idx = cmp_raw.find(pat, pos)
        if idx == -1 or idx + 12 > len(cmp_raw):
            break
        desc_idx, camp_id = struct.unpack_from("<HH", cmp_raw, idx + 8)
        if 0 < desc_idx < 10000 and 0 < camp_id < 10000:
            struct.pack_into("<H", cmp_raw, idx + 8, new_sq_ct)
            return
        pos = idx + 1
    raise RuntimeError(f"SquadronInfo entry for VU_ID {sq_vu} not found in .cmp")


def build_te(
    bms_dir: Path,
    template_path: Path,
    output_path: Path,
    new_name: str,
    player_aircraft: str,
    player_loadout: dict[int, tuple[int, int]],
    enemy_aircraft: str,
    enemy_loadout: dict[int, tuple[int, int]],
    enemy_grid: tuple[int, int] | None,
    enemy_alt_ft: int | None,
    briefing: str,
    skip_validate: bool = False,
):
    """Build a 1v1 carrier intercept TE directly from stock TE_BMS_06_F-18C_QRA.tac (or compatible template)."""
    ct, _, _, wcd = parse_te.load_bms_db(bms_dir)
    wld = load_wld(bms_dir, wcd)

    player_fl_ct, player_sq_ct = resolve_exact_aircraft(bms_dir, player_aircraft)
    enemy_fl_ct, enemy_sq_ct = resolve_exact_aircraft(bms_dir, enemy_aircraft)

    if not skip_validate:
        validate_loadout(bms_dir, player_aircraft, player_loadout, wcd, wld)
        validate_loadout(bms_dir, enemy_aircraft, enemy_loadout, wcd, wld)

    ordered_files = unpack_tac_ordered(template_path)
    file_map = dict(ordered_files)

    # --- Patch .cmp ---
    cmp_b = file_map[".cmp"]
    _, cmp_usize = struct.unpack_from("<II", cmp_b, 0)
    cmp_raw = bytearray(parse_te.f4_lzss_expand(cmp_b[8:], cmp_usize))

    set_null_terminated_field(cmp_raw, 372, 256, briefing)
    set_null_terminated_field(cmp_raw, 2030, 40, new_name)

    # Filter .cmp SquadronInfo table: drop stock J-20 squadron (vu=8009) if present,
    # and update vu=8010 (player) and vu=8008 (enemy) descriptionIndex + display name.
    trailer = bytes(cmp_raw[-17:])
    table_start = None
    kept_sq_infos = []
    for n_sq in range(1, 32):
        off = len(cmp_raw) - 17 - 2 - n_sq * 196
        if off > 15000 and struct.unpack_from("<H", cmp_raw, off)[0] == n_sq:
            first_vu = struct.unpack_from("<I", cmp_raw, off + 2 + 8)[0]
            if not (1000 <= first_vu < 1_000_000):
                continue
            table_start = off
            for i in range(n_sq):
                rec = bytearray(cmp_raw[off + 2 + i * 196 : off + 2 + (i + 1) * 196])
                vu = struct.unpack_from("<I", rec, 8)[0]
                if vu == 8009:
                    continue  # Drop 2nd enemy squadron (J-20) from stock TE_BMS_06_F-18C_QRA
                if vu == 8010:
                    struct.pack_into("<H", rec, 16, player_sq_ct)
                    set_null_terminated_field(rec, 27, 40, f"Carrier - {player_aircraft}")
                elif vu == 8008:
                    struct.pack_into("<H", rec, 16, enemy_sq_ct)
                kept_sq_infos.append(bytes(rec))
            break
    if table_start is None:
        raise RuntimeError("Could not locate SquadronInfo table in .cmp")

    new_cmp_raw = bytes(cmp_raw[:table_start]) + struct.pack("<H", len(kept_sq_infos)) + b"".join(kept_sq_infos) + trailer
    cmp_lzss = f4_lzss_compress_literal(new_cmp_raw)
    assert parse_te.f4_lzss_expand(cmp_lzss, len(new_cmp_raw)) == new_cmp_raw
    file_map[".cmp"] = struct.pack("<II", len(cmp_lzss), len(new_cmp_raw)) + cmp_lzss

    # --- Patch .uni ---
    uni_b = file_map[".uni"]
    _, _, uni_usize = struct.unpack_from("<IHI", uni_b, 0)
    uni_raw = parse_te.f4_lzss_expand(uni_b[10:], uni_usize)

    headers = find_unit_headers(uni_raw, ct)
    e_grid = enemy_grid if enemy_grid is not None else (125, 350)
    e_alt = enemy_alt_ft if enemy_alt_ft is not None else 28000
    csg_grid = (310, 329)

    rebuilt_units: list[bytes] = []
    for idx, (off, ct_idx, vu_num, _) in enumerate(headers):
        end = headers[idx + 1][0] if idx + 1 < len(headers) else len(uni_raw)
        if vu_num in (8009, 20008):
            continue  # Drop J-20 squadron & escort flight from stock TE_BMS_06_F-18C_QRA

        chunk = bytearray(uni_raw[off:end])

        if vu_num == 8005:
            csg_grid = struct.unpack_from("<hh", chunk, 12)

        elif vu_num == 12007:
            # Ensure enemy Package 12007 has 1 element (vu=20007) and SWEEP mission
            n_el = chunk[74]
            if n_el > 1:
                tail72 = bytes(chunk[75 + n_el * 8 :])
                chunk = bytearray(chunk[:74]) + bytes([1]) + struct.pack("<II", 20007, 0) + bytearray(tail72)
            chunk[131] = 7  # SWEEP

        elif vu_num == 20007:
            # Enemy Flight -> 1x enemy_aircraft, SWEEP, airborne heading east toward carrier
            struct.pack_into("<H", chunk, 0, enemy_fl_ct + 100)
            struct.pack_into("<H", chunk, 10, enemy_fl_ct + 100)
            struct.pack_into("<hh", chunk, 12, e_grid[0], e_grid[1])
            struct.pack_into("<f", chunk, 16, float(-e_alt))
            struct.pack_into("<I", chunk, 35, 1)  # 1-ship roster

            pkg_pat = struct.pack("<II", 12007, 0)
            pidx = chunk.rfind(pkg_pat, max(0, len(chunk) - 120))
            assert pidx != -1
            # Normalize to single 48-byte loadout if template had multiple loadouts
            for k in (1, 2, 3, 4):
                cand = pidx - 7 - 48 * k - 1
                if cand >= 74 and chunk[cand] == k:
                    if k > 1:
                        chunk = bytearray(chunk[:cand]) + bytes([1]) + bytearray(48) + bytearray(chunk[pidx - 7 :])
                        pidx = cand + 1 + 48 + 7
                    break
            chunk[pidx - 7] = 7  # mission = SWEEP
            chunk[pidx - 6] = 7  # old_mission = SWEEP
            chunk[pidx - 5] = 2  # last_dir = Eastbound toward carrier
            pidx, lo_off = set_flight_loadout(chunk, 0, len(chunk), 12007, enemy_loadout)
            sync_flight_plane_stats_and_fuel(
                chunk, 0, pidx, lo_off, 1,
                fuel_lbs=get_aircraft_fuel_weight(bms_dir, enemy_aircraft),
                alt_ft=e_alt,
            )
            if struct.unpack_from("<H", chunk, 72)[0] >= 7:
                struct.pack_into("<H", chunk, 66, 5)  # cur_wp = 5 (direct toward carrier)

        elif vu_num == 8008:
            struct.pack_into("<H", chunk, 0, enemy_sq_ct + 100)
            struct.pack_into("<H", chunk, 10, enemy_sq_ct + 100)

        elif vu_num == 20009:
            # Player Flight -> 1x player_aircraft on CVN-71 deck, exact 1-ship plane_stats
            struct.pack_into("<H", chunk, 0, player_fl_ct + 100)
            struct.pack_into("<H", chunk, 10, player_fl_ct + 100)
            struct.pack_into("<I", chunk, 35, 1)  # 1-ship roster

            pkg_pat = struct.pack("<II", 12008, 0)
            pidx = chunk.rfind(pkg_pat, max(0, len(chunk) - 120))
            assert pidx != -1
            for k in (1, 2, 3, 4):
                cand = pidx - 7 - 48 * k - 1
                if cand >= 74 and chunk[cand] == k:
                    if k > 1:
                        chunk = bytearray(chunk[:cand]) + bytes([1]) + bytearray(48) + bytearray(chunk[pidx - 7 :])
                        pidx = cand + 1 + 48 + 7
                    break
            pidx, lo_off = set_flight_loadout(chunk, 0, len(chunk), 12008, player_loadout)
            sync_flight_plane_stats_and_fuel(
                chunk, 0, pidx, lo_off, 1,
                fuel_lbs=get_aircraft_fuel_weight(bms_dir, player_aircraft),
                alt_ft=0,
            )

        elif vu_num == 8010:
            struct.pack_into("<H", chunk, 0, player_sq_ct + 100)
            struct.pack_into("<H", chunk, 10, player_sq_ct + 100)

        rebuilt_units.append(bytes(chunk))

    new_uni_raw = b"".join(rebuilt_units)
    uni_lzss = f4_lzss_compress_literal(new_uni_raw)
    assert parse_te.f4_lzss_expand(uni_lzss, len(new_uni_raw)) == new_uni_raw
    file_map[".uni"] = struct.pack("<IHI", len(uni_lzss), len(rebuilt_units), len(new_uni_raw)) + uni_lzss

    # --- Pack & write .tac ---
    new_ordered = [(ext, file_map[ext]) for ext, _ in ordered_files]
    tac_bytes = pack_tac(new_name, new_ordered)
    output_path.write_bytes(tac_bytes)

    dist_nm = math.hypot(e_grid[0] - csg_grid[0], e_grid[1] - csg_grid[1]) * KM_TO_NM
    print(f"Wrote {output_path} ({len(tac_bytes):,} bytes) | Carrier {csg_grid} -> Enemy {e_grid} = {dist_nm:.1f} NM\n")

    # Verify round-trip with parse_te.py
    result = parse_te.parse_tac(output_path, bms_dir)
    parse_te.print_report(result)


def main():
    ap = argparse.ArgumentParser(description="Build a Falcon BMS 4.38 KTO carrier 1v1 intercept .tac file.")
    ap.add_argument("--name", required=True, help="TE name (without .tac extension, max 39 ASCII chars)")
    ap.add_argument("--bms-dir", default=parse_te.DEFAULT_BMS_DIR, help="Falcon BMS 4.38 install directory")
    ap.add_argument("--template", default="TE_BMS_06_F-18C_QRA.tac", help="Stock template .tac filename or path")
    ap.add_argument("--output", help="Optional custom output path (defaults to Data\\Campaign\\<name>.tac)")
    ap.add_argument("--player-aircraft", default="F/A-18E", help="Exact VCD name for player aircraft (default: F/A-18E)")
    ap.add_argument("--player-loadout", help="Player loadout 'hp:wid:cnt,...' (default: 10x AIM-120C, 4x AIM-9X, 480gal)")
    ap.add_argument("--enemy-aircraft", default="J-16", help="Exact VCD name for enemy aircraft (default: J-16)")
    ap.add_argument("--enemy-loadout", help="Enemy loadout 'hp:wid:cnt,...' (default: 4x PL-12, 2x PL-15, 2x PL-10E)")
    ap.add_argument("--enemy-grid", help="Enemy starting grid 'x,y' (default: 125,350 = ~100.5 NM WNW of CVN-71)")
    ap.add_argument("--enemy-alt", type=int, help="Enemy starting altitude in feet (default: template 28000)")
    ap.add_argument("--briefing", help="Custom mission briefing text")
    ap.add_argument("--skip-validate", action="store_true", help="Skip WLD hardpoint validation")
    args = ap.parse_args()

    bms_dir = Path(args.bms_dir)
    template_path = Path(args.template)
    if not template_path.exists():
        template_path = bms_dir / "Data" / "Campaign" / args.template
    if not template_path.exists():
        sys.exit(f"Error: template .tac not found: {args.template}")

    output_path = Path(args.output) if args.output else (bms_dir / "Data" / "Campaign" / f"{args.name}.tac")

    player_loadout = parse_loadout_spec(args.player_loadout) if args.player_loadout else DEFAULT_PLAYER_LOADOUT
    enemy_loadout = parse_loadout_spec(args.enemy_loadout) if args.enemy_loadout else DEFAULT_ENEMY_LOADOUT

    enemy_grid = None
    if args.enemy_grid:
        gx, gy = args.enemy_grid.split(",")
        enemy_grid = (int(gx.strip()), int(gy.strip()))

    briefing = args.briefing or (
        f"Launch your {args.player_aircraft} from USS Theodore Roosevelt "
        f"and intercept a lone {args.enemy_aircraft} 100 NM WNW."
    )

    build_te(
        bms_dir=bms_dir,
        template_path=template_path,
        output_path=output_path,
        new_name=args.name,
        player_aircraft=args.player_aircraft,
        player_loadout=player_loadout,
        enemy_aircraft=args.enemy_aircraft,
        enemy_loadout=enemy_loadout,
        enemy_grid=enemy_grid,
        enemy_alt_ft=args.enemy_alt,
        briefing=briefing,
        skip_validate=args.skip_validate,
    )


if __name__ == "__main__":
    main()
