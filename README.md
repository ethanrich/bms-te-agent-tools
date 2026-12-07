# Falcon BMS 4.38 Tactical Engagement (`.tac`) Toolkit

A zero-dependency Python toolkit for **inspecting**, **querying**, **synthesizing**, and **auditing** Falcon BMS 4.38 `.tac` Tactical Engagement and `.twx` weather files directly against the local BMS XML object database, `Acdata/*.txtpb` flight models, `CampObjData.XML`, and `TERRAIN_POLAK.BIL` terrain grid — without launching Falcon BMS or Mission Commander.

---

## Included Tools

| Script | Purpose |
| :--- | :--- |
| `parse_te.py` | Unpacks, decompresses, and decodes any BMS 4.38 `.tac` file and companion `.twx` weather sidecar (teams, stances, flights, loadouts, naval task forces, ground SAM/AAA battalions, squadrons; `--details` adds exact waypoints, fuel, slots, `plane_stats`, callsigns, and full `.twx` cloud/wind/temp/QNH/forecast metrics). |
| `query_bms_db.py` | Queries `Falcon4_CT/UCD/VCD/WLD/WCD.xml`, `Strings.txt`, `TERRAIN_POLAK.BIL`, `CampObjData.XML`, `Te_New_Nt.tac`, and `Data\Sim\Acdata\*.txtpb` for aircraft `CtIdx`/weights/pylons, weapon IDs, callsigns, KTO terrain elevations/mountains, all 80 KTO static airbases, coastal airbases with verified `0 ft` offshore carrier zones, carrier TaskForce `CtIdx`/rosters, and aerial refueling tanker boom/drogue capabilities. |
| `make_te.py` | Clones stock `TE_BMS_06_F-18C_QRA.tac` into a 1v1 carrier intercept TE, swapping player/enemy aircraft & validated pylon loadouts, syncing `plane_stats[4]` & `FuelWeight`, updating `.cmp` metadata & `SquadronInfo`, recompressing, and verifying. |
| `te_builder.py` | General-purpose **multi-flight TE synthesizer** (reusable Python library + CLI presets): builds arbitrary numbers of Squadrons, single- or multi-flight Packages, Flights (1–4 ship), airborne formations, multi-carrier steaming TaskForces, deployed Ground SAM/AAA Battalions, and authentic per-severity `.twx` storm weather. |
| `build_f16_tes.py` | Fast-action airborne-start **KTO F-16CM-50 TE presets** (`TE_F16_Seoul_Scramble_Furball`, `TE_F16_Canyon_Weasel_DEAD`, `TE_F16_DMZ_Armor_Ambush`) built on top of `te_builder.py`. |
| `audit_te.py` | Strict sequential (non-heuristic) byte-for-byte binary verifier that checks stream alignment across `Flight`, `Package`, `Squadron`, `TaskForce`, and `Battalion` records, `plane_stats[4]` vs `roster` (catching ghost 2D slots), unique `vu_id`/`camp_id`, non-overlapping squadron slots, bidirectional Package↔Flight links, and `.cmp` `SquadronInfo` consistency. |

---

## Quick Usage

> **Note:** All scripts default to the `BMS_DIR` environment variable (falling back to the standard Falcon BMS 4.38 install directory), or accept `--bms-dir "<path>"`.

### 1. Inspect a `.tac` + `.twx` File (`parse_te.py`)

```powershell
# Full mission breakdown + exact waypoints, fuel, slots, plane_stats, callsigns, & .twx weather metrics
python parse_te.py TE_3Carrier_Coastal_Strike --details

# Show enemy teams, flights, loadouts, and ground/SAM units only
python parse_te.py TE_3Carrier_Coastal_Strike --enemies-only

# Machine-readable JSON output (includes full decoded .twx weather object)
python parse_te.py TE_3Carrier_Coastal_Strike --json
```

### 2. Query Aircraft, Weapons, Carriers, Tankers, Terrain, Callsigns, & Coastal Airbases (`query_bms_db.py`)

```powershell
# Look up F/A-18E CtIdx values, weights, and legal A/A pylon weapons
python query_bms_db.py --aircraft "F/A-18E"

# Show every allowed store on every pylon (including A/G JDAMs, JSOWs, HARMs, ECM pods)
python query_bms_db.py --aircraft "F/A-18F" --all-weapons

# Search weapon IDs & callsign IDs
python query_bms_db.py --weapon "GBU-31"
python query_bms_db.py --callsign "Texaco"

# Query KTO terrain elevations, top mountain ranges, and all 80 static airbases
python query_bms_db.py --terrain 509,584
python query_bms_db.py --find-mountains
python query_bms_db.py --airbases

# Find coastal enemy (Team 6) airbases with verified 0 ft open sea 80 NM offshore
python query_bms_db.py --coastal-airbases --team 6 --distance-nm 80

# List all Carrier / LHD Naval TaskForces (CtIdx, ship counts, exact hex rosters)
python query_bms_db.py --carriers

# List all aerial refueling tankers (boom vs drogue service, TACAN type, speed/alt)
python query_bms_db.py --tankers
```

### 3. Build Custom Tactical Engagements (`make_te.py` & `te_builder.py`)

All builders rely solely on stock Falcon BMS 4.38 KTO template files (`TE_BMS_06_F-18C_QRA.tac`, `TE_BMS_01_Low_Level.tac`, `TE_BMS_03_F-16_DEAD.tac`, and stock `.twx` weather presets `TE_BMS_02_F-15C_Defense.twx`, `TE_BMS_01_Low_Level.twx`, `TE_BMS_06_F-18C_QRA.twx`, and `TE_BMS_00_Benchmark_Test.twx`).

```powershell
# 1v1 Carrier QRA Intercept: F/A-18E (10x AIM-120C, 4x AIM-9X, 480gal) vs 1x J-16 100 NM WNW
python make_te.py --name TE_Super_Hornet_1v1_Intercept

# Carrier Landing Practice: Solo F/A-18E airborne 5 NM astern of steaming CVN-71, 30 min before sunset
python te_builder.py carrier-landing --name TE_Super_Hornet_Carrier_Landing --time sunset-30 --date 2026-12-03

# Massive 24v24 Guns-Only Mountain Dogfight at High Noon (ACE AI, 1-to-1 INTERCEPT pairing, inert CATM-9X anti-Winchester)
python te_builder.py mountain-dogfight --name TE_24v24_Mountain_Guns_Only --time noon --date 2025-06-15 --commit-mode catm

# 3-Carrier 80 NM Coastal Airbase Strike in Very Inclement Storm Weather (CVN-71/70/65, 36 Super Hornets + Growlers/E-2C/MH-60R/KC-10 vs Kalma AB)
python te_builder.py carrier-strike --name TE_3Carrier_Coastal_Strike --distance-nm 80 --time 11:00 --weather 3 --temp 8

# Fast-Action KTO F-16CM-50 TEs (Seoul BVR Scramble, Changjin Canyon Wild Weasel DEAD, Golden-Hour DMZ Armor Ambush)
python build_f16_tes.py --mission all
```

### 4. Strict Binary Audit (`audit_te.py`)

```powershell
python audit_te.py TE_Super_Hornet_1v1_Intercept TE_Super_Hornet_Carrier_Landing TE_24v24_Mountain_Guns_Only TE_3Carrier_Coastal_Strike
```

---

## Python Library & Function Reference

When scripting custom TEs or building new mission presets, import directly from these modules rather than re-implementing binary serialization:

### `te_builder.py` — Core Synthesis API
| Function / Dataclass | Purpose |
| :--- | :--- |
| `WaypointSpec`, `FlightSpec`, `SquadronSpec` | Typed dataclasses describing waypoints, flights, and squadrons. |
| `USN_CVN_CSGS`, `KTO_AIRBASES`, `CALLSIGNS` | Verified lookup dicts for US CVN `CtIdx`/rosters, KTO airbase `VU_ID`/grids, and `Strings.txt` callsign IDs. |
| `solar_sunset_utc_ms(year, month, day, lat, lon)` | Exact NOAA solar sunset calculation in UTC ms. |
| `parse_time_spec_utc_ms(time_spec, year, month, day)` | Converts `'noon'`, `'sunset-30'`, `'HH:MM'` (local KST), or `'HH:MMZ'` (UTC) into `.cmp` `CurrentTime` (UTC ms). |
| `set_cmp_current_time(cmp_raw, new_time_ms)` | Updates `.cmp` `+0` `CurrentTime` and all matching event/news-log timestamps (`2100..3000`). |
| `write_companion_twx(bms_dir, output_tac, year, month, day, time_ms, weather_type, inclement_temp_c, cloud_base_ft, lock_forecast)` | Clones the matching stock `.twx` preset (`0=SUNNY`..`3=INCLEMENT` using carrier-safe `TE_BMS_07_Deep Strike.twx`), patches date, UTC time (`+16` & `+244`), both `wtype` fields (`+20` & `+24`), optional 6-step forecast lock (`+248..+288`), optional cloud base (`+52/+184/+652`), and storm temp (`+708`). |
| `compass_dir(dx, dy)` / `travel_time_ms(p1, p2, speed_ktas)` | Converts grid deltas to Falcon 4 `CampaignDirection` (`0..8`) and computes leg travel time in ms. |
| `encode_waypoint(wp)` | Serializes a BMS 4.38 variable-length `WayPointClass` record (with 5-slot 45-byte target block and/or 4-byte `depart_ms`). |
| `compute_flight_roster_and_slots(count, slot_start)` | Computes packed 2-bit `UnitClass.roster` and `FlightClass.slots[4]` for 1..4 ship flights. |
| `build_flight_record(spec, fl_ct_idx, fuel_weight, cur_time_ms)` | Synthesizes a byte-exact `FlightClass` record with synced `plane_stats[4]` (preventing ghost 2D slots). |
| `build_multi_flight_package_record(template_pkg, pkg_vu, pkg_camp_id, team, flight_vus, mission, target_grid, target_vu, tot_ms)` | Builds a `final=1` `PackageClass` record (`74 + 1 + n_el*8 + 72` bytes) linking 1..N coordinated flights (Strike + Escort + SEAD/ECM) with exact `tail72` offsets. |
| `build_package_record(template_pkg, spec, cur_time_ms)` | Convenience wrapper around `build_multi_flight_package_record` for single-flight packages. |
| `build_squadron_record(template_sq, spec, sq_ct_idx)` | Builds a 1696-byte `SquadronClass` record, upgrading all 48 `PilotClass` records (`+1095`, stride `10`, `+2`) to `pilot_skill` (`0..4`, `4 = ACE`). |
| `build_squadron_info_record(template_sq_info, spec, sq_ct_idx)` | Builds a 196-byte `.cmp` `SquadronInfo` record (syncing world feet, `vu_id`, `CtIdx`, and duplicate `camp_id` at `+18` & `+112`). |
| `build_taskforce_record(template_tf, tf_ct_idx, vu_id, camp_id, team, grid, roster, waypoints, cur_wp)` | Builds a stationary (76B) or steaming (`add_taskforce_waypoints`) Naval `TaskForceClass` for any CVN CSG. |
| `build_battalion_record(template_bat, vu_id, camp_id, team, grid, assigned_obj_vu, cur_time_ms)` | Clones a Ground SAM/AAA `Battalion` template into a clean deployed stationary 115-byte record (`n_wp=0`, synced `assigned_obj_vu` & `last_move`). |
| `boost_tea_air_experience(tea_bytes, teams, air_exp, team_names, team_motto)` | Updates `TeamClass` records in `.tea`: `+38` `airExperience` (`0..100`), `+445` `teamName[20]` (Tacview `Coalition`), and `+465` `teamMotto[200]` (TE briefing copy preserved across Auto Save). |
| `replace_cmp_squadron_table(cmp_raw, new_sq_infos, briefing, new_name, team_points, cur_time_ms)` | Replaces `.cmp` metadata, team strengths, and trailing `SquadronInfo` table cleanly. |
| `extract_template_records(tac_path, bms_dir)` | Extracts raw `.cmp`, `.uni` templates (`Package`, `Squadron`, `units_by_vu`), and `SquadronInfo` from any stock `.tac`. |
| `write_and_verify_tac(...)` | LZSS-compresses `.cmp`/`.uni`, packs `.tac`, writes to disk, and round-trip verifies via `parse_te.parse_tac()`. |
| `build_carrier_landing_te(...)`, `build_mountain_dogfight_te(...)`, `build_carrier_strike_te(...)` | High-level mission preset builders exposed via CLI subcommands. |

### `parse_te.py`, `query_bms_db.py`, `make_te.py`, `audit_te.py`
- `parse_te.py`: `f4_lzss_expand`, `unpack_tac`, `load_bms_db`, `decode_twx`, `decode_flight_waypoints`, `parse_tac`, `print_report`.
- `query_bms_db.py`: `load_wld`, `get_aircraft_hardpoints`, `find_aircraft_records`, `query_callsigns`, `get_kto_elevation_ft`, `find_kto_mountains`, `query_kto_airbases`, `query_coastal_airbases`, `query_carrier_taskforces`, `query_tankers`.
- `make_te.py`: `f4_lzss_compress_literal`, `unpack_tac_ordered`, `pack_tac`, `find_unit_headers`, `resolve_exact_aircraft`, `get_aircraft_fuel_weight`, `validate_loadout`, `set_null_terminated_field`.
- `audit_te.py`: `audit_tac(tac_path, bms_dir) -> list[str]`.

---

## Falcon BMS 4.38 `.tac` & `.twx` Binary Format Discoveries

### 1. `.tac` Archive Container (Reading & Packing)
A Falcon BMS `.tac` file (in `<BMS_DIR>\Data\Campaign\`) is a binary archive containing 10 embedded sub-files (`.te`, `.cmp`, `.obd`, `.uni`, `.tea`, `.evt`, `.plt`, `.pst`, `.pol`, `.ver`):
- Bytes `0..3` (`<I`): `table_off`, byte offset of the file table at the end of the archive.
- Bytes `4..table_off`: concatenated raw payloads of each embedded file.
- At `table_off`: `num_files` (`<I`), followed by `num_files` entries of:
  `[name_len: u8] [name: ASCII] [offset: u32] [size: u32]`.
- Every embedded filename in the table uses the new TE stem (e.g., `TE_3Carrier_Coastal_Strike.cmp`) while preserving original sub-file order.

### 2. Falcon 4 / BMS LZSS Compression & Decompression
Both `.cmp` and `.uni` use Falcon 4's byte-aligned LZSS variant:
- `.cmp` header: `[compressed_size: u32] [uncompressed_size: u32]` (8 bytes), followed by the LZSS stream.
- `.uni` header: `[compressed_size: u32] [num_units: u16] [uncompressed_size: u32]` (10 bytes), followed by the LZSS stream.
- **Decompression parameters**: 4096-byte zero-initialized ring buffer (`cur = 1`), 1-byte flag mask consumed **LSB-first** (`1` = literal byte, `0` = 2-byte big-endian backreference `length = ((v >> 12) & 0xF) + 2`, `pos = v & 0xFFF`).
- **Recompression (Literal-Block Encoding)**: Writing `0xFF` before every 8 raw bytes produces a 100% compliant Falcon 4 LZSS stream (~12.5% size overhead, zero ring-buffer edge cases).

### 3. `.cmp` Internal Layout, Time-of-Day (UTC vs KST), & `SquadronInfo` Table
- **`+0` (`u32`): `CurrentTime` in UTC (Zulu) milliseconds — NOT local time!**
  - Verified from BMS 4.38.2 Tacview ACMI telemetry and `Data\Terrdata\korea\weather\Weather.ini` (`TimeZone 9`, `Latitude 37`, `Longitude 126`):
    - **KST Local Time = `CurrentTime (UTC) + 9 hours`**.
    - Example: `CurrentTime = 7,200,000 ms` (`02:00Z`) = **`11:00 KST`**.
    - Example: `CurrentTime = 10,800,000 ms` (`03:00Z`) = **`12:00 KST` (High Noon)**.
    - Example: `CurrentTime = 31,260,000 ms` (`08:41Z`) = **`17:41 KST`** — **38 minutes AFTER sunset (dark night)** in the Hamgyong Mountains on Dec 3 (`sunset = 08:03Z / 17:03 KST`).
  - `CurrentTime` is also duplicated in the `.cmp` campaign news log timestamps (`+2124, +2193, ...`); update all matching occurrences when changing mission time.
- `+24..+55` (`8x u32`): Team point / strength slots (`0..7`).
- `+352`: Player team name (null-terminated ASCII).
- `+372`: Mission briefing string (null-terminated ASCII; **strictly max 255 bytes** including null terminator).
- `+1950`: Theater name (`korea`). `+1990`: Template (`te_new_nt`). `+2030`: Save name (`char[40]`, max 39 ASCII chars).
- **Trailing `SquadronInfo` table** (ends **17 bytes** before `.cmp` EOF):
  - `[num_squadrons: u16]` followed by `num_squadrons` × **196-byte** records, followed by a 17-byte trailer.
  - Key fields in each 196-byte `SquadronInfo` record:
    - `+0` (`f32, f32`): World position `(North_ft, East_ft)` = `(grid_y * 3280.84, grid_x * 3280.84)`.
    - `+8` (`u32, u32`): Squadron `VU_ID` (`num`, `creator`).
    - `+16` (`u16`): `descriptionIndex` = Squadron `CtIdx`.
    - `+18` (`u16`): `camp_id` (**also duplicated at `+112` (`u16`)!**).
    - `+25` (`u8`): `currentStrength` (aircraft count). `+26` (`u8`): `country` (Team ID).
    - `+27..+66` (`char[40]`): Airbase / Squadron display name.
  - **Multi-squadron player selection**: Adding multiple Squadrons on Team 1 to both `.uni` and `.cmp` `SquadronInfo` (each owning its own Flights) lets the player freely choose between aircraft types or carriers (e.g., F-16 vs F/A-18E, or CVN-71 vs CVN-70 vs CVN-65) in the 2D TE UI.
  - **Parser pitfall**: Always scan `n_sq >= 1` (up to `63`) and verify `first_vu` (`1000 <= vu < 1_000_000`) when locating the `SquadronInfo` count at `len(cmp) - 17 - 2 - n_sq * 196` — checking `n_sq == 0` first false-matches the zero-padded tail of the last `SquadronInfo` record!

### 4. Companion `.twx` Weather Sidecar (728 Bytes, `ver = 8`)
Without a `.twx` sidecar, BMS defaults the calendar date to the PC's current date (causing unexpected seasonal sunrise/sunset shifts). **Crucial rule:** Never merely overwrite byte `+20` on a sunny `.twx` template — clone a stock `.twx` template matching the target weather class so every cloud layer, density, wind profile, pressure, and forecast entry is genuine:

| Weather Type | Stock BMS 4.38 Template | Cloud Base / Tops | Cover | QNH | Forecast |
| :---: | :--- | :---: | :---: | :---: | :--- |
| `0` (**SUNNY**) | `TE_BMS_02_F-15C_Defense.twx` | `5,000 / 34,000 ft` | `55%` | `1020 hPa` | Sunny |
| `1` (**FAIR**) | `TE_BMS_01_Low_Level.twx` | `5,000 / 28,000 ft` | `55%` | `1013 hPa` | Fair → Sunny |
| `2` (**POOR**) | `TE_BMS_06_F-18C_QRA.twx` | `4,000 / 25,000 ft` | `89%` | `1005 hPa` | Poor → Sunny |
| `3` (**INCLEMENT**) | `TE_BMS_07_Deep Strike.twx` | **`1,200–3,000 / 25,000 ft`** | **`99%`** | **`994 hPa`** | **All 6 steps lockable to `INCLEMENT`** |

> **Carrier Storm Caution:** Stock `TE_BMS_00_Benchmark_Test.twx` uses a `952 hPa` extreme typhoon low that generates violent `±1.9°` carrier roll/pitch swells on the very first 3D frame. For carrier-deck operations in severe inclement weather, clone stock `TE_BMS_07_Deep Strike.twx` (`994 hPa`, `99%` overcast, rain/lightning, carrier-tested by BMS devs), lock all 6 forecast slots (`+248..+288`) to `3 = INCLEMENT`, and lower the stratus base (`+52`, `+184` float `-base`, `+652`) to `1,200 ft`.

Key verified binary offsets inside the 728-byte `ver = 8` `.twx` file:
- `+0..+28` (`7x u32`): `(version=8, year, month, day, time_ms_utc, weather_type, weather_type_2)`. Always patch **both `+20` and `+24`**!
- `+48` (`i32`): cloud ceiling (`45000` ft in storm), `+52` (`i32`): stratus base (`1000` ft in `TE_BMS_00`), `+60` (`i32`): storm tops (`42000` ft).
- `+84` (`f32`): clear-sky factor (`0.0` in storm), `+88` (`f32`): cloud density/cover (`0.99` in storm), `+92` (`f32`): overcast top float (`45000.0`), `+100/+104/+108` (`3x f32`): cloud layer densities (`0.941`).
- `+184..+196` (`4x f32`): altitude layer floats (`-base`, `-ceil`, `+top`, `+top+6000`).
- `+244` (`u32`): secondary UTC timestamp (patch alongside `+16`).
- `+248/+256/+264/+272/+280/+288` (`i32`): 6-step forecast weather states (interleaved with forecast timestamps at `+252/+260/+268/+276/+284`). In `TE_BMS_00_Benchmark_Test.twx`, all 6 slots are `3` (`INCLEMENT`), so severe storm conditions never clear up.
- `+296` (`i32`): wind heading in degrees (`0` = `000°` North wind — steam carriers `BRC 000°` directly into the wind!). `+300` (`i32`): surface wind base (`5 kt`). `+340..+376`: altitude/gust wind speed table (up to `50 kt` in `TE_BMS_00`).
- `+696..+712` (`4x i32`): temperatures (°C) for `[SUNNY, FAIR, POOR, INCLEMENT]`. In `TE_BMS_00_Benchmark_Test.twx` (Feb 24), `+708 = -6`°C (snow); patching `+708 = +8`°C produces warm-front **pouring rain & thunderstorms**.
- `+712..+728` (`4x i32`): barometric pressures (hPa) for `[SUNNY, FAIR, POOR, INCLEMENT]` (`(1020, 1013, 1005, 952)` in `TE_BMS_00` — deep cyclonic storm!).

### 5. Exact Byte-for-Byte `.uni` Unit Layouts

#### Common 74-byte `UnitClass` Header
- `+0` (`u16`) & `+10` (`u16`): `entity_type = CtIdx + 100`.
- `+2` (`u32, u32`): `VU_ID` (`num`, `creator`).
- `+12` (`i16, i16, f32`): Grid `(x, y)` and altitude `z = -altitude_ft`.
- `+28` (`u8`): `owner` (Team ID `0..7`).
- `+29` (`u16`) & `+68` (`u16`): `camp_id` (duplicated! Allocate `>= 7001` in KTO to guarantee zero collision with all 5,998 static objectives in `Te_New_Nt.tac`, whose max `camp_id` is `6929`).
- `+35` (`u32`): `roster` — 16 packed 2-bit slots (`0..3` active vehicles/aircraft per slot).
- `+39` (`u32`): `unit_flags`:
  - `0x00101080`: Active combat/takeoff Flights (deck/runway launches & active intercepts)
  - `0x00100080`: Airborne on-station orbits (`AWACS`, `TANKER`, `BARCAP`, `PATROL`)
  - `0x00100020`: Stationary Naval TaskForce; `0x00104060` + byte `+63 = 0x0B`: Steaming Naval TaskForce
  - `0x00100028` / `0x00100428`: Ground SAM / AAA Battalions
- `+66` (`u16`): `current_wp` (1-indexed next waypoint!).
- `+72` (`u16`): `num_waypoints`, followed immediately at `+74` by the `WayPointClass` stream.

#### Exact BMS 4.38 `WayPointClass` Record (Variable Length) & Mission Action Matrix
Each waypoint starts with `haves: u8`, then 17 fixed bytes:
`GridX(i16), GridY(i16), GridZ_10ft(i16), Arrive_ms(u32), Action(u8), RouteAction(u8), Formation(u8), Flags(u32)`:
- If `haves & 0x02`: **45 bytes** = 5 precision target slots of `(TargetVU_num: u32, TargetVU_creator: u32, TargetBuilding: u8)` (BMS 4.38 expanded Falcon 4's original 1-slot target to 5 slots!).
- If `haves & 0x01`: **4 bytes** = `Depart_ms(u32)` (loiter/CAP/AWACS/Tanker/ECM station departure time).
- Key formations: `0x41 = Wedge`, `0x80 = Finger Four / Combat Spread`.

Empirically verified **Mission ↔ Waypoint Action & Flag Matrix** (scanned from stock BMS 4.38 `.tac` binaries):

| Mission (`id`) | Primary WP `action` | `route_action` | Typical `flags` | Target Link (`target_vu`, `bldg`) |
| :--- | :---: | :---: | :---: | :--- |
| `BARCAP` / `BARCAP2` (`1` / `2`) | `12` | `0` | `0x6021` → `0x2061` | None (racetrack orbit + `depart_ms`) |
| `INTERCEPT` (`9`) | `13` | `0` | `0x2001` | `(enemy_flight_vu, 255)` |
| `ESCORT` (`10`) | `10` | `10` | `0x6001` | None (or sweep/cover strike route) |
| `SEAD_STRIKE` (`11`) | `14` | `0` | `0x2001` | `(sam_battalion_vu, 255)` |
| `SEAD_ESCORT` (`12`) | `19` | `19` | `0x6001` | None (suppression along ingress/target) |
| `STRIKE` / `DEEP_STRIKE` (`15` / `16`) | `17` | `0` | `0x2001` / `0x6001` | `(objective_vu, bldg_idx or 255)` |
| `AWACS` (`26`) | `20` | `20` | `0x6021` → `0x2061` | None (orbit + `depart_ms`) |
| `TANKER` (`28`) | `24` | `24` | `0x6021` → `0x2061` | None (orbit + `depart_ms`) |
| `ECM` (`31` — note `27` is `JSTAR`!) | `26` | `26` | `0x2021` → `0x2061` | None (standoff orbit + `depart_ms`) |
| `ASHIP` (`36`) | `15` | `0` | `0x6001` | `(taskforce_vu, 255)` |
| Takeoff / Land / Divert | `1` / `7` / `7` | `0` / `0` / `7` | `0x104080` (live) / `0x100080` (past) / `0x202900` / `0x0D00` | `(airbase_or_cvn_vu, 255)` |

#### Exact `FlightClass` Post-Waypoint Body (`50 + 1 + 48*N + 7 + 75` bytes)
1. **50-byte post-waypoint block**:
   - `+0` (`f32`): `pos_z = -altitude_ft` (must match header `z`!).
   - `+4` (`u32`): `fuel_burnt` (lbs already burned — subtract from `FuelWeight` to control exact spawn fuel, e.g., `8,000 lbs` trap weight on F/A-18E!).
   - `+8` (`4x u32`): `fuel[0..3]` (internal `FuelWeight` in lbs from `Falcon4_VCD.xml`).
   - `+24` (`4x u16`): `laser_code[0..3]` (`1688`).
   - `+32` (`4x u32`): `last_move` (`CurrentTime`), `last_combat` (`0`), `time_on_target`, `mission_over_time`.
   - `+48` (`u16`): `mission_target`.
2. **Loadout block**: `[num_loadouts: u8]` followed by `num_loadouts` × 48 bytes (`WeaponID[16]: u16` + `WeaponCount[16]: u8`).
3. **7-byte mission block**: `mission(u8), old_mission(u8), last_dir(u8), priority(u8), mission_id(u8), eval_flags(u8), mission_context(u8)`.
   - `last_dir`: `0=N, 1=NE, 2=E, 3=SE, 4=S, 5=SW, 6=W, 7=NW, 8=Here (on ground/carrier)`.
4. **75-byte tail** (starting at `pidx` = Package `VU_ID`):
   - `+0` (`u32, u32`): `package_vu`. `+8` (`u32, u32`): `squadron_vu`. `+16` (`u32, u32`): `requester_vu`.
   - `+24..+27`: `slots[4]` — distinct 2-bit slot indices reserved from parent Squadron's `roster` (`255` = unused). A 4-ship uses 2 slots of 2 aircraft (e.g. `[0, 1, 255, 255]` with `roster = 0x0000000A`, next 4-ship `[2, 3, 255, 255]` with `roster = 0x000000A0`).
   - `+28..+31`: `pilots[4]` (`255` = auto-assign).
   - `+32..+35`: **`plane_stats[4]`** — `4` (`AIRCRAFT_AVAILABLE`) for active slots, `0` (`AIRCRAFT_NOT_ASSIGNED`) for empty slots! **Bug note:** If `plane_stats[1]` is left at `4` on a 1-ship flight (`roster = 0x1`), BMS's 2D UI shows a ghost `#2` slot that bounces you back to 2D if selected. Always set `plane_stats = [4]*count + [0]*(4-count)`.
   - `+36..+39`: `player_slots[4]` (`255`). `+40`: `last_player_slot` (`4`).
   - `+41`: `callsign_id` (`Strings.txt` ID = `2000 + callsign_id`, e.g., `16 = Viper`, `25 = Hornet`, `18 = Mako`, `30 = Vulture`, `143 = Texaco`, `145 = Chalice`, `148 = Magic`).
   - `+42`: `callsign_num` (`1..9`). `+43..+74`: 32 trailing bytes.

#### Airborne Spawn Mechanics
To spawn any flight already airborne at `CurrentTime` with an exact heading and airspeed:
1. Set header `(x, y)` to spawn grid, `z = -alt_ft`, `post_wp.pos_z = -alt_ft`, `last_move = CurrentTime`, and `last_dir = 0..7` (not `8`).
2. Put `WP1` (Takeoff, `flags = 0x100080`, NOT `0x104080`) and `WP2` (a push point directly behind spawn) at timestamps `< CurrentTime`.
3. Set `current_wp = 3` (or `2` for orbits starting on station at `+0.0m`), with the next WP directly ahead along your desired heading and `Arrive_ms = CurrentTime + (distance_nm / target_ktas) * 3_600_000`. When BMS deaggregates the flight into 3D, it points nose-on toward `current_wp` at the exact implied speed!

#### `PackageClass`, `SquadronClass`, `TaskForceClass`, & `BattalionClass`
- **Multi-Flight `PackageClass` (`74 + 1 + 8*n_el + 72` bytes when `final=1`)**:
  - 74-byte header (`CtIdx = 430`) + `n_el(u8)` + `n_el` × `flight_vu(u32, u32)` + **72-byte tail** (`tail[45] = mission(u8)`, `tail[49:57] = tgt_vu(u32, u32)`, `tail[57:65] = req_tgt_vu(u32, u32)`, `tail[65:69] = tot_ms(u32)`, `tail[69:72] = 00 ff 00`).
  - Verified against stock `TE_BMS_06_F-18C_QRA.tac` (`155` bytes for 1 flight, `163` bytes for 2 flights) and `TE_BMS_01_Low_Level.tac`. Note: `final=0` planning packages (such as `Pkg 12009` in `TE_BMS_07_Deep Strike.tac`, 317 bytes) append extra planning/request structs; synthesizing `final=1` multi-element packages is compact, strictly auditable, and cleanly groups Strike + Escort + SEAD/ECM flights into one ATO package.
- **`SquadronClass` (1696 bytes)**:
  - 74-byte header + stores + **48-pilot table starting at `+1095` (stride `10`, byte `+2 = pilot_skill_and_rating`: `0x04 = ACE`, `0x03 = Veteran`; note `TE_BMS_01_Low_Level` defaults to `40..42` = Recruit/Cadet/Rookie!)** + **`airbase_vu` (`u32, u32`) at `+1639`** + `specialty` (`0 = General/Carrier`, `1 = Air-to-Air Fighter`) at `+1655`.
  - **Roster slot capacity pitfall:** A 2-ship flight (`count=2`, `slot_start=0`) reserves `2` aircraft (`0b10`) in slot `0`. Never give its parent squadron `roster = 0x00000055` (`1` aircraft per slot)! Use `0x000000AA` (`2` per slot) for 2-ship/4-ship squadrons and `0x00000055` for 1-ship (`E-2C`, `KC-10`) squadrons.
  - **Multi-squadron carrier ops (verified in stock `Save0.cam`):** A single US Nimitz-class CVN hosts up to **7 squadrons** simultaneously (`F/A-18E`, `F/A-18F`, `EA-18G`, `E-2C`, `MH-60R`, all `specialty = 0`). Stagger deck takeoffs by 3–5 minutes per flight per carrier and start earliest launches at `>= T + 18m` so cold-and-dark Ramp Start players have full startup time without missing launch.
- **`BattalionClass` (`Domain = 3, Type = 1`; 115 bytes deployed with `n_wp = 0`)**:
  - 74-byte `UnitClass` header + waypoints + **41-byte ground tail**:
    - `tail+3` (`u32, u32`): `assigned_obj_vu` (parent airbase or objective `VU_ID`).
    - `tail+11` (`u32`): `last_move` (`CurrentTime`).
    - `tail+35..38`: `64 00 64 00` (`supply = 100, fatigue = 0, morale = 100`).
  - Verified stock Team 6 SAM/AAA templates in `TE_BMS_03_F-16_DEAD.tac`: `SA-10 (S-300P)` (`ct=799`, `vu=8005`), `SA-3 (S-125)` (`ct=2182`, `vu=8006`), `AAA` (`ct=520`, `vu=8007`).
  - **Terrain check rule:** Always inspect `TERRAIN_POLAK.BIL` around coastal peninsulas before placing SAM sites (e.g., Kalma Airport `(509, 584)` has water `0 ft` immediately North at `y >= 586`; high-ground ridges sit South/SW at `(505, 582)` `599 ft` and `(513, 580)` `103 ft`).
- **`TaskForceClass` (`Domain = 4, Type = 1`; `76 + 18*n_wp` bytes) — Critical Carrier Deck Physics Rule**:
  - 74-byte header + `n_wp` × 18-byte waypoints (`haves = 0x0`) + 2-byte supply trailer (`0x00, 0x64`).
  - **CRITICAL FOR CARRIER DECK TAKEOFFS (verified via BMS 4.38.2 Tacview ACMI telemetry):**
    - Every stock BMS 4.38 carrier takeoff/recovery TE (`TR_BMS_23_CarrierTakeOff.trn`, `TR_BMS_24_Case1_Recovery.trn`, `TR_BMS_25_Case3_Recovery.trn`, `TE_BMS_06_F-18C_QRA.tac`, `TE_BMS_07_Deep Strike.tac`, `Save0.cam`) uses a **76-byte `n_wp = 0` TaskForce** (`uflags = 0x00100020`, `orders = 0x00`, `cur_wp = 0`, `z = -0.0`).
    - With `n_wp = 0`, BMS's 3D Naval Ops engine spawns the carrier at `0.0 kt` and smoothly accelerates it up to `~19.3 kt` while turning into the wind — keeping parked player aircraft rigidly attached to the deck while chained, rotating lock-step with the ship, and allowing normal unchocking, taxiing, and catapult launch.
    - **Pitfall:** Injecting active moving waypoints (`n_wp = 2, cur_wp = 2, uflags = 0x00104060, orders = 0x0B`) on a carrier hosting deck-spawned player flights causes the carrier to spawn **already moving at `20.0 kt` at `t + 0.3s`** perpendicular to the parked jet's nose (`-112°`). In 3D rigid-body gear physics (`AirframeClass`), that instantaneous `20 kt` broadside impulse slams the player aircraft `-13.9°` in roll, collapses/breaks landing-gear deck attachment (`AOA = ±90°`, heading snaps/freezes), makes throttle/brakes/NWS unresponsive, and causes the carrier to slide right out from underneath the jet until it falls off the stern! (AI wingmen use `SimpleModel` rails and mask the bug.) Reserve `add_taskforce_waypoints` strictly for airborne-spawn recovery practice (`carrier-landing`), and **always pass `waypoints=None`** (`76B`, `n_wp = 0`) for any carrier with deck launches!
  - Space multiple carriers ~4.5–5 NM (`8–9 km`) apart in verified `0 ft` open sea for clean simultaneous ops.
  - Verified US Navy CVN CSGs: **`CVN-71 USS Theodore Roosevelt`** (`ct=1767`, 10 ships, `roster=0x00055555`), **`CVN-70 USS Carl Vinson`** (`ct=2155`, 10 ships, `roster=0x00055555`), **`CVN-65 USS Enterprise`** (`ct=2279`, 9 ships, `roster=0x00015555`).
- **`.tea` (`TeamClass`) Coalition Names (`Coalition` in Tacview / BMS Companion), Briefing Motto, & `airExperience`**:
  - Verified exact `TeamClass` offsets relative to each team's repeated `entity_type` (`idx`):
    - `+38` (`u8`): `airExperience` (`0..100`, default `80 = 0x50`; set to `100 = 0x64` for peak AI aggressiveness).
    - `+445` (`char[20]`): `teamName` — **emitted directly as `Coalition=...` in Falcon BMS's live Tacview stream (consumed by BMS Companion!)**.
    - `+465` (`char[200]`): `teamMotto` — duplicate TE briefing preserved when BMS writes `Auto Save.tac`.
  - **Template Pitfall (BMS Companion Friend/Foe Color Flip):** Stock `TE_BMS_03_F-16_DEAD.tac` and `TE_BMS_06_F-18C_QRA.tac` name Team 1 `"PILOTS"` and Teams 2–7 **all `"---"`** in `.te` and `.tea`. That causes allied Team 2 (`ROK`) and enemy Team 6 (`DPRK`) to share the literal placeholder coalition `"---"` while Team 1 uses non-standard `"PILOTS"`, causing external live-map tools like BMS Companion to intermittently flip hostiles blue or mark all friendly units red (`HOST`) whenever ownship lock drops or falls back to coalition matching. **Always use `TE_BMS_01_Low_Level.tac` as the base `.tac` template** (proper KTO coalitions: `1=U.S.`, `2=ROK`, `3=Japan`, `4=Russia`, `5=PRC`, `6=DPRK`, `7=NATO`) and only borrow unit templates (SAM `Battalion`, CVN `TaskForce`) from `TE_BMS_03` / `TE_BMS_06`!
  - In Falcon BMS TE mode, `FlightClass::HasWeapons()` scans external pylons `1..15` (skipping `HP 0` internal gun) and 3D `DigitalBrain` checks missile range at BVR distance. Slick 0-missile `SWEEP` flights at 30 NM immediately call `AbortFlight()` (`cur_wp = WP_LAND`) and execute 180° `Separate()` bugouts.
  - `te_builder.py mountain-dogfight` solves this via: (1) all 48 pilots `ACE (0x04)` + `.tea` `airExperience = 100`, (2) full internal fuel (`fuel_burnt = 0`), (3) 1-to-1 `INTERCEPT` (`mission = 9`, `act = 13`, `priority = 255`) pairing, and (4) **`--commit-mode catm` (default, verified in-game):** wingtip inert non-lethal **`CATM-9X` (`W#766`, `IsCATM 1`, `Strength = 0`, `DamageType = 10`)** which prevents 30 NM Winchester RTB while keeping combat strictly guns-only (optional `--commit-mode rear-ir` mounts 1950s rear-aspect `AIM-9B`/`AA-2C`).
- **Probe-and-Drogue Tanker Compatibility (`Data\Sim\Acdata\*.txtpb`)**:
  - `F/A-18E`, `F/A-18F`, and `EA-18G` declare `receiver_refuel_service: REFUEL_DROGUE`.
  - Compatible US tankers: **`KC-10`** (`tanker_refuel_service: REFUEL_BOTH`, `tacan_type: TACAN_TANKER`, `256,000 lbs`, `270 kts @ 20,000 ft`), **`KC-135R`** (`REFUEL_BOTH`, `203,000 lbs`), and **`KC-130`** (`REFUEL_DROGUE`, 2 baskets, `66,190 lbs`).

---

## KTO Geography, Terrain, & Reference IDs

- **Grid scale**: `1 grid cell = 1 km ≈ 0.539957 NM` (`5 NM ≈ 9.3 cells`, `30 NM ≈ 55.6 cells`, `80 NM ≈ 148.2 cells`, `100 NM ≈ 185.2 cells`).
- **Terrain elevations**: `<BMS_DIR>\Data\Terrdata\korea\terrain\TERRAIN_POLAK.BIL` is a `1024×1024` little-endian `int16` elevation grid in feet with `row = 1023 - grid_y`.
  - **Yellow Sea (West Coast Carrier Ops)**: `x = 310, y = 310..415` is `0 ft` (open ocean).
  - **Sea of Japan (East Coast Multi-Carrier Ops)**: `x = 515..700, y = 550..665` is `0 ft` open ocean — `(660, 584)` sits **79.9 NM East of the Wonsan/Kalma coastline `(512, 584)`** and **81.5 NM East of Kalma Airport (ZKWS) `(509, 584)`**.
  - **Hamgyong / Nangnim Mountain Range** (`x = 505..535, y = 710..790`): average `4,869 ft MSL`, valleys to `829 ft`, peaks up to **`7,999 ft MSL`** — ideal for high-relief mountain dogfights at `15,000–18,000 ft MSL`.
- **Verified KTO Airbases (`Te_New_Nt.tac` + `CampObjData.XML` — use `query_bms_db.py --airbases` for all 80)**:
  - Team 1 (U.S.): `Osan AB (RKSO)` (`vu=1395`, `469,354`), `Gunsan AB (RKJK)` (`vu=998`, `432,224`)
  - Team 2 (ROK): `Gangneung AB (RKNN)` (`vu=934`, `638,429`), `Yangyang Intl (RKNY)` (`vu=2244`, `614,463`)
  - Team 6 (DPRK): `Kalma Airport (ZKWS)` (`vu=967`, `509,584`, `15 ft` coastal peninsula), `Sondok Airbase` (`vu=972`, `509,650`), `Iwon Airbase` (`vu=965`, `615,718`), `Sunan Intl (ZKPY)` (`vu=1202`, `353,593`), `Kuum-Ni Airbase` (`vu=1432`, `546,552`)
- **Verified Aircraft & Gun IDs (`Falcon4_VCD.xml` / `Falcon4_UCD.xml`)**:

| Aircraft | VCD CtIdx | Flight CtIdx (et) | Squadron CtIdx (et) | Fuel (lbs) | Internal Gun (HP 0) |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **F/A-18E** | `842` | `843` (`943`) | `844` (`944`) | `14,400` | `492` (`20mm M61` x40) |
| **F/A-18F** | `2471` | `2653` (`2753`) | `2654` (`2754`) | `13,180` | `492` (`20mm M61` x40) |
| **EA-18G** | `474` | `3157` (`3257`) | `3158` (`3258`) | `13,180` | None (EW/SEAD) |
| **E-2C** | `220` | `337` (`437`) | `413` (`513`) | `12,400` | None (AWACS) |
| **MH-60R** | `2134` | `2533` (`2633`) | `2534` (`2634`) | `4,530` | None (ASW/Helo) |
| **KC-10** | `203` | `323` (`423`) | `399` (`499`) | `256,000` | None (Tanker — Boom+Drogue) |
| **F-16CM-52** | `2464` | `2640` (`2740`) | `2641` (`2741`) | `7,162` | `492` (`20mm M61` x51) |
| **J-16** | `648` | `1854` (`1954`) | `1855` (`1955`) | `20,718` | `511` (`30mm GSH-30-1` x15) |
| **MiG-29S** | `645` | `1849` (`1949`) | `1850` (`1950`) | `7,385` | `511` (`30mm GSH-30-1` x15) |
| **Su-27** | `165` | `287` (`387`) | `362` (`462`) | `20,718` | `511` (`30mm GSH-30-1` x15) |
| **Su-35S** | `2435` | `2595` (`2695`) | `2596` (`2696`) | `25,354` | `511` (`30mm GSH-30-1` x15) |
