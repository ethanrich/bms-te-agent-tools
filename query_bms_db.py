#!/usr/bin/env python3
"""
Falcon BMS 4.38 Object Database & KTO Environment Query Tool

Looks up:
  - Aircraft CtIdx values (VCD, Flight UCD, Squadron UCD), NCTR, FuelWeight,
    and exact legal pylon/hardpoint weapon lists (Falcon4_VCD/WLD/WCD.xml)
  - Weapon IDs by name (Falcon4_WCD.xml)
  - Callsign IDs by name (Data\\Campaign\\Strings.txt, cs_id = id - 2000)
  - KTO terrain elevation at any grid (x, y) or top mountain zones (TERRAIN_POLAK.BIL)
  - Verified KTO static airbase VU_IDs, grid positions, and team owners (Te_New_Nt.tac)

Usage:
    python query_bms_db.py --aircraft "F/A-18E"
    python query_bms_db.py --aircraft "J-16" --all-weapons
    python query_bms_db.py --weapon "AIM-120"
    python query_bms_db.py --callsign "Viper"
    python query_bms_db.py --terrain 520,750
    python query_bms_db.py --find-mountains
    python query_bms_db.py --airbases
"""

import argparse
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import parse_te
from parse_te import DEFAULT_BMS_DIR, load_bms_db


def load_wld(bms_dir: Path, wcd_by_idx: dict[int, str]) -> dict[int, tuple[str, list[tuple[int, int, str]]]]:
    """Load Falcon4_WLD.xml mapping WLD Num -> (Name, [(wid, max_count, weapon_name), ...])."""
    obj_dir = bms_dir / "Data" / "Terrdata" / "objects"
    wld_by_idx: dict[int, tuple[str, list[tuple[int, int, str]]]] = {}
    for elem in ET.parse(obj_dir / "Falcon4_WLD.xml").getroot():
        idx = int(elem.attrib["Num"])
        name = (elem.findtext("Name") or "").strip()
        wpns = []
        for i in range(64):
            wid_t = elem.findtext(f"WpnIdx_{i}")
            if wid_t is None:
                break
            wid = int(wid_t.strip() or "0")
            wcnt = int((elem.findtext(f"WpnCount_{i}") or "0").strip() or "0")
            if wid > 0:
                wpns.append((wid, wcnt, wcd_by_idx.get(wid, f"W#{wid}")))
        wld_by_idx[idx] = (name, wpns)
    return wld_by_idx


def get_aircraft_hardpoints(bms_dir: Path, aircraft_name: str, wcd_by_idx: dict[int, str], wld_by_idx: dict):
    """Return a dict of hardpoint index -> allowed weapons {(wid, max_cnt, name)} for an exact VCD Name."""
    obj_dir = bms_dir / "Data" / "Terrdata" / "objects"
    for elem in ET.parse(obj_dir / "Falcon4_VCD.xml").getroot():
        if (elem.findtext("Name") or "").strip().lower() == aircraft_name.lower():
            hps = {}
            for i in range(16):
                wid = int((elem.findtext(f"WpnOrHpIdx_{i}") or "0").strip() or "0")
                wcnt = int((elem.findtext(f"WpnCount_{i}") or "0").strip() or "0")
                if wid == 0 and wcnt == 0:
                    continue
                if wcnt == 255:
                    wname, wlist = wld_by_idx.get(wid, ("?", []))
                    hps[i] = {"type": "wld", "wld_id": wid, "wld_name": wname, "weapons": wlist}
                else:
                    hps[i] = {
                        "type": "fixed",
                        "weapons": [(wid, wcnt, wcd_by_idx.get(wid, f"W#{wid}"))],
                    }
            return int((elem.findtext("CtIdx") or "0").strip()), hps
    return None, {}


def find_aircraft_records(bms_dir: Path, query: str):
    """Find matching aircraft in VCD along with their Flight and Squadron UCD CtIdx values."""
    ct, ucd, _, wcd = load_bms_db(bms_dir)
    wld = load_wld(bms_dir, wcd)
    obj_dir = bms_dir / "Data" / "Terrdata" / "objects"

    matches = []
    for elem in ET.parse(obj_dir / "Falcon4_VCD.xml").getroot():
        name = (elem.findtext("Name") or "").strip()
        if query.lower() in name.lower():
            vct = int((elem.findtext("CtIdx") or "0").strip() or "0")
            nctr = (elem.findtext("NCTR") or "").strip()
            flights = []
            sqns = []
            for u_ct, u in ucd.items():
                if int(u.get("VehicleCtIdx_0", "0") or "0") == vct:
                    c = ct.get(u_ct, {})
                    if c.get("Domain") == "2" and c.get("Type") == "1":
                        flights.append((u_ct, u.get("Name", "")))
                    elif c.get("Domain") == "2" and c.get("Type") == "3":
                        sqns.append((u_ct, u.get("Name", "")))
            if not flights and not sqns:
                continue
            _, hps = get_aircraft_hardpoints(bms_dir, name, wcd, wld)
            matches.append({
                "name": name,
                "vcd_ct": vct,
                "nctr": nctr,
                "fuel_weight": (elem.findtext("FuelWeight") or "").strip(),
                "empty_weight": (elem.findtext("EmptyWeight") or "").strip(),
                "max_weight": (elem.findtext("MaxWeight") or "").strip(),
                "flights": flights,
                "squadrons": sqns,
                "hardpoints": hps,
            })
    return matches


def get_kto_elevation_ft(bms_dir: Path, gx: int, gy: int) -> int:
    """Read exact KTO terrain elevation in feet at grid (gx, gy) from TERRAIN_POLAK.BIL."""
    bil_path = bms_dir / "Data" / "Terrdata" / "korea" / "terrain" / "TERRAIN_POLAK.BIL"
    with bil_path.open("rb") as f:
        row = 1023 - gy
        f.seek((row * 1024 + gx) * 2)
        return struct.unpack("<h", f.read(2))[0]


def find_kto_mountains(bms_dir: Path, top_n: int = 10) -> list[tuple[float, int, int, int, int]]:
    """Scan KTO TERRAIN_POLAK.BIL for the highest-relief 70x30 km mountain corridors."""
    bil = (bms_dir / "Data" / "Terrdata" / "korea" / "terrain" / "TERRAIN_POLAK.BIL").read_bytes()
    def elev(gx, gy):
        return struct.unpack_from("<h", bil, ((1023 - gy) * 1024 + gx) * 2)[0]

    best = []
    for gy in range(200, 880, 20):
        for gx in range(380, 720, 20):
            samples = [elev(x, y) for y in range(gy - 15, gy + 16, 3) for x in range(gx - 35, gx + 36, 5)]
            mn, mx, avg = min(samples), max(samples), sum(samples) / len(samples)
            if mn > 50 and avg > 500:
                best.append((avg, mx, mn, gx, gy))
    best.sort(reverse=True)
    return best[:top_n]


def query_callsigns(bms_dir: Path, query: str) -> list[tuple[int, str]]:
    """Search Data\\Campaign\\Strings.txt callsign table (IDs 2000..2299 -> cs_id = id - 2000)."""
    stxt = (bms_dir / "Data" / "Campaign" / "Strings.txt").read_text(errors="replace").splitlines()
    hits = []
    for ln in stxt:
        parts = ln.split("\t", 1)
        if len(parts) == 2 and parts[0].strip().isdigit():
            sid = int(parts[0].strip())
            if 2000 <= sid <= 2299:
                name = parts[1].strip()
                if query.lower() in name.lower():
                    hits.append((sid - 2000, name))
    return hits


def query_kto_airbases(bms_dir: Path) -> list[tuple[int, int, int, int, int, str]]:
    """Read all KTO airbase objectives from Te_New_Nt.tac .obj + CampObjData.XML names."""
    ct, _, _, _ = load_bms_db(bms_dir)
    camp_names: dict[int, str] = {}
    camp_xml = bms_dir / "Data" / "Campaign" / "CampObjData.XML"
    if camp_xml.exists():
        for co in ET.parse(camp_xml).getroot().iter("CampObj"):
            cid_s = co.attrib.get("CampId") or co.findtext("CampId")
            nm = co.findtext("CampName")
            if cid_s and nm:
                camp_names[int(cid_s)] = nm.strip()

    files = parse_te.unpack_tac(bms_dir / "Data" / "Campaign" / "Te_New_Nt.tac")
    _, usize, _ = struct.unpack_from("<HII", files[".obj"], 0)
    raw = parse_te.f4_lzss_expand(files[".obj"][10:], usize)
    results = []
    pos = 0
    while pos < len(raw) - 35:
        t1 = struct.unpack_from("<H", raw, pos)[0]
        t2 = struct.unpack_from("<H", raw, pos + 10)[0]
        if t1 == t2 and t1 >= 100:
            c = ct.get(t1 - 100)
            if c and c["Class"] == "4" and c["Type"] == "1":
                vu, cr = struct.unpack_from("<II", raw, pos + 2)
                x, y = struct.unpack_from("<hh", raw, pos + 12)
                owner = raw[pos + 28]
                cid = struct.unpack_from("<H", raw, pos + 29)[0]
                if 0 < vu < 10000 and cr == 0 and 0 <= x <= 1024 and 0 <= y <= 1024:
                    results.append((vu, x, y, owner, cid, camp_names.get(cid, f"Airbase#{cid}")))
                    pos += 50
                    continue
        pos += 1
    return sorted(results, key=lambda r: (r[3], r[5]))


def query_carrier_taskforces(bms_dir: Path) -> list[dict]:
    """List all Carrier / LHD / Amphib TaskForces from Falcon4_CT/UCD/VCD.xml with exact rosters."""
    ct, ucd_by_ct, vcd_by_ct, _ = load_bms_db(bms_dir)
    results = []
    for ct_idx, c in sorted(ct.items()):
        if c["Domain"] == "4" and c["Class"] == "6" and c["Type"] == "1":
            u = ucd_by_ct.get(ct_idx)
            if not u:
                continue
            ships = []
            roster = 0
            for slot in range(16):
                vct = int(u.get(f"VehicleCtIdx_{slot}", "0") or "0")
                if not vct:
                    continue
                ne = int(u.get(f"NumElements_{slot}", "1") or "1")
                vnm = vcd_by_ct.get(vct, {}).get("Name", f"CT#{vct}")
                el_nm = f"{u.get(f'ElementNamePrefix_{slot}', '')} {u.get(f'ElementName_{slot}', '')}".strip() or vnm
                ships.append((ne, el_nm, vnm))
                roster |= (ne << (slot * 2))
            if ships and any(k in (ships[0][1] + " " + ships[0][2]) for k in ("CVN", "LHA", "LHD", "CV-", "Kuznetsov", "Liaoning", "Shandong", "Fujian", "Carrier")):
                results.append({
                    "ct_idx": ct_idx,
                    "et": ct_idx + 100,
                    "ucd_name": u.get("Name", ""),
                    "roster": roster,
                    "ship_count": sum(s[0] for s in ships),
                    "flagship": ships[0][1],
                    "ships": ships,
                })
    return results


def query_tankers(bms_dir: Path) -> list[dict]:
    """Scan Data\\Sim\\Acdata\\*.txtpb for aerial refueling tankers and their boom/drogue capabilities."""
    ac_dir = bms_dir / "Data" / "Sim" / "Acdata"
    results = []
    if not ac_dir.exists():
        return results
    for p in sorted(ac_dir.glob("*.txtpb")):
        txt = p.read_text(errors="replace")
        if "tanker_refuel_service:" not in txt:
            continue
        def grab(key: str, default: str = "") -> str:
            for ln in txt.splitlines():
                s = ln.strip()
                if s.startswith(key + ":"):
                    return s.split(":", 1)[1].strip()
            return default
        service = grab("tanker_refuel_service")
        if not service or service == "REFUEL_NONE":
            continue
        results.append({
            "name": p.stem,
            "service": service,
            "tacan_type": grab("tacan_type", "NONE"),
            "num_booms": grab("num_booms", "0"),
            "num_drogues": grab("num_drogues", "0"),
            "refuel_speed_kts": grab("refuel_speed_kts", "?"),
            "refuel_alt_ft": grab("refuel_altitude_ft", "?"),
        })
    return results


def query_coastal_airbases(
    bms_dir: Path,
    team: int | None = None,
    distance_nm: float = 80.0,
) -> list[dict]:
    """Find KTO coastal airbases with verified 0 ft open ocean at `distance_nm` offshore."""
    km_to_nm = 1.0 / 1.852
    dist_km = int(round(distance_nm / km_to_nm))
    bil = (bms_dir / "Data" / "Terrdata" / "korea" / "terrain" / "TERRAIN_POLAK.BIL").read_bytes()

    def elev(gx: int, gy: int) -> int:
        return struct.unpack_from("<h", bil, ((1023 - gy) * 1024 + gx) * 2)[0]

    results = []
    for vu, gx, gy, owner, cid, nm in query_kto_airbases(bms_dir):
        if team is not None and owner != team:
            continue
        for side, step in (("EAST", 1), ("WEST", -1)):
            coast_x = None
            for d in range(1, 25):
                cx = gx + d * step
                if 10 <= cx <= 1013 and all(elev(cx + k * step, gy) == 0 for k in range(10)):
                    coast_x = cx
                    break
            if coast_x is None:
                continue
            csg_x = coast_x + dist_km * step
            if not (25 <= csg_x <= 998 and 35 <= gy <= 988):
                continue
            box_max = max(
                elev(x, y)
                for x in range(csg_x - 20, csg_x + 21, 2)
                for y in range(gy - 25, gy + 26, 2)
            )
            route_max = max(elev(x, gy) for x in range(min(coast_x, csg_x), max(coast_x, csg_x) + 1))
            if box_max == 0:
                results.append({
                    "side": side,
                    "vu": vu,
                    "cid": cid,
                    "team": owner,
                    "name": nm,
                    "grid": (gx, gy),
                    "elev_ft": elev(gx, gy),
                    "coast_grid": (coast_x, gy),
                    "coast_dist_km": abs(coast_x - gx),
                    "csg_grid": (csg_x, gy),
                    "dist_coast_nm": abs(csg_x - coast_x) * km_to_nm,
                    "dist_base_nm": abs(csg_x - gx) * km_to_nm,
                    "box_max_ft": box_max,
                    "route_max_ft": route_max,
                })
    return sorted(results, key=lambda r: (r["team"], r["side"], r["coast_dist_km"]))


def main():
    ap = argparse.ArgumentParser(description="Query Falcon BMS 4.38 XML databases, KTO terrain, carriers, tankers, callsigns, and airbases.")
    ap.add_argument("--aircraft", help="Substring search for aircraft name (e.g. 'F/A-18E', 'J-16')")
    ap.add_argument("--weapon", help="Substring search for weapon name (e.g. 'AIM-120', 'PL-15')")
    ap.add_argument("--callsign", help="Substring search for BMS callsign ID (e.g. 'Viper', 'Hornet')")
    ap.add_argument("--terrain", help="Query KTO terrain elevation in ft at 'x,y' (and 20km radius stats)")
    ap.add_argument("--find-mountains", action="store_true", help="List top KTO mountain corridors from TERRAIN_POLAK.BIL")
    ap.add_argument("--airbases", action="store_true", help="List all 80 KTO static airbases (VU_ID, grid, team owner)")
    ap.add_argument("--coastal-airbases", action="store_true", help="Find coastal airbases with verified 0 ft open sea offshore")
    ap.add_argument("--team", type=int, default=None, help="Optional Team ID filter for --coastal-airbases (e.g. 6 = DPRK)")
    ap.add_argument("--distance-nm", type=float, default=80.0, help="Offshore CSG distance in NM for --coastal-airbases (default 80)")
    ap.add_argument("--carriers", action="store_true", help="List all Carrier / LHD Naval TaskForces (CtIdx, roster, ships)")
    ap.add_argument("--tankers", action="store_true", help="List all aerial refueling tankers (boom/drogue, TACAN, speed/alt)")
    ap.add_argument("--all-weapons", action="store_true", help="Show all weapons per pylon (default filters to A/A, tanks, pods)")
    ap.add_argument("--bms-dir", default=DEFAULT_BMS_DIR, help=f"Falcon BMS install directory (default: {DEFAULT_BMS_DIR})")
    args = ap.parse_args()

    bms_dir = Path(args.bms_dir)
    if not any([
        args.aircraft, args.weapon, args.callsign, args.terrain,
        args.find_mountains, args.airbases, args.coastal_airbases,
        args.carriers, args.tankers,
    ]):
        ap.error("Specify at least one query flag (--aircraft, --weapon, --callsign, --terrain, --find-mountains, --airbases, --coastal-airbases, --carriers, --tankers)")

    if args.weapon:
        _, _, _, wcd = load_bms_db(bms_dir)
        print(f"=== Weapons matching {args.weapon!r} ===")
        for wid, wname in sorted(wcd.items()):
            if args.weapon.lower() in wname.lower():
                print(f"  W#{wid:4d} : {wname}")

    if args.callsign:
        print(f"=== Callsigns matching {args.callsign!r} (Strings.txt = 2000 + cs_id) ===")
        for cs_id, nm in query_callsigns(bms_dir, args.callsign):
            print(f"  cs_id={cs_id:3d} : {nm}")

    if args.terrain:
        gx, gy = (int(v.strip()) for v in args.terrain.split(","))
        center_el = get_kto_elevation_ft(bms_dir, gx, gy)
        bil = (bms_dir / "Data" / "Terrdata" / "korea" / "terrain" / "TERRAIN_POLAK.BIL").read_bytes()
        box = [
            struct.unpack_from("<h", bil, ((1023 - y) * 1024 + x) * 2)[0]
            for y in range(max(0, gy - 10), min(1024, gy + 11))
            for x in range(max(0, gx - 10), min(1024, gx + 11))
        ]
        print(f"=== KTO Terrain at ({gx}, {gy}) ===")
        print(f"  Point elevation : {center_el:,} ft MSL")
        print(f"  20x20 km box    : min={min(box):,} ft | avg={sum(box)/len(box):,.0f} ft | max={max(box):,} ft")

    if args.find_mountains:
        print("=== Top KTO Mountain Corridors (70x30 km, TERRAIN_POLAK.BIL) ===")
        for avg, mx, mn, gx, gy in find_kto_mountains(bms_dir):
            print(f"  center=({gx:3d}, {gy:3d})  avg={avg:5.0f} ft  max={mx:5,d} ft  min={mn:5,d} ft")

    if args.airbases:
        print("=== Verified KTO Static Airbases (Te_New_Nt.tac + CampObjData.XML) ===")
        for ab_vu, x, y, owner, cid, ab_nm in query_kto_airbases(bms_dir):
            print(f"  vu={ab_vu:4d}  grid=({x:3d},{y:3d})  team={owner}  cid={cid:4d}  {ab_nm}")

    if args.coastal_airbases:
        print(f"=== Coastal KTO Airbases with Verified 0 ft Open Sea at {args.distance_nm:.0f} NM Offshore ===")
        for r in query_coastal_airbases(bms_dir, team=args.team, distance_nm=args.distance_nm):
            print(
                f"  [{r['side']:4s} T{r['team']}] vu={r['vu']:4d} cid={r['cid']:4d} grid={str(r['grid']):9s} "
                f"el={r['elev_ft']:3d}ft | coast={str(r['coast_grid']):9s} ({r['coast_dist_km']:2d}km) | "
                f"CSG={str(r['csg_grid']):9s} ({r['dist_coast_nm']:.1f}NM coast / {r['dist_base_nm']:.1f}NM base, "
                f"route_max={r['route_max_ft']}ft) | {r['name']}"
            )

    if args.carriers:
        print("=== Carrier / LHD Naval TaskForces (Falcon4_CT/UCD/VCD.xml) ===")
        for tf in query_carrier_taskforces(bms_dir):
            print(
                f"  CtIdx={tf['ct_idx']:4d} (et={tf['et']:4d}) | {tf['ucd_name']:10s} | "
                f"ships={tf['ship_count']:2d} | roster={tf['roster']:#010x} | {tf['flagship']}"
            )

    if args.tankers:
        print("=== Aerial Refueling Tankers (Data\\Sim\\Acdata\\*.txtpb) ===")
        for tk in query_tankers(bms_dir):
            print(
                f"  {tk['name']:14s} | service={tk['service']:13s} | booms={tk['num_booms']} drogues={tk['num_drogues']} | "
                f"TACAN={tk['tacan_type']:12s} | {tk['refuel_speed_kts']} kts @ {tk['refuel_alt_ft']} ft"
            )

    if args.aircraft:
        matches = find_aircraft_records(bms_dir, args.aircraft)
        if not matches:
            print(f"No aircraft flights/squadrons found matching {args.aircraft!r}")
            return
        aa_filters = ("AIM-", "PL-", "AA-", "R-", "Tank", "ATFLIR", "Pod", "ECM", "Sorb", "M61", "GSH", "Gun", "Cannon")
        for m in matches:
            print(f"\n=== {m['name']} (VCD CtIdx={m['vcd_ct']}, NCTR={m['nctr']}, Fuel={m['fuel_weight']} lbs, Empty={m['empty_weight']} lbs) ===")
            fl_str = ", ".join(f"CtIdx={c} (et={c+100}, {n})" for c, n in m["flights"])
            sq_str = ", ".join(f"CtIdx={c} (et={c+100}, {n})" for c, n in m["squadrons"])
            print(f"  Flight UCD   : {fl_str or 'None'}")
            print(f"  Squadron UCD : {sq_str or 'None'}")
            print("  Hardpoints:")
            for hp, info in sorted(m["hardpoints"].items()):
                if info["type"] == "fixed":
                    wid, wcnt, wn = info["weapons"][0]
                    print(f"    HP {hp:2d} [fixed] : {wid}:{wn} (x{wcnt})")
                else:
                    wpns = info["weapons"]
                    if not args.all_weapons:
                        wpns = [w for w in wpns if any(k in w[2] for k in aa_filters)]
                    w_str = ", ".join(f"{wid}:{wn}(x{wcnt})" for wid, wcnt, wn in wpns)
                    print(f"    HP {hp:2d} [WLD#{info['wld_id']:3d} {info['wld_name']}] : {w_str}")


if __name__ == "__main__":
    main()
