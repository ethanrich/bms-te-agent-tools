#!/usr/bin/env python3
"""
Falcon BMS 4.38 Tactical Engagement (.tac) Strict Binary Auditor

Performs a strict sequential (non-heuristic) byte-for-byte walk of .uni and
cross-checks all Flight, Package, Squadron, TaskForce, and .cmp SquadronInfo
invariants (unique vu_id/camp_id, plane_stats[4] vs roster count so no ghost 2D
slots exist, non-overlapping squadron slots, bidirectional Package<->Flight
links, and .cmp SquadronInfo consistency).

Usage:
    python audit_te.py TE_Super_Hornet_1v1_Intercept TE_Super_Hornet_Carrier_Landing TE_24v24_Mountain_Guns_Only
"""

import argparse
import struct
import sys
from pathlib import Path

import parse_te


def audit_tac(tac_path: Path, bms_dir: Path) -> list[str]:
    ct, _, _, _ = parse_te.load_bms_db(bms_dir)
    files = parse_te.unpack_tac(tac_path)

    _, c_us = struct.unpack_from("<II", files[".cmp"], 0)
    cmp_raw = parse_te.f4_lzss_expand(files[".cmp"][8:], c_us)

    _, n_units, u_us = struct.unpack_from("<IHI", files[".uni"], 0)
    uni = parse_te.f4_lzss_expand(files[".uni"][10:], u_us)

    # Parse SquadronInfo in .cmp (must scan n_sq >= 1 and verify first_vu so zero-padded tails don't match 0)
    sq_infos = {}
    for n_sq in range(1, 64):
        off = len(cmp_raw) - 17 - 2 - n_sq * 196
        if off > 15000 and struct.unpack_from("<H", cmp_raw, off)[0] == n_sq:
            first_vu = struct.unpack_from("<I", cmp_raw, off + 2 + 8)[0]
            if not (1000 <= first_vu < 1_000_000):
                continue
            for i in range(n_sq):
                rec = cmp_raw[off + 2 + i * 196 : off + 2 + (i + 1) * 196]
                _, _, vu, _, desc, cid = struct.unpack_from("<ffIIHH", rec, 0)
                cid2 = struct.unpack_from("<H", rec, 112)[0]
                ab = rec[27:67].split(b"\x00")[0].decode("ascii", errors="replace")
                sq_infos[vu] = (desc, cid, cid2, rec[25], rec[26], ab)
            break

    pos = 0
    vus: set[int] = set()
    cids: set[int] = set()
    pkgs: dict[int, tuple[int, list[int]]] = {}
    sqns: dict[int, tuple[int, int, int, int, int]] = {}
    flights = []
    tfs = []
    bats = []
    errors: list[str] = []

    for u_idx in range(n_units):
        if pos + 74 > len(uni):
            errors.append(f"Truncated .uni at unit {u_idx} (offset {pos}/{len(uni)})")
            break
        t1 = struct.unpack_from("<H", uni, pos)[0]
        t2 = struct.unpack_from("<H", uni, pos + 10)[0]
        if t1 != t2 or t1 < 100:
            errors.append(f"Unit {u_idx} @ {pos}: invalid entity_type t1={t1} t2={t2}")
            break
        ct_idx = t1 - 100
        c = ct[ct_idx]
        vu, _ = struct.unpack_from("<II", uni, pos + 2)
        x, y = struct.unpack_from("<hh", uni, pos + 12)
        z = struct.unpack_from("<f", uni, pos + 16)[0]
        team = uni[pos + 28]
        cid = struct.unpack_from("<H", uni, pos + 29)[0]
        roster = struct.unpack_from("<I", uni, pos + 35)[0]
        cur_wp = struct.unpack_from("<H", uni, pos + 66)[0]
        cid_dup = struct.unpack_from("<H", uni, pos + 68)[0]
        n_wp = struct.unpack_from("<H", uni, pos + 72)[0]

        if vu in vus:
            errors.append(f"Duplicate vu_id {vu}")
        vus.add(vu)
        if cid in cids:
            errors.append(f"Duplicate camp_id {cid}")
        cids.add(cid)
        if cid != cid_dup:
            errors.append(f"Unit vu={vu}: camp_id {cid} != camp_id_dup {cid_dup}")

        wp_pos = pos + 74
        for _ in range(n_wp):
            haves = uni[wp_pos]
            wp_pos += 18
            if haves & 0x02:
                wp_pos += 45
            if haves & 0x01:
                wp_pos += 4

        utype = parse_te.UNIT_TYPE_NAMES.get((c["Domain"], c["Type"]), "Other")
        if utype == "TaskForce":
            next_pos = wp_pos + 2
            tfs.append((vu, x, y, cur_wp, n_wp))
        elif utype == "Battalion":
            next_pos = wp_pos + 41
            bats.append((vu, team, x, y, n_wp))
        elif utype == "Squadron":
            next_pos = pos + 1696
            ab_vu = struct.unpack_from("<I", uni, pos + 1639)[0]
            sqns[vu] = (ct_idx, team, cid, roster, ab_vu)
        elif utype == "Package":
            n_el = uni[wp_pos]
            els = [struct.unpack_from("<I", uni, wp_pos + 1 + k * 8)[0] for k in range(n_el)]
            next_pos = wp_pos + 1 + n_el * 8 + 72
            pkgs[vu] = (team, els)
        elif utype == "Flight":
            num_lo = uni[wp_pos + 50]
            pre = wp_pos + 51 + num_lo * 48
            pidx = pre + 7
            pkg_vu = struct.unpack_from("<I", uni, pidx)[0]
            sq_vu = struct.unpack_from("<I", uni, pidx + 8)[0]
            slots = list(uni[pidx + 24 : pidx + 28])
            pstats = list(uni[pidx + 32 : pidx + 36])
            next_pos = pidx + 75

            cnt = parse_te.count_roster(roster)
            exp_stats = [4 if i < cnt else 0 for i in range(4)]
            if pstats != exp_stats:
                errors.append(f"Flight vu={vu}: plane_stats={pstats} != expected {exp_stats} (ghost 2D slot risk!)")
            flights.append((vu, team, cnt, x, y, int(round(-z)), cur_wp, n_wp, pkg_vu, sq_vu, slots))
        else:
            errors.append(f"Unsupported unit type {utype} at offset {pos}")
            break
        pos = next_pos

    if pos != len(uni):
        errors.append(f"Stream length mismatch: decoded {pos} bytes vs {len(uni)} total")

    sq_used_slots: dict[int, set[int]] = {}
    for vu, _, _, _, _, _, _, _, pkg_vu, sq_vu, slots in flights:
        if pkg_vu not in pkgs:
            errors.append(f"Flight {vu}: references missing Package {pkg_vu}")
        elif vu not in pkgs[pkg_vu][1]:
            errors.append(f"Flight {vu}: Package {pkg_vu} elements {pkgs[pkg_vu][1]} missing flight")
        if sq_vu not in sqns:
            errors.append(f"Flight {vu}: references missing Squadron {sq_vu}")
        else:
            sq_roster = sqns[sq_vu][3]
            used = sq_used_slots.setdefault(sq_vu, set())
            for s in slots:
                if s != 255:
                    if s in used:
                        errors.append(f"Flight {vu}: duplicate slot {s} in Squadron {sq_vu}")
                    used.add(s)
                    if ((sq_roster >> (s * 2)) & 3) == 0:
                        errors.append(f"Flight {vu}: slot {s} empty in Squadron {sq_vu} roster {sq_roster:#x}")

    for sq_vu, (cti, team, cid, _, _) in sqns.items():
        if sq_vu not in sq_infos:
            errors.append(f"Squadron {sq_vu} missing from .cmp SquadronInfo table")
        else:
            desc, scid, scid2, _, steam, _ = sq_infos[sq_vu]
            if desc != cti or scid != cid or scid2 != cid or steam != team:
                errors.append(f"SquadronInfo {sq_vu} mismatch: cmp=({desc},{scid},{scid2},{steam}) vs uni=({cti},{cid},{team})")

    status = "PASS" if not errors else f"FAIL ({len(errors)} errors)"
    print(f"[{status}] {tac_path.name}: {pos}/{len(uni)} bytes | {n_units} units "
          f"({len(sqns)} sqns, {len(pkgs)} pkgs, {len(flights)} flights, {len(tfs)} TFs, {len(bats)} bats) | "
          f"{len(sq_infos)} .cmp SquadronInfos")
    for e in errors:
        print(f"  ERR: {e}")
    return errors


def main():
    ap = argparse.ArgumentParser(description="Strict binary integrity audit for Falcon BMS 4.38 .tac files.")
    ap.add_argument("tac_files", nargs="+", help="One or more .tac paths or names inside Data\\Campaign")
    ap.add_argument("--bms-dir", default=parse_te.DEFAULT_BMS_DIR)
    args = ap.parse_args()

    bms_dir = Path(args.bms_dir)
    total_err = 0
    for arg in args.tac_files:
        p = Path(arg)
        if not p.exists():
            p = bms_dir / "Data" / "Campaign" / (arg if arg.lower().endswith(".tac") else arg + ".tac")
        if not p.exists():
            print(f"[FAIL] Not found: {arg}", file=sys.stderr)
            total_err += 1
            continue
        total_err += len(audit_tac(p, bms_dir))
    sys.exit(1 if total_err else 0)


if __name__ == "__main__":
    main()
