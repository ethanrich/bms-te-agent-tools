# Falcon BMS 4.38 Tactical Engagement (`.tac`) Toolkit

A zero-dependency Python toolkit for **inspecting**, **querying**, **synthesizing**, and **auditing** Falcon BMS 4.38 `.tac` Tactical Engagement files directly against the local BMS XML object database — without launching Falcon BMS or Mission Commander.

## Included Tools

| Script | Purpose |
| :--- | :--- |
| `parse_te.py` | Unpacks, decompresses, and decodes any BMS 4.38 `.tac` file (teams, stances, flights, loadouts, naval task forces, ground units, squadrons; `--details` adds exact waypoints, fuel, slots, `plane_stats`, and callsigns). |
| `query_bms_db.py` | Queries `Falcon4_CT/UCD/VCD/WLD/WCD.xml`, `Strings.txt`, `TERRAIN_POLAK.BIL`, `CampObjData.XML`, and `Te_New_Nt.tac` for aircraft `CtIdx`/weights/pylons, weapon IDs, callsigns, KTO terrain elevations/mountains, and all 80 static KTO airbase `VU_ID`s. |
| `make_te.py` | Clones a KTO carrier 1v1 `.tac` template, swaps player/enemy aircraft & validated pylon loadouts, syncs `plane_stats[4]` & `FuelWeight`, updates `.cmp` metadata & `SquadronInfo`, recompresses, and verifies. |
| `te_builder.py` | General-purpose **multi-flight TE synthesizer** (library + CLI presets): builds arbitrary numbers of Squadrons, single- or multi-flight Packages, Flights (1–4 ship), airborne formations, multi-carrier steaming TaskForces, Ground SAM/AAA Battalions, and authentic `.twx` storm weather. |
| `audit_te.py` | Strict sequential (non-heuristic) byte-for-byte binary verifier that checks stream alignment across `Flight`, `Package`, `Squadron`, `TaskForce`, and `Battalion` records, `plane_stats[4]` vs `roster` (catching ghost 2D slots), unique `vu_id`/`camp_id`, non-overlapping squadron slots, and `.cmp` `SquadronInfo` consistency. |

---

## Quick Usage

> **Note:** All scripts default to the `BMS_DIR` environment variable (falling back to the standard Falcon BMS 4.38 install directory), or accept `--bms-dir "<path>"`.

### 1. Inspect a `.tac` File (`parse_te.py`)

```powershell
# Full mission breakdown + exact waypoints, fuel, slots, plane_stats, and callsigns
python parse_te.py TE_Super_Hornet_Carrier_Landing --details

# Show enemy teams, flights, loadouts, and ground/SAM units only
python parse_te.py TE_24v24_Mountain_Guns_Only --enemies-only

# Machine-readable JSON output
python parse_te.py TE_Super_Hornet_Carrier_Landing --json
```

### 2. Query Aircraft, Hardpoints, Weapons, Terrain, Callsigns, & Airbases (`query_bms_db.py`)

```powershell
# Look up F/A-18E CtIdx values, weights, and legal A/A pylon weapons
python query_bms_db.py --aircraft "F/A-18E"

# Show every allowed store on every pylon (including A/G stores)
python query_bms_db.py --aircraft "J-16" --all-weapons

# Search weapon IDs, callsign IDs, KTO terrain elevation, top mountain ranges, and airbases
python query_bms_db.py --weapon "AIM-120"
python query_bms_db.py --callsign "Viper"
python query_bms_db.py --terrain 520,750
python query_bms_db.py --find-mountains
python query_bms_db.py --airbases
```

### 3. Build Custom Tactical Engagements (`make_te.py` & `te_builder.py`)

All builders rely solely on stock Falcon BMS 4.38 KTO template files (`TE_BMS_06_F-18C_QRA.tac`, `TE_BMS_01_Low_Level.tac`, `TE_BMS_03_F-16_DEAD.tac`, and stock `.twx` weather presets `TE_BMS_02_F-15C_Defense.twx` / `TE_BMS_01_Low_Level.twx` / `TE_BMS_06_F-18C_QRA.twx` / `TE_BMS_00_Benchmark_Test.twx`).

```powershell
# 1v1 Carrier QRA Intercept: F/A-18E (10x AIM-120C, 4x AIM-9X, 480gal) vs 1x J-16 100 NM WNW
python make_te.py --name TE_Super_Hornet_1v1_Intercept

# Carrier Landing Practice: Solo F/A-18E airborne 5 NM astern of CVN-71, 30 min before sunset
python te_builder.py carrier-landing --name TE_Super_Hornet_Carrier_Landing --time sunset-30 --date 2026-12-03

# Massive 24v24 Guns-Only Mountain Dogfight at High Noon (ACE AI, 1-to-1 INTERCEPT pairing, inert CATM-9X anti-Winchester)
python te_builder.py mountain-dogfight --name TE_24v24_Mountain_Guns_Only --time noon --date 2025-06-15 --commit-mode catm

# 3-Carrier 80 NM Coastal Airbase Strike in Very Inclement Storm Weather (CVN-71/70/65, 36 Super Hornets + Support vs Kalma AB)
python te_builder.py carrier-strike --name TE_3Carrier_Coastal_Strike --distance-nm 80 --time 11:00 --weather 3
```

### 4. Strict Binary Audit (`audit_te.py`)

```powershell
python audit_te.py TE_Super_Hornet_1v1_Intercept TE_Super_Hornet_Carrier_Landing TE_24v24_Mountain_Guns_Only TE_3Carrier_Coastal_Strike
```

---

## Falcon BMS 4.38 `.tac` Binary Format & Discoveries

### 1. `.tac` Archive Container (Reading & Packing)
A Falcon BMS `.tac` file (in `<BMS_DIR>\Data\Campaign\`) is a binary archive containing 10 embedded sub-files (`.te`, `.cmp`, `.obd`, `.uni`, `.tea`, `.evt`, `.plt`, `.pst`, `.pol`, `.ver`):
- Bytes `0..3` (`<I`): `table_off`, byte offset of the file table at the end of the archive.
- Bytes `4..table_off`: concatenated raw payloads of each embedded file.
- At `table_off`: `num_files` (`<I`), followed by `num_files` entries of:
  `[name_len: u8] [name: ASCII] [offset: u32] [size: u32]`.
- Every embedded filename in the table uses the new TE stem (e.g., `TE_24v24_Mountain_Guns_Only.cmp`) while preserving original sub-file order.

### 2. Falcon 4 / BMS LZSS Compression & Decompression
Both `.cmp` and `.uni` use Falcon 4's byte-aligned LZSS variant:
- `.cmp` header: `[compressed_size: u32] [uncompressed_size: u32]` (8 bytes), followed by the LZSS stream.
- `.uni` header: `[compressed_size: u32] [num_units: u16] [uncompressed_size: u32]` (10 bytes), followed by the LZSS stream.
- **Decompression parameters**: 4096-byte zero-initialized ring buffer (`cur = 1`), 1-byte flag mask consumed **LSB-first** (`1` = literal byte, `0` = 2-byte big-endian backreference `length = ((v >> 12) & 0xF) + 2`, `pos = v & 0xFFF`).
- **Recompression (Literal-Block Encoding)**: Writing `0xFF` before every 8 raw bytes produces a 100% compliant Falcon 4 LZSS stream (~12.5% size overhead, zero ring-buffer edge cases).

### 3. `.cmp` Internal Layout, Time-of-Day (UTC vs KST), `.twx` Weather, & `SquadronInfo` Table
- **`+0` (`u32`): `CurrentTime` in UTC (Zulu) milliseconds — NOT local time!**
  - Verified directly from BMS 4.38.2 Tacview ACMI telemetry and `Data\Terrdata\korea\weather\Weather.ini` (`TimeZone 9`, `Latitude 37`, `Longitude 126`):
    - **KST Local Time = `CurrentTime (UTC) + 9 hours`**.
    - Example: `CurrentTime = 10,800,000 ms` (`03:00Z`) = **`12:00 KST` (High Noon)**.
    - Example: `CurrentTime = 31,260,000 ms` (`08:41Z`) = **`17:41 KST`** — which is **38 minutes AFTER sunset (dark night)** in the Hamgyong Mountains on Dec 3 (`sunset = 08:03Z / 17:03 KST`)!
  - `CurrentTime` is also duplicated in the `.cmp` campaign news log timestamps (`+2124, +2193, ...`); update all matching occurrences when changing mission time.
- **Companion `.twx` Weather/Date Sidecar (728 bytes, `<TE_name>.twx`)**:
  - Without a `.twx` file, BMS defaults the calendar date to the PC's current date (causing seasonal sunrise/sunset shifts!).
  - Key verified offsets (`version = 8`, 728 bytes):
    - `+0..+28` (`7x u32`): `(version=8, year, month, day, time_ms_utc, weather_type, weather_type_2)` where `weather_type`: `0 = SUNNY`, `1 = FAIR`, `2 = POOR`, `3 = INCLEMENT`. Always patch **both `+20` and `+24`** and select a matching stock `.twx` template so cloud layers, density, pressure, winds, and forecast steps actually match!
    - `+48` (`i32`): cloud ceiling (`45000` ft in storm), `+52` (`i32`): stratus base (`1000` ft in `TE_BMS_00_Benchmark_Test.twx`), `+60` (`i32`): storm tops (`42000` ft), `+88` (`f32`): cloud cover (`0.99`).
    - `+244` (`u32`): secondary timestamp (patch alongside `+16`). `+248/+256/+264/+272/+280/+288` (`i32`): 6-step forecast weather states (all `3 = INCLEMENT` in `TE_BMS_00_Benchmark_Test.twx` so the storm never clears).
    - `+296` (`i32`): wind heading (`0` = `000°` North wind — steam carriers `BRC 000°` directly into it!).
    - `+696..+712` (`4x i32`): temperatures (°C) for `[SUNNY, FAIR, POOR, INCLEMENT]`; patching `+708` from `-6` (snow) to `+8` produces warm-front heavy rain & thunderstorms.
    - `+712..+728` (`4x i32`): barometric pressures (hPa) for `[SUNNY, FAIR, POOR, INCLEMENT]` (`952` hPa cyclone low in `TE_BMS_00_Benchmark_Test.twx`).
  - `te_builder.py` automatically selects the matching stock `.twx` template and supports `--time noon`, `--time sunset-30` (exact NOAA solar sunset math), `--time HH:MM` (local KST), or `--time HH:MMZ` (explicit UTC).
- `+24..+55` (`8x u32`): Team point / strength slots (`0..7`).
- `+352`: Player team name (null-terminated ASCII).
- `+372`: Mission briefing string (null-terminated ASCII; safe up to 255 chars).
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
  - **Multi-squadron player selection**: Adding multiple Squadrons on Team 1 to both `.uni` and `.cmp` `SquadronInfo` (each owning its own Flights) lets the player freely choose between aircraft types (e.g., F-16 vs F/A-18E) in the 2D TE UI.
  - **Parser pitfall**: Always scan `n_sq >= 1` and verify `first_vu` (`1000 <= vu < 1_000_000`) when locating the `SquadronInfo` count at `len(cmp) - 17 - 2 - n_sq * 196` — checking `n_sq == 0` first false-matches the zero-padded tail of the last `SquadronInfo` record!

### 4. Exact Byte-for-Byte `.uni` Unit Layouts

#### Common 74-byte `UnitClass` Header
- `+0` (`u16`) & `+10` (`u16`): `entity_type = CtIdx + 100`.
- `+2` (`u32, u32`): `VU_ID` (`num`, `creator`).
- `+12` (`i16, i16, f32`): Grid `(x, y)` and altitude `z = -altitude_ft`.
- `+28` (`u8`): `owner` (Team ID `0..7`).
- `+29` (`u16`) & `+68` (`u16`): `camp_id` (duplicated! Allocate `>= 7001` in KTO to guarantee zero collision with all 5,998 static objectives in `Te_New_Nt.tac`, whose max `camp_id` is `6929`).
- `+35` (`u32`): `roster` — 16 packed 2-bit slots (`0..3` active vehicles/aircraft per slot).
- `+39` (`u32`): `unit_flags` (`0x00101080` for Flights; `0x00100020` for stationary TaskForce; `0x00104060` + byte `+63 = 0x0B` for moving/steaming Naval TaskForce).
- `+66` (`u16`): `current_wp` (1-indexed next waypoint!).
- `+72` (`u16`): `num_waypoints`, followed immediately at `+74` by the `WayPointClass` stream.

#### Exact BMS 4.38 `WayPointClass` Record (Variable Length)
Each waypoint starts with `haves: u8`, then 17 fixed bytes:
`GridX(i16), GridY(i16), GridZ_10ft(i16), Arrive_ms(u32), Action(u8), RouteAction(u8), Formation(u8), Flags(u32)`:
- If `haves & 0x02`: **45 bytes** = 5 precision target slots of `(TargetVU_num: u32, TargetVU_creator: u32, TargetBuilding: u8)` (BMS 4.38 expanded Falcon 4's original 1-slot target to 5 slots!).
- If `haves & 0x01`: **4 bytes** = `Depart_ms(u32)` (loiter/CAP/sweep station departure time).
- Key waypoint actions: `0 = NAV`, `1 = TAKEOFF`, `3 = SPLIT/EGRESS`, `7 = LAND`, `10 = ESCORT`, `11 = SWEEP`, `12 = CAP`, `13 = INTERCEPT`, `14 = SEAD_STRIKE`, `17 = STRIKE`, `19 = SEAD_ESCORT`, `20 = AWACS`, `24 = TANKER`, `26 = ECM`.
- Key formations: `0x41 = Wedge`, `0x80 = Finger Four / Combat Spread`.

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
   - `+41`: `callsign_id` (`Strings.txt` ID = `2000 + callsign_id`, e.g., `16 = Viper`, `25 = Hornet`, `20 = Cobra`, `158 = Shark`).
   - `+42`: `callsign_num` (`1..9`). `+43..+74`: 32 trailing bytes.

#### Airborne Spawn Mechanics
To spawn any flight already airborne at `CurrentTime` with an exact heading and airspeed:
1. Set header `(x, y)` to spawn grid, `z = -alt_ft`, `post_wp.pos_z = -alt_ft`, `last_move = CurrentTime`, and `last_dir = 0..7` (not `8`).
2. Put `WP1` (Takeoff, `flags = 0x100080`, NOT `0x104080`) and `WP2` (a push point directly behind spawn) at timestamps `< CurrentTime`.
3. Set `current_wp = 3`, with `WP3` directly ahead along your desired heading and `Arrive_ms = CurrentTime + (distance_nm / target_ktas) * 3_600_000`. When BMS deaggregates the flight into 3D, it points nose-on toward `WP3` at the exact implied speed!

#### `PackageClass` (`74 + 1 + 8*N + 72` bytes), `SquadronClass` (1696 bytes), `TaskForceClass` (`76 + 18*n_wp` bytes), `BattalionClass` (`115 + wp_bytes` bytes)
- **Package (`74 + 1 + 8*n_el + 72` bytes for final multi-flight packages)**: 74-byte header (`CtIdx = 430`) + `n_el(u8)` + `n_el` × `flight_vu(u32, u32)` + **72-byte tail** (`tail[45] = mission(u8)`, `tail[49:57] = tgt_vu(u32, u32)`, `tail[57:65] = req_tgt_vu(u32, u32)`, `tail[65:69] = tot_ms(u32)`, `tail[69:72] = 00 ff 00`). Supports cohesive multi-flight Strike + Escort + SEAD/ECM carrier packages!
- **Squadron (1696 bytes)**: 74-byte header + stores + **48-pilot table starting at `+1095` (10 bytes per `PilotClass`, byte `+2 = pilot_skill_and_rating`: `0x04 = ACE`, `0x03 = Veteran`; note `TE_BMS_01_Low_Level` defaults to `40..42` = Recruit/Cadet/Rookie!)** + **`airbase_vu` (`u32, u32`) at `+1639`** + `specialty` (`0 = General/Carrier`, `1 = Air-to-Air Fighter`) at `+1655`. A single US CVN TaskForce natively hosts up to 7 squadrons (verified in stock `Save0.cam`).
- **Battalion (`Domain = 3, Type = 1`; 115 bytes deployed with `n_wp = 0`)**: 74-byte `UnitClass` header + waypoints + **41-byte ground tail** (`tail+3`: `assigned_obj_vu(u32, u32)`, `tail+11`: `last_move(u32)` = `CurrentTime`, `tail+35..38`: supply/fatigue/morale `64 00 64 00`). Verified stock Team 6 SAM/AAA templates in `TE_BMS_03_F-16_DEAD.tac`: `SA-10` (`ct=799`), `SA-3` (`ct=2182`), `AAA` (`ct=520`).
- **`.tea` (`TeamClass`)**: `airExperience` is at byte `+38` after the repeated team `entity_type` (`0..100`, default `80 = 0x50`; set to `100 = 0x64` for peak AI aggressiveness).
- **Guns-Only AI Aggression & Anti-Winchester Behavior**:
  - In Falcon BMS TE mode, `FlightClass::HasWeapons()` scans external pylons `1..15` (skipping `HP 0` internal gun) and 3D `DigitalBrain` evaluates A/A missile range at BVR distance. Slick 0-missile `SWEEP` flights at 30 NM immediately call `AbortFlight()` (`cur_wp` jumps to `WP_LAND`) and execute 180° `Separate()` bugouts (even player AI wingmen!).
  - `te_builder.py mountain-dogfight` counters this with five coordinated changes:
    1. All 48 pilots per squadron upgraded to **ACE (`0x04`)** and `.tea` `airExperience = 100`.
    2. **100% full internal fuel** (`fuel_burnt = 0`) to eliminate Bingo RTB pressure.
    3. **`INTERCEPT` (`mission = 9`, `WP action = 13`, `flags = 0x2001`, `priority = 255`)** with explicit 1-to-1 opposing flight `target_vu` pairing on `WP3`, `Package`, and `Flight.mission_target`.
    4. **`--commit-mode catm` (default, verified in-game in BMS 4.38):** mounts inert, non-lethal **`CATM-9X` (`W#766`, `IsCATM 1`, `Strength = 0`, `DamageType = 10`)** on outer wingtip IR rails (`Range = 7 NM`). Confirmed in live 24v24 flights to defeat instant 30 NM Winchester RTB and commit all AI flights straight into a WVR guns-only furball with zero missile kills.
    5. **`--commit-mode rear-ir` (optional):** mounts 1950s 1–2 NM rear-aspect-only missiles (`W#168 AIM-9B` / `W#122 AA-2C`, `Pk = 0.15`, `Strength > 0`) for vintage rear-aspect IR + guns scenarios.
- **TaskForce (`Domain = 4, Type = 1`)**: 74-byte header + `n_wp` × 18-byte waypoints (`haves = 0x0`) + 2-byte supply trailer (`0x00, 0x64`). Setting `uflags = 0x00104060`, `orders = 0x0B`, `cur_wp = 2` steams the CSG into the wind (`BRC 000°`).
  - Verified US Navy CVN CSGs: **`CVN-71 USS Theodore Roosevelt`** (`ct=1767`, 10 ships, `roster=0x00055555`), **`CVN-70 USS Carl Vinson`** (`ct=2155`, 10 ships, `roster=0x00055555`), **`CVN-65 USS Enterprise`** (`ct=2279`, 9 ships, `roster=0x00015555`).
- **Super Hornet Probe-and-Drogue Tankers (`Data\Sim\Acdata\*.txtpb`)**: `F/A-18E`, `F/A-18F`, and `EA-18G` use `REFUEL_DROGUE`; compatible US tankers are **`KC-10`** (`REFUEL_BOTH` + `TACAN_TANKER`), **`KC-135R`** (`REFUEL_BOTH`), and **`KC-130`** (`REFUEL_DROGUE`, 2 baskets).

---

## KTO Geography, Terrain, & Reference IDs

- **Grid scale**: `1 grid cell = 1 km ≈ 0.539957 NM` (`5 NM ≈ 9.3 cells`, `30 NM ≈ 55.6 cells`, `80 NM ≈ 148.2 cells`, `100 NM ≈ 185.2 cells`).
- **Terrain elevations**: `<BMS_DIR>\Data\Terrdata\korea\terrain\TERRAIN_POLAK.BIL` is a `1024×1024` little-endian `int16` elevation grid in feet with `row = 1023 - grid_y`.
  - **Yellow Sea (West Coast Carrier Ops)**: `x = 310, y = 310..415` is `0 ft` (open ocean).
  - **Sea of Japan (East Coast Multi-Carrier Ops)**: `x = 515..700, y = 550..665` is `0 ft` open ocean — `(660, 584)` sits **79.9 NM East of the Wonsan/Kalma coastline `(512, 584)`** and **81.5 NM East of Kalma Airport (ZKWS) `(509, 584)`**.
  - **Hamgyong / Nangnim Mountain Range** (`x = 505..535, y = 710..790`): average `4,869 ft MSL`, valleys to `829 ft`, peaks up to **`7,999 ft MSL`** — ideal for high-relief mountain dogfights at `15,000–18,000 ft MSL`.
- **Verified KTO Airbases (`Te_New_Nt.tac` + `CampObjData.XML`)**:
  - Team 1 (U.S.): `Osan AB (RKSO)` (`vu=1395`, `469,354`), `Gunsan AB (RKJK)` (`vu=998`, `432,224`)
  - Team 2 (ROK): `Gangneung AB (RKNN)` (`vu=934`, `638,429`)
  - Team 6 (DPRK): `Kalma Airport (ZKWS)` (`vu=967`, `509,584`, `15 ft` coastal peninsula), `Sondok Airbase` (`vu=972`, `509,650`), `Sunan Intl (ZKPY)` (`vu=1202`, `353,593`), `Kuum-Ni Airbase` (`vu=1432`, `546,552`)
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
