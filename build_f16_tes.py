#!/usr/bin/env python3
"""
Falcon BMS 4.38 KTO F-16CM-50 Fast-Action Tactical Engagement Builder

Synthesizes three high-tempo, airborne-start F-16CM-50 Tactical Engagements in
the Korea Theater of Operations (KTO), built cleanly on top of te_builder.py:

  1. TE_F16_Seoul_Scramble_Furball  - Instant supersonic 4v8 BVR-to-merge raid
                                      defense North of Seoul (Su-35S, MiG-29S,
                                      low-level Su-25 leakers) along cloud tops.
  2. TE_F16_Canyon_Weasel_DEAD      - High-speed Changjin-Up alpine canyon
                                      SEAD/DEAD ambush vs SA-10/SA-3/SA-2/AAA
                                      and MiG-29S CAP at crisp sunrise.
  3. TE_F16_DMZ_Armor_Ambush        - Golden-hour DMZ valley tank-busting CAS
                                      (6x AGM-65D + 4x CBU-97 SFW) vs two T-55
                                      battalions, convoy, SA-3, Su-25 & MiG-29S.

Usage:
    python build_f16_tes.py --all
    python build_f16_tes.py --mission scramble
    python build_f16_tes.py --mission weasel
    python build_f16_tes.py --mission armor
"""

import argparse
import sys
from pathlib import Path

import parse_te
from make_te import (
    KM_TO_NM,
    get_aircraft_fuel_weight,
    resolve_exact_aircraft,
    validate_loadout,
)
from query_bms_db import get_kto_elevation_ft, load_wld
from te_builder import (
    CALLSIGNS,
    KTO_AIRBASES,
    KTO_TIMEZONE,
    FlightSpec,
    SquadronSpec,
    WaypointSpec,
    boost_tea_air_experience,
    build_battalion_record,
    build_flight_record,
    build_multi_flight_package_record,
    build_package_record,
    build_squadron_info_record,
    build_squadron_record,
    compass_dir,
    extract_template_records,
    parse_time_spec_utc_ms,
    replace_cmp_squadron_table,
    travel_time_ms,
    write_and_verify_tac,
    write_companion_twx,
)

# Verified extra KTO static airbases from Te_New_Nt.tac + CampObjData.XML
EXTRA_KTO_AIRBASES = {
    "Suwon": {"vu": 1393, "grid": (468, 370), "team": 2, "name": "Suwon AB (RKSW)"},
    "Wonju": {"vu": 1002, "grid": (552, 394), "team": 2, "name": "Wonju AB (RKNW)"},
    "Yangyang": {"vu": 2244, "grid": (614, 463), "team": 2, "name": "Yangyang Intl (RKNY)"},
    "Hwangju": {"vu": 1391, "grid": (362, 530), "team": 6, "name": "Hwangju Airbase"},
    "Hyon-Ni": {"vu": 955, "grid": (507, 524), "team": 6, "name": "Hyon-Ni Airbase"},
    "Sondok": {"vu": 972, "grid": (509, 650), "team": 6, "name": "Sondok Airbase"},
    "Changjin-Up": {"vu": 2325, "grid": (491, 718), "team": 6, "name": "Changjin-Up Airbase (ZKJN)"},
}


def _resolve_ac_db(bms_dir: Path, names: tuple[str, ...]) -> dict[str, tuple[int, int, int]]:
    db: dict[str, tuple[int, int, int]] = {}
    for nm in names:
        fl_ct, sq_ct = resolve_exact_aircraft(bms_dir, nm)
        fuel_w = get_aircraft_fuel_weight(bms_dir, nm) or 7162
        db[nm] = (fl_ct, sq_ct, fuel_w)
    return db


def _make_orbit_flight(
    *,
    fl_vu: int,
    pkg_vu: int,
    fl_cid: int,
    pkg_cid: int,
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
    cur_time: int,
    divert_ab: tuple[int, tuple[int, int]] | None = None,
) -> FlightSpec:
    ab_g = sq.airbase_grid
    t_leg = travel_time_ms(orbit_p1, orbit_p2, speed_ktas)
    t_dep = cur_time + int(round(loiter_min * 60_000))
    t_land = t_dep + travel_time_ms(orbit_p2, ab_g, speed_ktas)
    wps = [
        WaypointSpec(
            gx=ab_g[0], gy=ab_g[1], alt_ft=0,
            arrive_ms=cur_time - 1_200_000, action=1, route_action=0,
            formation=0x41, flags=0x100080, target_vu=sq.airbase_vu,
        ),
        WaypointSpec(
            gx=orbit_p1[0], gy=orbit_p1[1], alt_ft=alt_ft,
            arrive_ms=cur_time, action=wp_act, route_action=wp_ract,
            formation=0x80 if count > 1 else 0x41, flags=0x6021,
        ),
        WaypointSpec(
            gx=orbit_p2[0], gy=orbit_p2[1], alt_ft=alt_ft,
            arrive_ms=cur_time + t_leg, depart_ms=t_dep,
            action=wp_act, route_action=wp_ract,
            formation=0x80 if count > 1 else 0x41, flags=0x2061,
        ),
        WaypointSpec(
            gx=ab_g[0], gy=ab_g[1], alt_ft=0,
            arrive_ms=t_land, action=7, route_action=0,
            formation=0x41, flags=0x202900, target_vu=sq.airbase_vu,
        ),
    ]
    if divert_ab is not None:
        dv_vu, dv_g = divert_ab
        wps.append(
            WaypointSpec(
                gx=dv_g[0], gy=dv_g[1], alt_ft=0,
                arrive_ms=t_land, action=7, route_action=7,
                formation=0x41, flags=0x0D00, target_vu=dv_vu,
            )
        )
    return FlightSpec(
        vu_id=fl_vu,
        camp_id=fl_cid,
        pkg_vu=pkg_vu,
        pkg_camp_id=pkg_cid,
        sq_vu=sq.vu_id,
        team=sq.team,
        aircraft=sq.aircraft,
        count=count,
        slot_start=slot_start,
        spawn_grid=orbit_p1,
        spawn_alt_ft=alt_ft,
        cur_wp=2,
        mission=mission,
        last_dir=compass_dir(orbit_p2[0] - orbit_p1[0], orbit_p2[1] - orbit_p1[1]),
        callsign_id=CALLSIGNS[cs_name],
        callsign_num=cs_num,
        loadout=loadout,
        waypoints=wps,
        fuel_burnt=0,
        tot_ms=cur_time,
        mot_ms=t_dep,
        pkg_target_grid=orbit_p1,
        pkg_target_vu=0,
        priority=160,
        uflags=0x00100080,
    )


def _make_airborne_combat_flight(
    *,
    fl_vu: int,
    pkg_vu: int,
    fl_cid: int,
    pkg_cid: int,
    sq: SquadronSpec,
    count: int,
    slot_start: int,
    mission: int,
    cs_name: str,
    cs_num: int,
    loadout: dict[int, tuple[int, int]],
    spawn_grid: tuple[int, int],
    spawn_alt_ft: int,
    behind_grid: tuple[int, int],
    ip_grid: tuple[int, int] | None,
    target_grid: tuple[int, int],
    target_alt_ft: int,
    target_vu: int | None,
    target_bldg: int,
    target_act: int,
    route_act: int,
    target_flags: int,
    egress_grid: tuple[int, int],
    speed_ktas: float,
    cur_time: int,
    loiter_min: float = 0.0,
    priority: int = 230,
    divert_ab: tuple[int, tuple[int, int]] | None = None,
) -> FlightSpec:
    ab_g = sq.airbase_grid
    t_behind = cur_time - travel_time_ms(behind_grid, spawn_grid, speed_ktas)
    t_to = min(cur_time - 900_000, t_behind - 300_000)

    wps: list[WaypointSpec] = [
        # WP1: Past takeoff from home airbase
        WaypointSpec(
            gx=ab_g[0], gy=ab_g[1], alt_ft=0, arrive_ms=t_to,
            action=1, route_action=0, formation=0x41,
            flags=0x100080, target_vu=sq.airbase_vu,
        ),
        # WP2: Past push point behind spawn (aligns heading vector)
        WaypointSpec(
            gx=behind_grid[0], gy=behind_grid[1], alt_ft=spawn_alt_ft, arrive_ms=t_behind,
            action=0, route_action=route_act, formation=0x80 if count > 1 else 0x41,
            flags=0x202800,
        ),
    ]

    prev_pt = spawn_grid
    prev_t = cur_time
    if ip_grid is not None:
        t_ip = prev_t + travel_time_ms(prev_pt, ip_grid, speed_ktas)
        wps.append(
            WaypointSpec(
                gx=ip_grid[0], gy=ip_grid[1], alt_ft=spawn_alt_ft, arrive_ms=t_ip,
                action=0, route_action=route_act, formation=0x80 if count > 1 else 0x41,
                flags=0x102008,
            )
        )
        first_ahead = ip_grid
        prev_pt = ip_grid
        prev_t = t_ip
    else:
        first_ahead = target_grid

    t_tgt = prev_t + travel_time_ms(prev_pt, target_grid, speed_ktas)
    t_dep = t_tgt + int(round(loiter_min * 60_000)) if loiter_min > 0 else None
    t_after_tgt = t_dep if t_dep is not None else t_tgt
    t_egr = t_after_tgt + travel_time_ms(target_grid, egress_grid, speed_ktas)
    t_land = t_egr + travel_time_ms(egress_grid, ab_g, max(320.0, speed_ktas * 0.85))

    wps.append(
        WaypointSpec(
            gx=target_grid[0], gy=target_grid[1], alt_ft=target_alt_ft,
            arrive_ms=t_tgt, depart_ms=t_dep,
            action=target_act, route_action=route_act,
            formation=0x80 if count > 1 else 0x41,
            flags=target_flags, target_vu=target_vu, target_building=target_bldg,
        )
    )
    wps.append(
        WaypointSpec(
            gx=egress_grid[0], gy=egress_grid[1], alt_ft=max(target_alt_ft, 14000),
            arrive_ms=t_egr, action=3, route_action=0,
            formation=0x41, flags=0x202802,
        )
    )
    wps.append(
        WaypointSpec(
            gx=ab_g[0], gy=ab_g[1], alt_ft=0, arrive_ms=t_land,
            action=7, route_action=0, formation=0x41,
            flags=0x202900, target_vu=sq.airbase_vu,
        )
    )
    if divert_ab is not None:
        dv_vu, dv_g = divert_ab
        wps.append(
            WaypointSpec(
                gx=dv_g[0], gy=dv_g[1], alt_ft=0, arrive_ms=t_land,
                action=7, route_action=7, formation=0x41,
                flags=0x0D00, target_vu=dv_vu,
            )
        )

    return FlightSpec(
        vu_id=fl_vu,
        camp_id=fl_cid,
        pkg_vu=pkg_vu,
        pkg_camp_id=pkg_cid,
        sq_vu=sq.vu_id,
        team=sq.team,
        aircraft=sq.aircraft,
        count=count,
        slot_start=slot_start,
        spawn_grid=spawn_grid,
        spawn_alt_ft=spawn_alt_ft,
        cur_wp=3,  # Immediately headed toward IP / Target!
        mission=mission,
        last_dir=compass_dir(first_ahead[0] - spawn_grid[0], first_ahead[1] - spawn_grid[1]),
        callsign_id=CALLSIGNS[cs_name],
        callsign_num=cs_num,
        loadout=loadout,
        waypoints=wps,
        fuel_burnt=0,
        tot_ms=t_tgt,
        mot_ms=t_after_tgt,
        mission_target=target_vu or 0,
        pkg_target_grid=target_grid,
        pkg_target_vu=target_vu or 0,
        priority=priority,
        uflags=0x00101080,
    )


def _check_ground_elevations(bms_dir: Path, placements: list[tuple[str, tuple[int, int]]]):
    print("Verified Ground Unit Terrain Elevations (TERRAIN_POLAK.BIL):")
    for label, (gx, gy) in placements:
        el = get_kto_elevation_ft(bms_dir, gx, gy)
        if el <= 0:
            raise RuntimeError(f"Ground unit {label!r} at ({gx},{gy}) landed in water ({el} ft)!")
        print(f"  - {label:28s} @ ({gx:3d},{gy:3d}) = {el:4d} ft MSL")


# ===========================================================================
# TE 1: TE_F16_Seoul_Scramble_Furball (Instant Supersonic BVR-to-Merge!)
# ===========================================================================

def build_seoul_scramble_te(
    bms_dir: Path,
    new_name: str = "TE_F16_Seoul_Scramble_Furball",
    output_path: Path | None = None,
):
    """4x F-16CM-50 (+ 2x F-15C flank) airborne 36 NM nose-hot vs 3-wave DPRK raid."""
    output_path = output_path or (bms_dir / "Data" / "Campaign" / f"{new_name}.tac")
    base_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_01_Low_Level.tac"
    dead_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_03_F-16_DEAD.tac"

    ordered, file_map, cmp_raw, _, sq_info_tmpl, pkg_tmpl, sq_tmpl, _ = extract_template_records(base_tmpl, bms_dir)
    _, _, _, _, _, _, _, dead_units = extract_template_records(dead_tmpl, bms_dir)
    patriot_tmpl = dead_units[8011]  # Team 1 MIM-104 Patriot

    yr, mo, dy = 2025, 9, 20
    cur_time = parse_time_spec_utc_ms("16:15", yr, mo, dy)
    _, _, _, wcd = parse_te.load_bms_db(bms_dir)
    wld = load_wld(bms_dir, wcd)

    ac_db = _resolve_ac_db(bms_dir, ("F-16CM-50", "F-15C", "E-3", "KC-135R", "Su-35S", "MiG-29S", "Su-25"))

    # Fast & clean 6-missile A/A Viper (4x AIM-120C, 2x AIM-9X, 300gal CL, Sniper)
    lo_viper_aa = {
        0: (492, 51),   # 20mm M61
        1: (159, 1),    # AIM-120C (wingtip L)
        2: (176, 1),    # AIM-9X
        3: (159, 1),    # AIM-120C
        5: (85, 1),     # Tank 300gal (centerline)
        7: (159, 1),    # AIM-120C
        8: (176, 1),    # AIM-9X
        9: (159, 1),    # AIM-120C (wingtip R)
        11: (182, 1),   # AN/AAQ-33 SNIPER (VID!)
    }
    lo_eagle_aa = {
        0: (492, 95),   # 20mm M61
        1: (176, 1),    # AIM-9X
        2: (159, 1),    # AIM-120C
        3: (159, 1),    # AIM-120C
        4: (159, 1),    # AIM-120C
        6: (130, 1),    # Tank F-15C 600gal (CL)
        8: (159, 1),    # AIM-120C
        9: (159, 1),    # AIM-120C
        10: (159, 1),   # AIM-120C
        11: (176, 1),   # AIM-9X
    }
    lo_su35s = {
        0: (511, 15),   # 30mm GSH-30-1
        1: (845, 1),    # Sorbtsiya MKK Pod
        2: (119, 1),    # AA-11 (R-73)
        3: (120, 1),    # AA-12 (R-77)
        5: (120, 1),    # AA-12 (R-77)
        7: (120, 1),    # AA-12 (R-77)
        9: (120, 1),    # AA-12 (R-77)
        10: (119, 1),   # AA-11 (R-73)
        11: (845, 1),   # Sorbtsiya MKK Pod
    }
    lo_mig29s = {
        0: (511, 15),
        1: (119, 1),
        2: (120, 1),
        3: (120, 1),
        4: (378, 1),    # PTB-1500
        5: (120, 1),
        6: (120, 1),
        7: (119, 1),
    }
    lo_su25_strike = {
        0: (510, 25),   # 30mm GSH-30-2
        1: (127, 1),    # AA-8 (R-60)
        2: (280, 1),    # FAB-500
        3: (280, 1),    # FAB-500
        4: (280, 1),    # FAB-500
        7: (280, 1),    # FAB-500
        8: (280, 1),    # FAB-500
        9: (280, 1),    # FAB-500
        10: (127, 1),   # AA-8 (R-60)
    }

    for ac_nm, lo in (
        ("F-16CM-50", lo_viper_aa),
        ("F-15C", lo_eagle_aa),
        ("Su-35S", lo_su35s),
        ("MiG-29S", lo_mig29s),
        ("Su-25", lo_su25_strike),
    ):
        validate_loadout(bms_dir, ac_nm, lo, wcd, wld)

    osan = KTO_AIRBASES["Osan"]
    suwon = EXTRA_KTO_AIRBASES["Suwon"]
    sunan = KTO_AIRBASES["Sunan"]
    hwangju = EXTRA_KTO_AIRBASES["Hwangju"]

    next_cid = 7001
    def alloc_cid():
        nonlocal next_cid
        c = next_cid
        next_cid += 1
        return c

    unit_records: list[bytes] = []
    sq_infos: list[bytes] = []

    # 1. Patriot Battery defending Osan AB
    _check_ground_elevations(bms_dir, [("US Patriot (Osan)", (469, 358))])
    unit_records.append(build_battalion_record(patriot_tmpl, 8005, alloc_cid(), 1, (469, 358), osan["vu"], cur_time))

    # 2. Squadrons (Blue Team 1 + Red Team 6, all ACE pilots)
    sq_specs = {
        "blue_f16": SquadronSpec(8010, alloc_cid(), 1, "F-16CM-50", osan["vu"], osan["grid"], "Osan AB (36th FS) - F-16CM-50", roster=0x0000AAAA, strength=16, specialty=1, pilot_skill=4),
        "blue_f15": SquadronSpec(8011, alloc_cid(), 1, "F-15C", osan["vu"], osan["grid"], "Osan AB (44th FS) - F-15C", roster=0x0000AAAA, strength=12, specialty=1, pilot_skill=4),
        "blue_e3": SquadronSpec(8012, alloc_cid(), 1, "E-3", osan["vu"], osan["grid"], "Osan AB - E-3 AWACS", roster=0x00000055, strength=2, specialty=0, pilot_skill=4),
        "blue_kc135": SquadronSpec(8013, alloc_cid(), 1, "KC-135R", osan["vu"], osan["grid"], "Osan AB - KC-135R Tanker", roster=0x00000055, strength=2, specialty=0, pilot_skill=4),
        "red_su35": SquadronSpec(8020, alloc_cid(), 6, "Su-35S", sunan["vu"], sunan["grid"], "Sunan Intl - Su-35S", roster=0x0000AAAA, strength=8, specialty=1, pilot_skill=4),
        "red_mig29": SquadronSpec(8021, alloc_cid(), 6, "MiG-29S", hwangju["vu"], hwangju["grid"], "Hwangju AB - MiG-29S", roster=0x0000AAAA, strength=12, specialty=1, pilot_skill=4),
        "red_su25": SquadronSpec(8022, alloc_cid(), 6, "Su-25", hwangju["vu"], hwangju["grid"], "Hwangju AB - Su-25", roster=0x0000AAAA, strength=8, specialty=0, pilot_skill=4),
    }
    for sq in sq_specs.values():
        _, sq_ct, _ = ac_db[sq.aircraft]
        unit_records.append(build_squadron_record(sq_tmpl, sq, sq_ct))
        sq_infos.append(build_squadron_info_record(sq_info_tmpl, sq, sq_ct))

    # Pre-allocate key flight VUs for crisp 1-to-1 intercept targeting
    viper1_vu = 20006
    eagle1_vu = 20007
    awacs_vu = 20008
    tanker_vu = 20009
    shark1_vu = 20010   # Wave 1: 2x Su-35S
    cobra1_vu = 20011   # Wave 2: 4x MiG-29S
    vulture1_vu = 20012 # Wave 3: 2x Su-25 striking Osan!

    # Blue 1: Player 4-ship F-16CM-50 (Viper 1) - Airborne 24,000 ft, 520 KTAS, 36 NM nose-hot on Su-35S!
    fl_viper1 = _make_airborne_combat_flight(
        fl_vu=viper1_vu, pkg_vu=12006, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["blue_f16"], count=4, slot_start=0, mission=9, cs_name="Viper", cs_num=1,
        loadout=lo_viper_aa, spawn_grid=(452, 412), spawn_alt_ft=24000, behind_grid=(452, 400),
        ip_grid=None, target_grid=(452, 455), target_alt_ft=25000,
        target_vu=shark1_vu, target_bldg=255, target_act=13, route_act=0, target_flags=0x2001,
        egress_grid=(460, 385), speed_ktas=520.0, cur_time=cur_time, priority=255,
        divert_ab=(suwon["vu"], suwon["grid"]),
    )
    # Blue 2: Flanking 2-ship F-15C (Eagle 1) - Airborne 28,000 ft, 520 KTAS, 12 NM East
    fl_eagle1 = _make_airborne_combat_flight(
        fl_vu=eagle1_vu, pkg_vu=12007, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["blue_f15"], count=2, slot_start=0, mission=9, cs_name="Eagle", cs_num=1,
        loadout=lo_eagle_aa, spawn_grid=(474, 416), spawn_alt_ft=28000, behind_grid=(474, 404),
        ip_grid=None, target_grid=(462, 468), target_alt_ft=24000,
        target_vu=cobra1_vu, target_bldg=255, target_act=13, route_act=0, target_flags=0x2001,
        egress_grid=(472, 388), speed_ktas=520.0, cur_time=cur_time, priority=245,
        divert_ab=(suwon["vu"], suwon["grid"]),
    )
    # Blue Support: E-3 AWACS & KC-135R Tanker
    fl_awacs = _make_orbit_flight(
        fl_vu=awacs_vu, pkg_vu=12008, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["blue_e3"], count=1, slot_start=0, mission=26, cs_name="Magic", cs_num=1,
        loadout={}, orbit_p1=(465, 318), orbit_p2=(430, 318), alt_ft=28000, speed_ktas=340.0,
        wp_act=20, wp_ract=20, loiter_min=180.0, cur_time=cur_time,
    )
    fl_tanker = _make_orbit_flight(
        fl_vu=tanker_vu, pkg_vu=12009, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["blue_kc135"], count=1, slot_start=0, mission=28, cs_name="Texaco", cs_num=1,
        loadout={}, orbit_p1=(422, 326), orbit_p2=(422, 366), alt_ft=22000, speed_ktas=310.0,
        wp_act=24, wp_ract=24, loiter_min=180.0, cur_time=cur_time,
    )

    # Red Wave 1: 2x Su-35S (Shark 1) - 36 NM North of Viper 1, nose-hot INTERCEPT!
    fl_shark1 = _make_airborne_combat_flight(
        fl_vu=shark1_vu, pkg_vu=12010, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["red_su35"], count=2, slot_start=0, mission=9, cs_name="Shark", cs_num=1,
        loadout=lo_su35s, spawn_grid=(452, 479), spawn_alt_ft=26000, behind_grid=(452, 491),
        ip_grid=None, target_grid=(452, 435), target_alt_ft=25000,
        target_vu=viper1_vu, target_bldg=255, target_act=13, route_act=0, target_flags=0x2001,
        egress_grid=(410, 525), speed_ktas=500.0, cur_time=cur_time, priority=255,
    )
    # Red Wave 2: 4x MiG-29S (Cobra 1) - 47 NM NNW, staggered right behind Wave 1!
    fl_cobra1 = _make_airborne_combat_flight(
        fl_vu=cobra1_vu, pkg_vu=12011, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["red_mig29"], count=4, slot_start=0, mission=9, cs_name="Cobra", cs_num=1,
        loadout=lo_mig29s, spawn_grid=(438, 498), spawn_alt_ft=21000, behind_grid=(434, 510),
        ip_grid=None, target_grid=(458, 428), target_alt_ft=21000,
        target_vu=eagle1_vu, target_bldg=255, target_act=13, route_act=0, target_flags=0x2001,
        egress_grid=(405, 515), speed_ktas=480.0, cur_time=cur_time, priority=250,
    )
    # Red Wave 3: 2x Su-25 (Vulture 1) - Low-level leakers striking Osan AB!
    fl_vulture1 = _make_airborne_combat_flight(
        fl_vu=vulture1_vu, pkg_vu=12012, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["red_su25"], count=2, slot_start=0, mission=15, cs_name="Vulture", cs_num=1,
        loadout=lo_su25_strike, spawn_grid=(468, 506), spawn_alt_ft=7000, behind_grid=(468, 518),
        ip_grid=(469, 415), target_grid=osan["grid"], target_alt_ft=4500,
        target_vu=osan["vu"], target_bldg=255, target_act=17, route_act=0, target_flags=0x6001,
        egress_grid=(435, 485), speed_ktas=400.0, cur_time=cur_time, priority=240,
    )

    for fl in (fl_viper1, fl_eagle1, fl_awacs, fl_tanker, fl_shark1, fl_cobra1, fl_vulture1):
        fl_ct, _, fuel_w = ac_db[fl.aircraft]
        unit_records.append(build_package_record(pkg_tmpl, fl, cur_time))
        unit_records.append(build_flight_record(fl, fl_ct, fuel_w, cur_time))

    briefing = (
        "RED TIDE SCRAMBLE (16:15 KST, Cloud Tops): 4x F-16CM-50 & 2x F-15C airborne 36 NM "
        "nose-hot vs Su-35S, 4x MiG-29S, and low-level Su-25 bombers inbound to Osan AB!"
    )
    new_cmp = replace_cmp_squadron_table(
        bytearray(cmp_raw), sq_infos, briefing=briefing, new_name=new_name,
        team_points={1: 100, 6: 60}, cur_time_ms=cur_time,
    )
    file_map[".tea"] = boost_tea_air_experience(
        file_map[".tea"], teams=(1, 6), air_exp=100, team_motto={1: briefing}
    )
    te_txt = file_map[".te"].decode("ascii", errors="replace")
    te_txt = te_txt.replace("1 25 25", "1 100 0").replace("6 0 0", "6 60 0")
    file_map[".te"] = te_txt.encode("ascii")

    write_companion_twx(bms_dir, output_path, yr, mo, dy, cur_time, weather_type=2)
    write_and_verify_tac(bms_dir, ordered, file_map, new_cmp, unit_records, new_name, output_path)


# ===========================================================================
# TE 2: TE_F16_Canyon_Weasel_DEAD (Changjin-Up Alpine S-300 Wild Weasel!)
# ===========================================================================

def build_canyon_weasel_te(
    bms_dir: Path,
    new_name: str = "TE_F16_Canyon_Weasel_DEAD",
    output_path: Path | None = None,
):
    """High-speed alpine canyon DEAD ambush vs SA-10 + SA-3 + SA-2 + AAA + MiG-29S."""
    output_path = output_path or (bms_dir / "Data" / "Campaign" / f"{new_name}.tac")
    base_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_01_Low_Level.tac"
    dead_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_03_F-16_DEAD.tac"
    deep_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_07_Deep Strike.tac"

    ordered, file_map, cmp_raw, _, sq_info_tmpl, pkg_tmpl, sq_tmpl, _ = extract_template_records(base_tmpl, bms_dir)
    _, _, _, _, _, _, _, dead_units = extract_template_records(dead_tmpl, bms_dir)
    _, _, _, _, _, _, _, deep_units = extract_template_records(deep_tmpl, bms_dir)

    sa10_tmpl = dead_units[8005]  # SA-10 (S-300P)
    sa3_tmpl = dead_units[8006]   # SA-3 (S-125)
    aaa_tmpl = dead_units[8007]   # AAA (ZU-23 / KS-12 / SA-16)
    sa2_tmpl = deep_units[8005]   # SA-2 (S-75)

    yr, mo, dy = 2025, 6, 15
    cur_time = parse_time_spec_utc_ms("06:40", yr, mo, dy)
    _, _, _, wcd = parse_te.load_bms_db(bms_dir)
    wld = load_wld(bms_dir, wcd)

    ac_db = _resolve_ac_db(bms_dir, ("F-16CM-50", "E-3", "KC-135R", "MiG-29S"))

    # DEAD Lead (Viper 1): 1x AGM-88 HARM + 4x GBU-39 SDB + ALQ-184 + HTS + Sniper + 4x A/A
    lo_viper_dead = {
        0: (492, 51),
        1: (159, 1),    # AIM-120C
        2: (176, 1),    # AIM-9X
        3: (157, 1),    # AGM-88 HARM
        4: (93, 1),     # Tank 370gal
        5: (189, 1),    # AN/ALQ-184 ECM
        6: (93, 1),     # Tank 370gal
        7: (305, 4),    # 4x GBU-39/B SDB /HE
        8: (176, 1),    # AIM-9X
        9: (159, 1),    # AIM-120C
        10: (191, 1),   # AN/ASQ-213 HTS
        11: (182, 1),   # AN/AAQ-33 SNIPER
    }
    # Wild Weasel Escort (Devil 1): 2x AGM-88 HARM + ALQ-184 + HTS + Sniper + 4x A/A
    lo_viper_sead = {
        0: (492, 51),
        1: (159, 1),
        2: (176, 1),
        3: (157, 1),    # AGM-88 HARM
        4: (93, 1),     # Tank 370gal
        5: (189, 1),    # AN/ALQ-184 ECM
        6: (93, 1),     # Tank 370gal
        7: (157, 1),    # AGM-88 HARM
        8: (176, 1),
        9: (159, 1),
        10: (191, 1),   # AN/ASQ-213 HTS
        11: (182, 1),   # AN/AAQ-33 SNIPER
    }
    lo_mig29s = {
        0: (511, 15),
        1: (119, 1),
        2: (120, 1),
        3: (120, 1),
        4: (378, 1),
        5: (120, 1),
        6: (120, 1),
        7: (119, 1),
    }

    for ac_nm, lo in (
        ("F-16CM-50", lo_viper_dead),
        ("F-16CM-50", lo_viper_sead),
        ("MiG-29S", lo_mig29s),
    ):
        validate_loadout(bms_dir, ac_nm, lo, wcd, wld)

    osan = KTO_AIRBASES["Osan"]
    yangyang = EXTRA_KTO_AIRBASES["Yangyang"]
    changjin = EXTRA_KTO_AIRBASES["Changjin-Up"]
    sondok = EXTRA_KTO_AIRBASES["Sondok"]

    next_cid = 7001
    def alloc_cid():
        nonlocal next_cid
        c = next_cid
        next_cid += 1
        return c

    unit_records: list[bytes] = []
    sq_infos: list[bytes] = []

    # 1. Overlapping DPRK Canyon IADS around Changjin-Up Airbase (491, 718)
    sa10_pos = (491, 719)
    sa3_pos = (486, 712)
    sa2_pos = (497, 722)
    aaa_pos = (491, 717)
    _check_ground_elevations(
        bms_dir,
        [
            ("DPRK SA-10 (S-300P)", sa10_pos),
            ("DPRK SA-3 (S-125)", sa3_pos),
            ("DPRK SA-2 (S-75)", sa2_pos),
            ("DPRK AAA (ZU-23/SA-16)", aaa_pos),
        ],
    )
    sa10_vu, sa3_vu, sa2_vu, aaa_vu = 8005, 8006, 8007, 8008
    unit_records.append(build_battalion_record(sa10_tmpl, sa10_vu, alloc_cid(), 6, sa10_pos, changjin["vu"], cur_time))
    unit_records.append(build_battalion_record(sa3_tmpl, sa3_vu, alloc_cid(), 6, sa3_pos, changjin["vu"], cur_time))
    unit_records.append(build_battalion_record(sa2_tmpl, sa2_vu, alloc_cid(), 6, sa2_pos, changjin["vu"], cur_time))
    unit_records.append(build_battalion_record(aaa_tmpl, aaa_vu, alloc_cid(), 6, aaa_pos, changjin["vu"], cur_time))

    # 2. Squadrons (both F-16 flights share Osan 36th FS; all ACE pilots)
    sq_specs = {
        "blue_f16": SquadronSpec(8010, alloc_cid(), 1, "F-16CM-50", osan["vu"], osan["grid"], "Osan AB (36th FS) - F-16CM-50", roster=0x0000AAAA, strength=16, specialty=0, pilot_skill=4),
        "blue_e3": SquadronSpec(8011, alloc_cid(), 1, "E-3", osan["vu"], osan["grid"], "Osan AB - E-3 AWACS", roster=0x00000055, strength=2, specialty=0, pilot_skill=4),
        "blue_kc135": SquadronSpec(8012, alloc_cid(), 1, "KC-135R", osan["vu"], osan["grid"], "Osan AB - KC-135R Tanker", roster=0x00000055, strength=2, specialty=0, pilot_skill=4),
        "red_mig29": SquadronSpec(8020, alloc_cid(), 6, "MiG-29S", sondok["vu"], sondok["grid"], "Sondok AB - MiG-29S", roster=0x0000AAAA, strength=8, specialty=1, pilot_skill=4),
    }
    for sq in sq_specs.values():
        _, sq_ct, _ = ac_db[sq.aircraft]
        unit_records.append(build_squadron_record(sq_tmpl, sq, sq_ct))
        sq_infos.append(build_squadron_info_record(sq_info_tmpl, sq, sq_ct))

    # 3. Coordinated 2-Flight Wild Weasel Package (Pkg 12006) screaming up Changjin canyon!
    pkg_weasel_vu = 12006
    pkg_weasel_cid = alloc_cid()
    viper1_vu, devil1_vu = 20006, 20007

    fl_viper1 = _make_airborne_combat_flight(
        fl_vu=viper1_vu, pkg_vu=pkg_weasel_vu, fl_cid=alloc_cid(), pkg_cid=pkg_weasel_cid,
        sq=sq_specs["blue_f16"], count=2, slot_start=0, mission=11, cs_name="Viper", cs_num=1,
        loadout=lo_viper_dead, spawn_grid=(491, 666), spawn_alt_ft=6000, behind_grid=(491, 654),
        ip_grid=(491, 694), target_grid=sa10_pos, target_alt_ft=6500,
        target_vu=sa10_vu, target_bldg=255, target_act=14, route_act=0, target_flags=0x2001,
        egress_grid=(505, 655), speed_ktas=480.0, cur_time=cur_time, priority=255,
        divert_ab=(yangyang["vu"], yangyang["grid"]),
    )
    fl_devil1 = _make_airborne_combat_flight(
        fl_vu=devil1_vu, pkg_vu=pkg_weasel_vu, fl_cid=alloc_cid(), pkg_cid=pkg_weasel_cid,
        sq=sq_specs["blue_f16"], count=2, slot_start=1, mission=12, cs_name="Devil", cs_num=1,
        loadout=lo_viper_sead, spawn_grid=(494, 663), spawn_alt_ft=6500, behind_grid=(494, 651),
        ip_grid=(494, 692), target_grid=sa3_pos, target_alt_ft=7000,
        target_vu=None, target_bldg=255, target_act=19, route_act=19, target_flags=0x6001,
        egress_grid=(508, 652), speed_ktas=480.0, cur_time=cur_time, loiter_min=6.0, priority=250,
        divert_ab=(yangyang["vu"], yangyang["grid"]),
    )

    unit_records.append(
        build_multi_flight_package_record(
            template_pkg=pkg_tmpl, pkg_vu=pkg_weasel_vu, pkg_camp_id=pkg_weasel_cid,
            team=1, flight_vus=[viper1_vu, devil1_vu], mission=11,
            target_grid=sa10_pos, target_vu=sa10_vu, tot_ms=fl_viper1.tot_ms,
        )
    )
    f16_fl_ct, _, f16_fuel = ac_db["F-16CM-50"]
    unit_records.append(build_flight_record(fl_viper1, f16_fl_ct, f16_fuel, cur_time))
    unit_records.append(build_flight_record(fl_devil1, f16_fl_ct, f16_fuel, cur_time))

    # 4. Support (AWACS + Tanker) and Red Alpine MiG-29S CAP
    fl_awacs = _make_orbit_flight(
        fl_vu=20008, pkg_vu=12007, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["blue_e3"], count=1, slot_start=0, mission=26, cs_name="Chalice", cs_num=1,
        loadout={}, orbit_p1=(490, 565), orbit_p2=(530, 565), alt_ft=28000, speed_ktas=340.0,
        wp_act=20, wp_ract=20, loiter_min=180.0, cur_time=cur_time,
    )
    fl_tanker = _make_orbit_flight(
        fl_vu=20009, pkg_vu=12008, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["blue_kc135"], count=1, slot_start=0, mission=28, cs_name="Texaco", cs_num=1,
        loadout={}, orbit_p1=(535, 590), orbit_p2=(535, 625), alt_ft=20000, speed_ktas=310.0,
        wp_act=24, wp_ract=24, loiter_min=180.0, cur_time=cur_time,
    )
    fl_mig29 = _make_orbit_flight(
        fl_vu=20010, pkg_vu=12009, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["red_mig29"], count=2, slot_start=0, mission=2, cs_name="Cobra", cs_num=1,
        loadout=lo_mig29s, orbit_p1=(491, 728), orbit_p2=(514, 728), alt_ft=19000, speed_ktas=430.0,
        wp_act=12, wp_ract=0, loiter_min=90.0, cur_time=cur_time,
    )
    for fl in (fl_awacs, fl_tanker, fl_mig29):
        fl_ct, _, fuel_w = ac_db[fl.aircraft]
        unit_records.append(build_package_record(pkg_tmpl, fl, cur_time))
        unit_records.append(build_flight_record(fl, fl_ct, fuel_w, cur_time))

    briefing = (
        "CANYON WEASEL (06:40 KST Sunrise): Mask down Changjin canyon at 480 kts to ambush "
        "SA-10/SA-3/SA-2/AAA around Changjin-Up AB. Viper 1 (HARM+SDB) or Devil 1 (2x HARM). MiG-29S CAP!"
    )
    new_cmp = replace_cmp_squadron_table(
        bytearray(cmp_raw), sq_infos, briefing=briefing, new_name=new_name,
        team_points={1: 100, 6: 60}, cur_time_ms=cur_time,
    )
    file_map[".tea"] = boost_tea_air_experience(
        file_map[".tea"], teams=(1, 6), air_exp=100, team_motto={1: briefing}
    )
    te_txt = file_map[".te"].decode("ascii", errors="replace")
    te_txt = te_txt.replace("1 25 25", "1 100 0").replace("6 0 0", "6 60 0")
    file_map[".te"] = te_txt.encode("ascii")

    write_companion_twx(bms_dir, output_path, yr, mo, dy, cur_time, weather_type=0)
    write_and_verify_tac(bms_dir, ordered, file_map, new_cmp, unit_records, new_name, output_path)


# ===========================================================================
# TE 3: TE_F16_DMZ_Armor_Ambush (Golden-Hour Low-Level Tank Bust & Scramble!)
# ===========================================================================

def build_dmz_armor_ambush_te(
    bms_dir: Path,
    new_name: str = "TE_F16_DMZ_Armor_Ambush",
    output_path: Path | None = None,
):
    """Golden-hour DMZ valley CAS tank-buster (6x AGM-65D + 4x CBU-97 SFW) + live air threats."""
    output_path = output_path or (bms_dir / "Data" / "Campaign" / f"{new_name}.tac")
    base_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_01_Low_Level.tac"
    dead_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_03_F-16_DEAD.tac"
    cas_tmpl = bms_dir / "Data" / "Campaign" / "TE_BMS_08_F-16_CAS.tac"

    ordered, file_map, cmp_raw, _, sq_info_tmpl, pkg_tmpl, sq_tmpl, _ = extract_template_records(base_tmpl, bms_dir)
    _, _, _, _, _, _, _, dead_units = extract_template_records(dead_tmpl, bms_dir)
    _, _, _, _, _, _, _, cas_units = extract_template_records(cas_tmpl, bms_dir)

    sa3_tmpl = dead_units[8006]       # DPRK SA-3 (S-125)
    aaa_tmpl = dead_units[8007]       # DPRK AAA (ZU-23 / SA-16)
    blue_arm_tmpl = cas_units[8007]   # Allied Armored Battalion (41 veh)
    red_tank_tmpl = cas_units[8009]   # DPRK T-55 Tank Battalion (29 veh w/ ZSU-23-4)
    red_sup_tmpl = cas_units[8010]    # DPRK Supply Convoy (12 trucks)

    yr, mo, dy = 2025, 10, 12
    cur_time = parse_time_spec_utc_ms("sunset-35", yr, mo, dy, lat_deg=38.25, lon_deg=127.4)
    _, _, _, wcd = parse_te.load_bms_db(bms_dir)
    wld = load_wld(bms_dir, wcd)

    ac_db = _resolve_ac_db(bms_dir, ("F-16CM-50", "E-3", "Su-25", "MiG-29S"))

    # Tank-Killer Lead (Viper 1): 6x AGM-65D Maverick + 4x CBU-97 SFW + 300gal + HTS + Sniper + 4x A/A!
    lo_viper_tankbuster = {
        0: (492, 51),
        1: (159, 1),    # AIM-120C
        2: (176, 1),    # AIM-9X
        3: (148, 3),    # 3x AGM-65D Maverick
        4: (265, 2),    # 2x CBU-97/B SFW
        5: (85, 1),     # Tank 300gal
        6: (265, 2),    # 2x CBU-97/B SFW
        7: (148, 3),    # 3x AGM-65D Maverick
        8: (176, 1),    # AIM-9X
        9: (159, 1),    # AIM-120C
        10: (191, 1),   # AN/ASQ-213 HTS
        11: (182, 1),   # AN/AAQ-33 SNIPER
    }
    # DEAD / SEAD Escort 4-Ship (Lobo 1): 4x AIM-120C + 1x AIM-9X + 1x HARM + 4x GBU-12 + ALQ-184 + HTS + Sniper!
    lo_viper_lobo = {
        0: (492, 51),
        1: (159, 1),    # AIM-120C
        2: (159, 1),    # AIM-120C
        3: (157, 1),    # AGM-88 HARM
        4: (288, 2),    # 2x GBU-12B/B
        5: (189, 1),    # AN/ALQ-184 ECM
        6: (288, 2),    # 2x GBU-12B/B
        7: (159, 1),    # AIM-120C
        8: (176, 1),    # AIM-9X
        9: (159, 1),    # AIM-120C
        10: (191, 1),   # AN/ASQ-213 HTS
        11: (182, 1),   # AN/AAQ-33 SNIPER
    }
    lo_su25_cas = {
        0: (510, 25),
        1: (127, 1),    # AA-8 (R-60)
        2: (278, 1),    # FAB-250
        3: (278, 1),    # FAB-250
        4: (388, 1),    # RBK-250/PTAB
        7: (388, 1),    # RBK-250/PTAB
        8: (278, 1),    # FAB-250
        9: (278, 1),    # FAB-250
        10: (127, 1),   # AA-8 (R-60)
    }
    lo_mig29s = {
        0: (511, 15),
        1: (119, 1),
        2: (120, 1),
        3: (120, 1),
        4: (378, 1),
        5: (120, 1),
        6: (120, 1),
        7: (119, 1),
    }

    for ac_nm, lo in (
        ("F-16CM-50", lo_viper_tankbuster),
        ("F-16CM-50", lo_viper_lobo),
        ("Su-25", lo_su25_cas),
        ("MiG-29S", lo_mig29s),
    ):
        validate_loadout(bms_dir, ac_nm, lo, wcd, wld)

    osan = KTO_AIRBASES["Osan"]
    wonju = EXTRA_KTO_AIRBASES["Wonju"]
    hyonni = EXTRA_KTO_AIRBASES["Hyon-Ni"]
    kuumni = KTO_AIRBASES["Kuum-Ni"]

    next_cid = 7001
    def alloc_cid():
        nonlocal next_cid
        c = next_cid
        next_cid += 1
        return c

    unit_records: list[bytes] = []
    sq_infos: list[bytes] = []

    # 1. Ground Forces in Hyon-Ni / DMZ Valley
    blue_arm_pos = (503, 478)
    red_t1_pos = (502, 488)
    red_t2_pos = (505, 493)
    red_sup_pos = (504, 498)
    red_sa3_pos = (507, 505)
    red_aaa_pos = (499, 494)
    _check_ground_elevations(
        bms_dir,
        [
            ("Allied Armored Bn", blue_arm_pos),
            ("DPRK T-55 Bn #1 (Lead)", red_t1_pos),
            ("DPRK T-55 Bn #2 (Follow)", red_t2_pos),
            ("DPRK Supply Convoy", red_sup_pos),
            ("DPRK SA-3 (S-125)", red_sa3_pos),
            ("DPRK AAA (ZU-23/SA-16)", red_aaa_pos),
        ],
    )
    blue_arm_vu = 8005
    red_t1_vu, red_t2_vu, red_sup_vu, red_sa3_vu, red_aaa_vu = 8006, 8007, 8008, 8009, 8010
    unit_records.append(build_battalion_record(blue_arm_tmpl, blue_arm_vu, alloc_cid(), 1, blue_arm_pos, osan["vu"], cur_time))
    unit_records.append(build_battalion_record(red_tank_tmpl, red_t1_vu, alloc_cid(), 6, red_t1_pos, hyonni["vu"], cur_time))
    unit_records.append(build_battalion_record(red_tank_tmpl, red_t2_vu, alloc_cid(), 6, red_t2_pos, hyonni["vu"], cur_time))
    unit_records.append(build_battalion_record(red_sup_tmpl, red_sup_vu, alloc_cid(), 6, red_sup_pos, hyonni["vu"], cur_time))
    unit_records.append(build_battalion_record(sa3_tmpl, red_sa3_vu, alloc_cid(), 6, red_sa3_pos, hyonni["vu"], cur_time))
    unit_records.append(build_battalion_record(aaa_tmpl, red_aaa_vu, alloc_cid(), 6, red_aaa_pos, hyonni["vu"], cur_time))

    # 2. Squadrons
    sq_specs = {
        "blue_f16": SquadronSpec(8015, alloc_cid(), 1, "F-16CM-50", osan["vu"], osan["grid"], "Osan AB (36th FS) - F-16CM-50", roster=0x0000AAAA, strength=16, specialty=0, pilot_skill=4),
        "blue_e3": SquadronSpec(8016, alloc_cid(), 1, "E-3", osan["vu"], osan["grid"], "Osan AB - E-3 AWACS", roster=0x00000055, strength=2, specialty=0, pilot_skill=4),
        "red_su25": SquadronSpec(8020, alloc_cid(), 6, "Su-25", hyonni["vu"], hyonni["grid"], "Hyon-Ni AB - Su-25", roster=0x0000AAAA, strength=8, specialty=0, pilot_skill=4),
        "red_mig29": SquadronSpec(8021, alloc_cid(), 6, "MiG-29S", kuumni["vu"], kuumni["grid"], "Kuum-Ni AB - MiG-29S", roster=0x0000AAAA, strength=8, specialty=1, pilot_skill=4),
    }
    for sq in sq_specs.values():
        _, sq_ct, _ = ac_db[sq.aircraft]
        unit_records.append(build_squadron_record(sq_tmpl, sq, sq_ct))
        sq_infos.append(build_squadron_info_record(sq_info_tmpl, sq, sq_ct))

    # 3. Coordinated 2-Flight DMZ Tank-Buster + SEAD Package (Pkg 12006)
    pkg_cas_vu = 12006
    pkg_cas_cid = alloc_cid()
    viper1_vu, lobo1_vu = 20006, 20007

    fl_viper1 = _make_airborne_combat_flight(
        fl_vu=viper1_vu, pkg_vu=pkg_cas_vu, fl_cid=alloc_cid(), pkg_cid=pkg_cas_cid,
        sq=sq_specs["blue_f16"], count=2, slot_start=0, mission=15, cs_name="Viper", cs_num=1,
        loadout=lo_viper_tankbuster, spawn_grid=(502, 454), spawn_alt_ft=6500, behind_grid=(502, 442),
        ip_grid=(502, 472), target_grid=red_t1_pos, target_alt_ft=6000,
        target_vu=red_t1_vu, target_bldg=255, target_act=17, route_act=0, target_flags=0x6001,
        egress_grid=(496, 445), speed_ktas=460.0, cur_time=cur_time, loiter_min=10.0, priority=255,
        divert_ab=(wonju["vu"], wonju["grid"]),
    )
    fl_lobo1 = _make_airborne_combat_flight(
        fl_vu=lobo1_vu, pkg_vu=pkg_cas_vu, fl_cid=alloc_cid(), pkg_cid=pkg_cas_cid,
        sq=sq_specs["blue_f16"], count=4, slot_start=1, mission=12, cs_name="Lobo", cs_num=1,
        loadout=lo_viper_lobo, spawn_grid=(505, 452), spawn_alt_ft=8500, behind_grid=(505, 440),
        ip_grid=(505, 474), target_grid=red_sa3_pos, target_alt_ft=9000,
        target_vu=None, target_bldg=255, target_act=19, route_act=19, target_flags=0x6001,
        egress_grid=(508, 445), speed_ktas=460.0, cur_time=cur_time, loiter_min=10.0, priority=250,
        divert_ab=(wonju["vu"], wonju["grid"]),
    )
    unit_records.append(
        build_multi_flight_package_record(
            template_pkg=pkg_tmpl, pkg_vu=pkg_cas_vu, pkg_camp_id=pkg_cas_cid,
            team=1, flight_vus=[viper1_vu, lobo1_vu], mission=15,
            target_grid=red_t1_pos, target_vu=red_t1_vu, tot_ms=fl_viper1.tot_ms,
        )
    )
    f16_fl_ct, _, f16_fuel = ac_db["F-16CM-50"]
    unit_records.append(build_flight_record(fl_viper1, f16_fl_ct, f16_fuel, cur_time))
    unit_records.append(build_flight_record(fl_lobo1, f16_fl_ct, f16_fuel, cur_time))

    # 4. Support AWACS + Incoming Enemy Su-25 CAS & MiG-29S Top Cover
    fl_awacs = _make_orbit_flight(
        fl_vu=20008, pkg_vu=12007, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["blue_e3"], count=1, slot_start=0, mission=26, cs_name="Sentry", cs_num=1,
        loadout={}, orbit_p1=(485, 395), orbit_p2=(525, 395), alt_ft=26000, speed_ktas=340.0,
        wp_act=20, wp_ract=20, loiter_min=180.0, cur_time=cur_time,
    )
    fl_su25 = _make_airborne_combat_flight(
        fl_vu=20009, pkg_vu=12008, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["red_su25"], count=2, slot_start=0, mission=15, cs_name="Vulture", cs_num=1,
        loadout=lo_su25_cas, spawn_grid=(504, 520), spawn_alt_ft=5000, behind_grid=(504, 532),
        ip_grid=None, target_grid=blue_arm_pos, target_alt_ft=4000,
        target_vu=blue_arm_vu, target_bldg=255, target_act=17, route_act=0, target_flags=0x6001,
        egress_grid=(506, 515), speed_ktas=390.0, cur_time=cur_time, priority=240,
    )
    fl_mig29 = _make_airborne_combat_flight(
        fl_vu=20010, pkg_vu=12009, fl_cid=alloc_cid(), pkg_cid=alloc_cid(),
        sq=sq_specs["red_mig29"], count=2, slot_start=0, mission=9, cs_name="Shark", cs_num=1,
        loadout=lo_mig29s, spawn_grid=(534, 535), spawn_alt_ft=18000, behind_grid=(542, 544),
        ip_grid=None, target_grid=(504, 488), target_alt_ft=16000,
        target_vu=viper1_vu, target_bldg=255, target_act=13, route_act=0, target_flags=0x2001,
        egress_grid=(538, 540), speed_ktas=460.0, cur_time=cur_time, priority=250,
    )
    for fl in (fl_awacs, fl_su25, fl_mig29):
        fl_ct, _, fuel_w = ac_db[fl.aircraft]
        unit_records.append(build_package_record(pkg_tmpl, fl, cur_time))
        unit_records.append(build_flight_record(fl, fl_ct, fuel_w, cur_time))

    kst_min = ((cur_time // 60_000) + KTO_TIMEZONE * 60) % 1440
    kst_str = f"{kst_min // 60:02d}:{kst_min % 60:02d} KST"
    briefing = (
        f"DMZ TANK BUST ({kst_str} Golden Hour): Shred 2 T-55 battalions & convoy in Hyon-Ni "
        f"valley! Viper 1 (2x Mav/CBU-97) or Lobo 1 (4x DEAD: HARM/GBU-12/5x A-A). Watch SA-3, Su-25 & MiG-29S!"
    )
    new_cmp = replace_cmp_squadron_table(
        bytearray(cmp_raw), sq_infos, briefing=briefing, new_name=new_name,
        team_points={1: 100, 6: 60}, cur_time_ms=cur_time,
    )
    file_map[".tea"] = boost_tea_air_experience(
        file_map[".tea"], teams=(1, 6), air_exp=100, team_motto={1: briefing}
    )
    te_txt = file_map[".te"].decode("ascii", errors="replace")
    te_txt = te_txt.replace("1 25 25", "1 100 0").replace("6 0 0", "6 60 0")
    file_map[".te"] = te_txt.encode("ascii")

    write_companion_twx(bms_dir, output_path, yr, mo, dy, cur_time, weather_type=1)
    write_and_verify_tac(bms_dir, ordered, file_map, new_cmp, unit_records, new_name, output_path)


def main():
    ap = argparse.ArgumentParser(description="Build fast-action F-16CM-50 KTO Tactical Engagements.")
    ap.add_argument("--bms-dir", default=parse_te.DEFAULT_BMS_DIR, help="Falcon BMS 4.38 install directory")
    ap.add_argument(
        "--mission",
        choices=["all", "scramble", "weasel", "armor"],
        default="all",
        help="Which F-16 TE preset to build (default: all)",
    )
    args = ap.parse_args()
    bms_dir = Path(args.bms_dir)

    if args.mission in ("all", "scramble"):
        print("\n" + "=" * 72)
        build_seoul_scramble_te(bms_dir)
    if args.mission in ("all", "weasel"):
        print("\n" + "=" * 72)
        build_canyon_weasel_te(bms_dir)
    if args.mission in ("all", "armor"):
        print("\n" + "=" * 72)
        build_dmz_armor_ambush_te(bms_dir)


if __name__ == "__main__":
    main()
