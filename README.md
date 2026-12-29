# Remote Comfort

A Home Assistant integration that runs your HVAC around how you actually live: remote days, office days, bedtime, the weather forecast, and which rooms matter right now.

Part of [BaumHome](https://github.com/Bruiserbaum/BaumHome), a collection of my Home Assistant designs.

## What it does

- **Knows your week.** You choose remote days and office days. Every other day is a day off. You set wake-up, bedtime, work hours, and when you leave and get home on office days.
- **Recovers before you're back.** On office days the house sits at away targets and starts recovering before you get home. In extreme weather that lead time grows automatically, a few minutes per degree past your hot or cold threshold.
- **Reads the forecast.** On hot days it pre-cools in the morning while you're home, so the house coasts through the afternoon peak. When you're away on a hot day it limits how far the house drifts, so it doesn't heat-soak. Cold days get the same treatment for heating.
- **Sleep your way.** Separate sleep targets, plus a bedtime lead time to cool (or warm) the bedrooms before you go to bed.
- **Rooms, floors and units.** Each room has temperature sensors, the zone that serves it, a floor, and a role (bedroom, office, living, other). The rooms in use decide comfort:

  | Period | Rooms that count |
  |---|---|
  | Sleep | Bedrooms |
  | Working (remote day, work hours) | Office, living |
  | Home | Living, office, other |
  | Away / vacation | All rooms (for reporting only) |

  A zone with no rooms in use is relaxed. For example, downstairs overnight.
- **Room compensation.** If a zone's thermostat hangs in a hallway that runs cooler than the office, its setpoint is biased so the **office** reaches the target. The bias is limited.
- **Zone balancing on a shared unit.** When zones share one HVAC unit (zoned dampers) and one zone is far worse than another, the comfortable zone is closed for a while. All the air then goes where it's needed. The classic case is a hot summer afternoon with upstairs at 79 and downstairs at 73: downstairs closes and upstairs gets the full cooling capacity. Minimum and maximum closed times, a safety limit, and a cooldown prevent short-cycling.
- **Heat pumps and ACs without an auto mode.** It switches between heating and cooling itself, with a minimum time per mode, a pause in "off" between modes, and outdoor lockouts. Zones on one unit switch together. See [Heat/cool changeover](#heatcool-changeover).
- **Safety net.** A *house guard* keeps every room between the coldest and hottest you'd ever accept, overriding everything else. A *failsafe* puts every thermostat at safe setpoints if Remote Comfort itself stops working. See [Safety](#safety).
- **Respects people.** Presence entities keep comfort targets if anyone is home during a scheduled away period. If you turn on "away when nobody is home", the house only switches to away once nobody has been home for the away delay (30 min by default), so a phone dropping off Wi-Fi does not flip it back and forth. Coming home switches back right away. A thermostat changed by hand is left alone until the next period. A master switch turns off all control.

## Install

### Marketplace (Home Assistant 2026.11 and newer)

1. **Settings → Marketplace → Add from link**. Paste `https://github.com/Bruiserbaum/ha-remote-comfort` and set the type to **Integration**. Adding a link needs a GitHub sign-in.
2. Search the Marketplace for **Remote Comfort**, open it, and click **Download**.
3. Restart Home Assistant.

### HACS (Home Assistant before 2026.11)

HACS → ⋮ → **Custom repositories** → add `https://github.com/Bruiserbaum/ha-remote-comfort`, category **Integration**. Download **Remote Comfort**, then restart Home Assistant.

### Updating

New versions are published as [GitHub releases](https://github.com/Bruiserbaum/ha-remote-comfort/releases). The Marketplace checks for them periodically.

1. When one is available, it appears under **Settings → Updates**, and as *update available* in **Settings → Marketplace → Installed**.
2. Click **Update** (or open Remote Comfort in the Marketplace and download the latest version), then **restart Home Assistant**. The new code only loads on restart.

Your settings, zones and rooms are kept across updates. Check the release notes: new settings appear under **Configure** with sensible defaults.

### Manual

Copy `custom_components/remote_comfort` into your HA `config/custom_components/` folder and restart.

Requires Home Assistant **2025.7** or newer.

## Set up

1. **Settings → Devices & services → Add integration → Remote Comfort.**
   - Choose a weather entity (optional, but needed for the weather features) and presence entities (optional).
   - Enter your week: remote days, office days, and times.
   - Set comfort targets: home, sleep, and away, each for cooling and heating.
   - Set safety limits: the house guard, failsafe setpoints, and an optional phone notification.
2. On the Remote Comfort integration page:
   - **Add HVAC zone** once per thermostat (or per zone thermostat on a zoning panel). Zones served by the same furnace or air handler need the **same HVAC unit name**. That shared name is what enables balancing.
   - **Add room** (optional) once per room. Pick its temperature sensors, the zone that serves it, its role, and its floor.
3. Press **Run setup check** on the Remote Comfort device (see [Checking it works](#checking-it-works)).
4. Fine-tune anything later under **Configure**: safety, general, schedule, comfort, weather, changeover, and balancing.

### Example: a two-floor house, sleeping upstairs

| | Zone 1 | Zone 2 |
|---|---|---|
| Name | Second floor | First floor |
| Thermostat for this zone | the upstairs thermostat | the downstairs thermostat |
| HVAC unit | Main unit (if one system feeds both floors) | Main unit |
| Floor | Second floor | First floor |
| What's in this zone | Bedrooms (+ Office if you work upstairs) | Living spaces, Other |

With that:

- **At night**, the second floor is the priority. It's held at your sleep targets, the first floor is relaxed, and on a shared unit the first floor is closed when upstairs is much warmer, so the cold air goes up.
- **During the day**, the first floor is the priority and the bedrooms are relaxed.
- **Upstairs running hotter** needs no setting. Balancing reacts to whichever floor is actually further from its target.

"What's in this zone" is the quick setup. For finer control, add rooms with their own sensors; rooms take precedence over the zone setting.

> **Turn off your thermostats' own schedules.** Remote Comfort sends setpoints every few minutes. A thermostat schedule (Ecobee comfort settings, Nest auto-schedule, etc.) would fight it, and would also look like a manual change.

## Entities

| Entity | What it is |
|---|---|
| `sensor.remote_comfort_<name>_status` | Current period: home, working, away, returning, sleep, vacation or paused. Attributes explain why (`reasons`), show the forecast, and list held zones. |
| `sensor.…_cool_target` / `…_heat_target` | House-level targets right now. |
| `number.…_home_cool_target` etc. | Six everyday setpoints, adjustable from a dashboard. |
| `select.…_mode` | Auto, Home, Away, Sleep, Vacation. |
| `select.…_today_is` | Per schedule, Remote day, Office day, Day off. Resets at midnight. |
| `switch.…_thermostat_control` | Master switch. When off, nothing is sent to thermostats. |
| `sensor.<zone>_zone_comfort_temperature` | The temperature of the rooms that matter in that zone. Attributes: demand, setpoint, active rooms, reason. |
| `binary_sensor.<zone>_zone_balancing` | On while the zone is closed to push air elsewhere. |
| `sensor.<room>_temperature` | Average of the room's working sensors. Attributes include floor, role, zone, HVAC unit, and each sensor's status (ok, unavailable, stale, outlier...). |
| `binary_sensor.remote_comfort_<name>_problem` | Diagnostic. On while anything is missing, misbehaving, or a thermostat command failed. The `problems` attribute says what. |
| `sensor.…_outdoor_temperature`, `…_forecast_high`, `…_forecast_low` | What Remote Comfort reads from your weather entity. |
| `sensor.…_setup_check` + `button.…_run_setup_check` | Diagnostic. Everything looks good / Working, with warnings / Needs attention. See below. |
| `sensor.<zone>_zone_thermostat` | Diagnostic. Which thermostat the zone controls, with that thermostat's mode, reading and setpoint. |
| `sensor.<zone>_zone_requested_setpoint` | The setpoint Remote Comfort wants for that zone right now. |
| `sensor.<zone>_zone_activity` | Plain English: "Comfort for Office (rooms)", "Not in use right now, relaxed", "Closed to favor Second floor (setback)", "Switched to heat"... |

## Checking it works

Open **Settings → Devices & services → Remote Comfort**:

- **The Remote Comfort device** shows the status, the outdoor temperature and forecast it's reading, and the targets.
  - Press **Run setup check** for a ✅ / ⚠️ / ❌ report in your notifications: the weather and forecast, each thermostat it controls (what it reads, what Remote Comfort wants, and why), every room sensor, and anything missing or misconfigured.
  - The **Setup check** sensor keeps the same result up to date.
- **Each zone's device** (for example *Second floor zone*) shows the thermostat it controls, the requested setpoint, the comfort temperature, and an *Activity* line saying what it's doing and why.

See [`examples/dashboard.yaml`](examples/dashboard.yaml) for a dashboard that plots rooms by floor.

## How decisions are made

Every 2 minutes:

1. **Period.** The schedule, adjusted by lead times, sets the period. Presence and the mode select can override it.
2. **House targets.** These come from the period, then weather adjustments: pre-cooling, and limits on away drift.
3. **Changeover.** Thermostats that can't heat and cool at once are switched between heat and cool when needed (see below).
4. **Zone targets.** The rooms in use set each zone's comfort temperature. Zones with no rooms in use are relaxed, and room compensation biases the setpoint.
5. **Balancing.** Within each HVAC unit, while occupied and with every zone in the same cool or heat mode:
   - **Close** a zone when the worst zone is at least `trigger` over target, at least `spread` worse than the zone being closed, and that zone is at target (occupied) or within the safety margin (idle).
   - **Re-open** it when it drifts past `safety`, after `max` minutes, or once the other zones catch up (after at least `min` minutes). Then wait `cooldown` minutes before closing it again.
6. **Guard.** The house guard checks the limits last and overrides anything above.
7. **Apply.** Setpoints are sent only when they differ by more than 0.6°. Thermostats in heat/cool mode get both setpoints, kept at least `min_gap` apart.

"Close a zone" means raising its cooling setpoint (or lowering its heating setpoint) by the setback amount. You can choose to turn the zone **off** instead, and it is turned back on afterwards. Setback is gentler on zoning panels.

The decision logic lives in [`engine.py`](custom_components/remote_comfort/engine.py), which has no Home Assistant imports, so every rule is unit tested.

## Heat/cool changeover

Many heat pumps, mini-splits and ACs can only be told *heat* or *cool*; they have no automatic heat/cool mode. Remote Comfort picks the mode for them. Settings are under **Configure → Heat/cool changeover**:

| Setting | Default | What it does |
|---|---|---|
| Switch when this far past the other target | 2 °F (1 °C) | While cooling, it switches to heat once the rooms in use fall this far **below the heat target**, and the reverse. |
| Stay in a mode at least | 60 min | No flip-flopping on spring and fall days. |
| Off between modes for | 5 min | Rests the compressor and reversing valve. The new mode's setpoint is sent with the switch. |
| Never heat when it's this warm outside | 70 °F (21 °C) | A cool morning on a mild day warms up by itself. Needs a weather entity. |
| Never cool when it's this cold outside | 55 °F (13 °C) | The reverse. |

Example, a cool October morning: the house is cooling, with comfort targets of 74 / 69 °F.

1. The office drops to 66 °F, at least 2 below the heat target, and it's 48 °F outside.
2. The unit has been in cool for over an hour, so the heat pump goes **off for 5 minutes**.
3. It then switches to **heat at 69 °F**.

It won't switch back to cool until the rooms reach 76 °F and at least an hour has passed.

- **Shared units switch together.** Zones with the same *HVAC unit* name are treated as one unit, since a single heat pump can't heat one zone while cooling another. If one zone needs heat and another needs cooling at the same time, nothing changes.
- **Zones on one unit set to different modes get lined up.** If one zone on a shared unit is in *cool* and another in *heat*, the unit can't do both, so Remote Comfort picks whichever the house needs more (for example heat, when upstairs is 63 °F and the heat target is 65 °F). The odd zone then goes off for the pause and switches over. The setup check flags this with ⚠️.
- **Separate systems? Give them separate unit names.** If each floor has its own furnace or AC, set a different *HVAC unit* on each zone (zone ⚙️ → Reconfigure). They then heat and cool independently.
- **People win.**
  - If someone changes the mode by hand, automatic changeover leaves that unit alone until the next period (for example, until bedtime).
  - That includes switching just one zone to the other mode (say, the bedroom to cool while the unit heats): it's left that way until the next period, then lined up again.
  - A zone with a manual setpoint hold is never switched.
  - A thermostat that's off stays off.
  - Thermostats that can't be switched off remotely (or ignore it) skip the pause and switch straight to the new mode.
  - Each zone has a *Switch between heat and cool automatically* setting; turn it off to always choose the mode yourself.
- **What it leaves alone.**
  - Thermostats that have their own heat/cool mode are left to manage it.
  - A thermostat that doesn't list heat (or cool) as a supported mode is never switched to it.
- **Never stranded in "off".**
  - A zone in the pause is tracked until its thermostat confirms the new mode, and the command is repeated if it's ignored.
  - That tracking survives restarts.
  - If HA shuts down, Remote Comfort is paused, or the failsafe fires mid-pause, the zone goes straight to its new mode.
- **The house guard still comes first.** It can switch to heat or cool immediately, ignoring the minimum time and lockouts.

The **Status** sensor's `changeover` attribute shows each unit's state, for example `cool (needs heat; can switch in 25 min)` or `cool (heat locked out: 72° outside)`.

## Safety

Two independent layers keep a bug, a bad setting, or a forgotten thermostat from turning into no heat in January or an oven in July. Both are under **Configure → Safety**.

### House guard: the coldest and hottest your house may ever get

Defaults: **55 °F / 85 °F** (13 / 29.5 °C).

If **any** room in a zone, or the zone's thermostat, reaches a limit, that zone is forced to heat to your home heat target, or cool to your home cool target. This happens no matter what else is going on:

- Away, vacation, sleep, or a manual hold
- A zone closed for balancing (it's re-opened)
- **Thermostat control switched off.** The guard is the one thing that still acts. Disable the guard itself if you truly want hands-off.
- **A thermostat that's off or in the wrong mode.** It's switched to heat or cool, then put back to its old mode once the house is back inside the limit by the margin (default 2 °F / 1 °C). You can disable mode switching.

You get a Home Assistant notification when the guard starts and when it ends. If you set **Also notify via** (for example `mobile_app_my_phone`), the alert goes to your phone too.

### Failsafe: if Remote Comfort itself breaks

Defaults: **heat 66 °F / cool 76 °F** (19 / 24.5 °C).

A watchdog runs separately from the main logic. If no update has completed for **10 minutes** (a crash, a bug, a bad upgrade), it sets every thermostat to the failsafe setpoints. Any zone switched off for balancing is switched back on, and the guard's freeze and overheat rule is applied using the thermostat's own reading. You're notified.

The failsafe is re-applied every 30 minutes while the problem lasts. Normal control resumes on its own when updates succeed again. The failsafe deliberately doesn't use the engine's logic, so a bug there can't stop it.

It does **not** act if you turned **Thermostat control** off, or when you remove or disable the integration. In those cases your thermostats keep their last setpoint.

### Other guardrails

- **Setpoint limits.** Nothing outside 50–90 °F (10–32 °C) is ever sent, including setbacks, and each thermostat's own min/max is respected.
- **Shutdown.** When Home Assistant shuts down cleanly, zones switched off for balancing are switched back on. If HA crashes instead, they're switched back on at the next start.
- **Which closing method to use.** The default way of closing a zone, raising or lowering its setpoint, never leaves a zone without heating or cooling, even if HA dies at the worst moment. Prefer it over "turn the zone off".

## Failure handling

Remote Comfort is designed to keep running when parts of the house misbehave, and to tell you about it.

| What goes wrong | What Remote Comfort does |
|---|---|
| A room sensor is unavailable, missing, or reads nonsense (outside −20…130 °F) | It ignores that sensor and averages the room's other sensors. |
| A sensor silently stops reporting (dead battery, frozen value) | Readings older than *Ignore sensors silent for longer than* (default 4 h) are ignored. |
| One of 3+ sensors in a room disagrees wildly with the others | That sensor is dropped as an outlier (more than 5 °F / 3 °C from the median). |
| A sensor reports °C in a °F house (or the reverse) | The reading is converted. |
| Every sensor in a room is down | Comfort falls back to the zone's other rooms, then to the thermostat's own reading. |
| A zone has no temperature at all | If it was closed for balancing, it is re-opened immediately. It is never kept closed blind. |
| A thermostat is unavailable | That zone is skipped. If Remote Comfort had switched it off, it remembers, and switches it back on when it returns. |
| HA restarts while a zone is switched off for balancing | That state is saved to disk. After the restart the zone is switched back on or released as normal. |
| A thermostat command fails or hangs | Each call times out after 30 s. A failure affects only that zone, is reported, and is retried next cycle. A failed "switch back on" is always retried. |
| A cloud thermostat is slow to show a new setpoint | Commands get 5 minutes to show up. A thermostat still showing the old value is re-sent the command, not treated as a manual change. |
| Someone switches a closed zone back on at the thermostat | Remote Comfort lets go and leaves that zone alone until the next period. |
| Room compensation wobbles between two setpoints | Small nudges are rate-limited to one every 10 minutes. Real target changes go through immediately. |
| The weather forecast fails | It keeps using the last good forecast for up to 6 hours and retries every 5 minutes. After that it runs without weather adjustments. |
| Presence entities are all unavailable | Presence is ignored. Unknown is never treated as "nobody home". |
| Presence flips between home and not home | Away waits for the away delay (Configure → General). Check the Status sensor's `presence` attribute to see which entity is flapping. |
| A setting is invalid, or a room points at a deleted zone | The default is used for that setting and the room is ignored. Both are reported, and setup doesn't fail. |
| A setpoint would be extreme | Everything sent is clamped to the safety limits (default 50–90 °F) and the thermostat's own min/max, including balancing setbacks. |
| Anything unexpected | The cycle fails without touching the thermostats, the Problem sensor turns on, and the next cycle (2 minutes later) tries again. After 10 minutes of failures the **failsafe** takes over. |
| A thermostat ignores a heat/cool switch, or is offline during the pause | The zone is tracked until it shows the new mode, and the command is repeated every 5 minutes. It is never left off. |
| A room gets dangerously hot or cold for any reason | The **house guard** forces heating or cooling in that zone and notifies you. |

Right after HA starts, entity problems are not reported for the first 5 minutes, because integrations are still loading. An entity that stays missing or broken for **30 minutes** raises a **Repair** in *Settings → System → Repairs*. The Repair clears itself once the entity recovers.

**Diagnostics:** *Settings → Devices & services → Remote Comfort → ⋮ → Download diagnostics* gives you the full decision, every sensor's status, active holds and balancing state.

## Development

```bash
uv venv && uv pip install pytest-homeassistant-custom-component
.venv/bin/python -m pytest
```

`tests/test_scenarios.py` runs multi-day scenarios on a simulated house (`tests/sim.py`): winter, summer, shoulder seasons, cloud lag, failing calls, outages, restarts, thermostats without an off mode, and people changing things. It checks that nothing gets stuck off, flip-flops, spams the thermostat, or leaves a shared unit fighting itself.

## License

MIT
