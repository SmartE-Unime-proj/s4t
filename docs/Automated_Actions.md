# Automated Actions for the Industry 5.0 Factory

**Status:** design, not implemented. To be agreed with Hedi before code, because it reuses his Scheduled Actions executor.
**Scope:** Configuration/Platform layer (iotronic-conductor). **No new container.**
**Builds on:** Scheduled Actions (Hedi Ayedi), the Ditto digital twin, `s4t-twin-api`, IoTronic plugins, services and webservices, webhooks, the audit logger.

---

## 1. What the factory needs

An automated action is: *when something happens on the shop floor, do something to one or more machines, safely, and leave a trace.*
Industry 5.0 adds three requirements on top of plain automation, and the design follows them:

| Industry 5.0 pillar | What it means here | Where in this design |
|---|---|---|
| **Human-centric** | The operator stays in control. Each rule either runs automatically or waits for an operator's confirmation. Every firing explains *why*. | §8 modes, §12 where rules are created and approved |
| **Resilient** | No action on bad or stale data. Actions can be undone when the condition clears. One failing machine does not block the others. | §6 on_clear, §7 fan-out, §9 data rules |
| **Sustainable** | Rules can act on energy and idle time, not only on faults. | §14 examples |

Concrete needs from the request:

1. **Inject plugins into different boards** selected by a target, not only the board that triggered.
2. **Change the twin** of a board (desired properties), through the same safe path operators use.
3. **Enable services and webservices** on a board when needed (e.g. open SSH for remote maintenance).

## 2. The rule, in one picture

A rule has four parts. **Source** says which boards are watched, **trigger** says when, **actions** say what, each with its own **target**, and the **policy** says how carefully.

```mermaid
flowchart LR
    subgraph RULE[Automation rule]
        direction LR
        S[Source<br/>which boards are watched] --> T[Trigger<br/>threshold / event]
        T --> A[Actions<br/>plugin, twin, service, webservice,<br/>board action, notify]
        A --> G[Targets per action<br/>same board / boards / fleet / profile]
        P[Policy<br/>mode, cooldown, priority, limits] -.-> A
    end
```

Example in words: *"On any CNC mill of line A (source), when spindle power stays above 8.5 kW for 10 s (trigger), lower the feed override on that machine (twin action, target = same board) and inject the `load_logger` plugin on every machine of line A (plugin action, target = fleet). Run automatically. When power drops below 8.0 kW, set the feed back to 100 % (on_clear)."*

## 3. Architecture

Everything runs inside the conductor's existing background loop. Twin writes go through `s4t-twin-api`, so the allow list, roles and audit already in place still apply.

```mermaid
flowchart TB
    subgraph FLOOR[Shop floor, already running]
        direction LR
        M[Machines / boards<br/>Lightning-Rod] -->|telemetry, WAMP| BR[s4t-ditto-bridge] -->|AMQP| DT[(Ditto twins)]
    end

    subgraph COND[iotronic-conductor]
        LOOP[existing loop, every 5 s<br/>Hedi's scheduled actions + NEW rules]
        ENG[rule engine NEW<br/>evaluate, resolve targets, policy]
        EXE[executor<br/>reuses action_plugin / action_board<br/>+ inject, service, webservice]
        LOOP --> ENG --> EXE
    end

    DB[(MariaDB<br/>automation_rules / states / runs)] <--> ENG
    DT -->|read twin values, HTTP| ENG
    EXE -->|plugins, services, webservices, board actions, RPC| M
    EXE -->|desired properties, service token| TA[s4t-twin-api<br/>allow list + roles] --> DT
    EXE -->|notify| WH[webhooks<br/>Hedi's engine]
    EXE -->|who, why, result| AU[audit logger<br/>s4t.audit.ingest]
    H[Horizon Overview<br/>rules, approvals, history] <-->|REST /v1/automation-rules| DB
```

**Why the conductor:** it already has the loop, the database, the RPC to every board, the Keystone integration and Hedi's executor. A rule engine elsewhere would need all of these again.

**Why not in `scheduled_actions` itself:** a scheduled action belongs to exactly one board (`board_uuid NOT NULL`). Rules watch many boards and act on others, so they get their own tables (§10). Hedi's table and API are not touched, and his executor functions are called from the new engine.

## 4. Sources and targets

### 4.1 How the factory maps onto IoTronic

```mermaid
flowchart TB
    F[Factory / project] --> L1[Line A<br/>IoTronic fleet]
    F --> L2[Line B<br/>IoTronic fleet]
    L1 --> M1[CNC mill 1<br/>board, profile cnc_mill]
    L1 --> M2[CNC mill 2<br/>board, profile cnc_mill]
    L1 --> C1[Conveyor<br/>board, type conveyor]
    L2 --> M3[CNC mill 3<br/>board, profile cnc_mill]
```

### 4.2 Selectors

The same selector format is used for the **source** of a rule and for the **target** of each action:

```json
{"boards": ["<uuid>", "..."]}
{"fleet": "<fleet uuid or name>"}
{"profile": "cnc_mill"}
{"board_type": "conveyor"}
{"fleet": "line-a", "profile": "cnc_mill"}
"source"
```

| Selector | Matches | Resolved from |
|---|---|---|
| `boards` | an explicit list | IoTronic `boards` |
| `fleet` | every board of a production line | IoTronic `boards.fleet` |
| `profile` | every machine of a kind | twin `attributes/machine/profile` |
| `board_type` | every board of a type | twin `attributes/boardType` |
| combined keys | intersection (AND) | |
| `"source"` | only for targets: the board that fired the rule | |

Selectors are resolved **at run time**, so a machine added to line A is covered without editing the rule. Only boards in the rule owner's project ever match (§13).

## 5. Triggers

| Type | Fires when | Phase |
|---|---|---|
| `threshold` | a twin property crosses a value and holds it (`for_seconds`), with hysteresis (`clear_value`) | 1 |
| `event` | a discrete change: board goes offline/online (Hedi's webhook watcher already detects it), alarm code set, machine state changes | 2 |
| `schedule` | time based. Stays in Hedi's Scheduled Actions for now; can move here later | – |

Threshold trigger:

```json
{"type": "threshold",
 "property": "spindle_power_kw", "op": ">", "value": 8.5,
 "for_seconds": 10, "clear_value": 8.0}
```

`op`: `>`, `>=`, `<`, `<=`, `==`, `!=`. Strings and booleans only with `==` / `!=`.

## 6. Actions

Each action has a `type`, a `target` (§4.2, default `"source"`), and its own parameters. Actions run **in order**. A rule can also have **`on_clear`** actions, run once when the condition clears, to undo what `actions` did.

| `type` | Does | Calls | Risk | Default mode |
|---|---|---|---|---|
| `notify` | sends an event to subscribers | Hedi's webhook engine | low | auto |
| `twin_desired` | sets desired properties on the twin | `s4t-twin-api` (allow list + audit) | low to medium | auto |
| `board_action` | `DevicePing`, `DeviceEcho`, `DeviceReboot`, `DeviceRestartLR` | `action_board` (existing executor) | ping/echo low, reboot high | per action |
| `plugin` | inject if missing, then `PluginStart` / `PluginCall` / `PluginStop` | inject RPC + `action_plugin` (existing executor) | high | confirm |
| `service` | `ServiceEnable` / `ServiceDisable` / `ServiceRestore` (expose a board port through the tunnel) | `action_service` | high (opens access) | confirm |
| `webservice` | create, enable or disable a webservice on the board | `create_webservice`, `enable_webservice`, `disable_webservice` | high | confirm |

```json
"actions": [
  {"type": "twin_desired", "target": "source",
   "properties": {"feed_override_pct": 80}},
  {"type": "plugin", "target": {"fleet": "line-a", "profile": "cnc_mill"},
   "plugin": "load_logger", "inject_if_missing": true,
   "action": "PluginStart", "parameters": {"reason": "{{rule.name}}", "value": "{{trigger.value}}"}},
  {"type": "notify", "event": "automation.fired"}
],
"on_clear": [
  {"type": "twin_desired", "target": "source", "properties": {"feed_override_pct": 100}},
  {"type": "plugin", "target": {"fleet": "line-a", "profile": "cnc_mill"},
   "plugin": "load_logger", "action": "PluginStop"}
]
```

**Parameter templates** (only these, no code): `{{rule.name}}`, `{{source.uuid}}`, `{{source.name}}`, `{{target.uuid}}`, `{{trigger.property}}`, `{{trigger.value}}`, `{{fired_at}}`.

### 6.1 Notes per action type

- **Twin.** Only **desired** properties, and only those on the allow list (`conf_twin/twin_allowlist.json`) for that machine's profile. Reported properties belong to the device, attributes to the provisioner, so automation never writes them. The conductor calls `s4t-twin-api` with a Keystone token of a dedicated service user (`s4t-automation`), so the audit log says the change was automatic and which rule did it.
- **Plugin.** The plugin must already be registered in IoTronic. A rule references a plugin by name or UUID and never carries code. With `inject_if_missing`, the engine injects it, waits for the board to confirm, then runs the action. If injection fails, the action is not run on that board.
- **Service.** Enabling a service opens a port on the board through `iotronic-wstun` (host ports 50001 to 50100). A rule enabling one should normally have a matching `on_clear` that disables it.
- **Webservice.** Enabling one needs a DNS name, a zone and an email (it obtains an HTTPS certificate for the board). Useful only where DNS is configured, so it is phase 2.

## 7. Fan-out: one firing, many machines

```mermaid
sequenceDiagram
    autonumber
    participant E as Rule engine
    participant D as Ditto
    participant X as Executor
    participant TA as s4t-twin-api
    participant B1 as Mill 1 (source)
    participant B2 as Mill 2
    participant AU as Audit

    E->>D: read twins of the source boards
    D-->>E: Mill 1: spindle_power_kw = 8.9 for 10 s
    E->>E: policy check (mode, cooldown, limits)
    E->>X: run #42: rule, source = Mill 1
    X->>TA: Mill 1: feed_override_pct = 80
    TA-->>X: accepted
    X->>B1: inject load_logger (missing), PluginStart
    X->>B2: PluginStart (already injected)
    B2--xX: board offline
    X->>AU: run #42: Mill 1 ok, Mill 2 failed (offline)
```

- One **run** per firing, with one result per (action, target).
- A failure on one target does not stop the others (*resilience*). The run ends `partial` and shows which machine failed and why.
- `max_targets` in the policy (default 20) refuses a run whose selector suddenly matches more boards than expected, instead of acting on the whole factory by mistake.

## 8. Human in the loop: two modes

Every rule runs in one of **two modes**, chosen when the rule is created and changeable later:

| Mode | When the rule fires |
|---|---|
| **Auto** (`auto`) | the actions run immediately |
| **Needs confirmation** (`confirm`) | a run is created and waits in the approval queue. An operator approves or rejects it in Horizon. Nothing touches a machine before that |

Rules for choosing:

- Anyone allowed to create rules can choose either mode for **low-risk** actions (notify, ping, twin properties on the allow list).
- A rule with a **high-risk** action (plugin, reboot, service, webservice, see §6) starts in *Needs confirmation*. Only a user with an admin role can switch it to *Auto*.
- To try a rule without running anything, use **Test on live data** (§12). It shows which machines match right now and what would happen.

What happens to a run:

```mermaid
stateDiagram-v2
    [*] --> running: fired, mode Auto
    [*] --> awaiting_approval: fired, mode Needs confirmation
    awaiting_approval --> running: operator approves
    awaiting_approval --> rejected: operator rejects
    awaiting_approval --> expired: nobody answers in time
    awaiting_approval --> cancelled: condition cleared before an answer
    running --> succeeded: all targets ok
    running --> partial: some targets failed
    running --> failed: all targets failed
```

- **`approval_timeout`** (per rule, default 10 min): an old request is never run, because the situation may have changed.
- **Withdrawn when no longer needed:** if the value goes back to normal before anyone answers, the request is cancelled on its own, so an operator never approves an action for a problem that is already gone.
- The approval shows **why** the rule fired (property, value, for how long, which machine), **what** will run and **on which machines**. Who approved is stored on the run and in the audit log.

## 9. Trigger state and data rules

Each (rule, source board) pair keeps its own state, stored in the database so it survives a conductor restart.

```mermaid
stateDiagram-v2
    [*] --> armed
    armed --> pending: condition true
    pending --> armed: false before for_seconds
    pending --> fired: held for for_seconds, start a run
    fired --> fired: still true, no repeat
    fired --> armed: back past clear_value and cooldown over, run on_clear
```

- **Once per excursion.** While the value stays high, nothing repeats.
- **`for_seconds`** ignores spikes, **`clear_value`** ignores flapping, **`cooldown_seconds`** (minimum 30) protects the machine.

When the data is doubtful, the engine does nothing:

| Situation | Behaviour |
|---|---|
| property not reported | no transition |
| twin older than `stale_after_seconds` (default 60) | no transition. An offline machine never "holds" a condition |
| Ditto unreachable | pass skipped, logged once per outage |
| value of the wrong type | rule disabled, reason shown on the rule |

## 10. Data model

```mermaid
erDiagram
    automation_rules ||--o{ automation_states : "one per source board"
    automation_rules ||--o{ automation_runs : "one per firing"
    automation_runs ||--o{ automation_run_results : "one per action x target"
    boards ||--o{ automation_states : source
    boards ||--o{ automation_run_results : target

    automation_rules {
        string uuid
        string name
        string project_id
        string owner
        json source
        json trigger
        json actions
        json on_clear
        string mode
        int cooldown_seconds
        int priority
        int max_targets
        bool enabled
    }
    automation_states {
        string rule_uuid
        string board_uuid
        string state
        datetime since
        string last_value
        datetime last_fired_at
    }
    automation_runs {
        string uuid
        string rule_uuid
        string source_board_uuid
        string kind
        string status
        json trigger_snapshot
        string approved_by
        datetime created_at
        datetime finished_at
    }
    automation_run_results {
        string run_uuid
        int action_index
        string target_board_uuid
        string status
        text detail
    }
```

`kind` is `fire` or `clear`. `trigger_snapshot` stores the property, value and duration that caused the run, which is what the approval screen and the history show.

One Alembic migration, chained after Hedi's last one (`down_revision = 'e5f6a7b8c9d0'`). It only **creates new tables**, so it is safe on the production database.

## 11. API

New top-level resource, because a rule is not tied to one board:

| Method and path | Purpose |
|---|---|
| `GET / POST /v1/automation-rules` | list, create |
| `GET / PATCH / DELETE /v1/automation-rules/{rule}` | read, edit, delete |
| `POST /v1/automation-rules/{rule}/test` | evaluate now on live data, return matched boards and the planned actions. Changes nothing |
| `GET /v1/automation-rules/{rule}/runs` | firing history |
| `GET /v1/automation-runs?status=awaiting_approval` | the approval queue |
| `POST /v1/automation-runs/{run}/approve` / `reject` | operator decision |

New policies: `iot:automation_rule:{get,create,update,delete}`, `iot:automation_run:{get,approve}`.

Validation on create and update: known trigger and action types, selectors well formed, plugin exists, twin properties on the allow list for at least one matching profile, cooldown ≥ 30 s, `mode` is `auto` or `confirm`, and `auto` on a rule with a high-risk action requires an admin role.

## 12. Where rules are created: Horizon

Operators create and manage rules in **Horizon**, in the same IoT dashboard as the Overview panel. It is a new page, **Automated Actions**, served by the existing `iot_overview` panel code inside `iotronic-ui`: no new container, one more file mounted for the sidebar entry. The page calls the API of §11 with the operator's own Keystone token, so the operator's roles decide what they can do, exactly as for device actions today.

```mermaid
flowchart LR
    SB[IoT sidebar] --> OV[Overview<br/>machines, twin, activity]
    SB --> AA[Automated Actions<br/>NEW page]
    AA --> Q[Waiting for confirmation<br/>approve / reject]
    AA --> L[Rules list<br/>mode, enabled, last result]
    L --> W[Create / edit rule<br/>4-step form]
    L --> H[Rule history<br/>runs and per-machine results]
    OV -. phase 2: Automate… next to a twin property .-> W
    OV -. badge: N actions waiting .-> Q
```

### 12.1 The page

```
┌ Automated Actions ─────────────────────────────────────────────── [ + Create rule ] ┐
│ Waiting for confirmation (1)                                                         │
│   Protect line A after a fault · CNC mill 2 · alarm_code = "PWF" for 0 s             │
│   will run: feed_override_pct = 50 on Mill 1, Mill 3 · collect_diagnostics on Mill 2 │
│   expires in 8 min                                         [ Approve ]  [ Reject ]   │
├──────────────────────────────────────────────────────────────────────────────────────┤
│ Rule                       Watches            When                      Mode     On  │
│ Avoid a power alarm        Line A mills       power > 8.5 kW for 10 s   Auto     ●   │
│ Prepare a tool change      all CNC mills      tool life < 10 min        Auto     ●   │
│ Remote maintenance         all CNC mills      mode = maintenance        Confirm  ●   │
│ Save energy                all CNC mills      idle for 15 min           Auto     ○   │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

### 12.2 Creating a rule: four steps

```mermaid
flowchart LR
    S1[1. Watch<br/>this machine / list /<br/>line / profile / type<br/>shows how many match] --> S2[2. When<br/>property from the twins,<br/>current value shown,<br/>operator, value, for, clear]
    S2 --> S3[3. Do<br/>add actions, each with<br/>its target; optional<br/>actions when it clears]
    S3 --> S4[4. Mode and review<br/>Auto or Needs confirmation,<br/>cooldown, summary,<br/>Test on live data, Save]
```

1. **Watch.** Pick the machines: one machine, a list, a production line (fleet), a machine profile or a board type. The form shows how many machines match right now.
2. **When.** The property list comes from what the matching twins actually report, with the current value next to each, so thresholds are chosen against real numbers. Then the comparison, the value, *for how long* and the *clear* value.
3. **Do.** Add one or more actions. Each form only offers valid choices: plugins registered in IoTronic, twin properties on the allow list with their allowed range, the board's services, board actions. Each action has its own target (default: the machine that triggered). Optionally add actions to run when the condition clears.
4. **Mode and review.** Choose **Auto** or **Needs confirmation** (Auto is greyed out for non-admins when an action is high risk), set the cooldown, read the summary in plain language, press **Test on live data** to see what would happen now, then **Save**.

The summary reads like: *"When spindle power on any CNC mill of line A stays above 8.5 kW for 10 s, set feed override to 80 % on that machine. Runs automatically, at most once every 5 min. When power drops below 8.0 kW, set feed override back to 100 %."*

### 12.3 Other ways in

- **From a machine (phase 2):** in the Overview machine view, an **Automate…** link next to each twin property opens the form with *Watch* and *When* already filled.
- **From scripts:** the same REST API (§11), for bulk setup or tests. Same roles, same validation.

## 13. Security

- **Project scope.** The engine runs with an admin context (as Hedi's loop does), but every selector is resolved **inside the rule owner's project only**. A rule can never reach another project's machines, even through a fleet name.
- **Two checks.** At creation: is the caller allowed to inject this plugin, enable services, write the twin? At run time: is each resolved target still in the project, and does the plugin still exist?
- **No code in rules.** Plugins are referenced, parameters are data, templates are a fixed list (§6).
- **Twin writes** go through `s4t-twin-api`, so its allow list, value ranges and audit apply to automatic changes exactly as to an operator's.
- **Kill switch.** `[automation] enabled = false` in `iotronic.conf` stops all rules without deleting them.

## 14. Factory examples on the simulated CNC mill

Values and limits from `scripts/s4t_machine_model.py`: power alarm (PWF) outside 3.5 to 9.0 kW, tool life, alarm codes TWF / HDF / PWF / OSF, `energy_kwh`, `machine_state`.

| # | Need | Source and trigger | Actions (target) | on_clear | Mode |
|---|---|---|---|---|---|
| 1 | Avoid a power alarm | line A mills: `spindle_power_kw > 8.5` for 10 s, clear 8.0 | twin `feed_override_pct = 80` (source), notify | feed back to 100 | auto |
| 2 | Prepare a tool change | all mills: `tool_life_remaining_min < 10` | plugin `tool_change_prep` PluginCall, inject if missing (source) | – | auto |
| 3 | Protect the line after a fault | line A mills: `alarm_code != ""` | twin `feed_override_pct = 50` on the other mills of line A, plugin `collect_diagnostics` (source) | feed back to 100 on line A | confirm |
| 4 | Remote maintenance | any mill: `mode == "maintenance"` | service `ServiceEnable` ssh (source), notify | `ServiceDisable` ssh | confirm |
| 5 | Save energy | all mills: `machine_state == "idle"` for 900 s | twin `coolant_on = false` (source) | – | auto |
| 6 | Vibration watch | all mills: `vibration_mm_s > 4.5` for 30 s, clear 3.5 | plugin `vibration_sampler` PluginStart on the whole fleet of the source | PluginStop | confirm |

## 15. Phases

| Phase | Delivers |
|---|---|
| **1** | tables + API, `threshold` trigger, actions `twin_desired`, `plugin` (with inject), `board_action`, `notify`, targets `"source"` and `boards`, **both modes** with the approval queue, **the Horizon page** (list, create wizard, approvals, history, test on live data), audit records |
| **2** | selectors `fleet`, `profile`, `board_type`, fan-out with `max_targets`, `on_clear`, actions `service` and `webservice`, `event` trigger, "Automate…" shortcut from the Overview machine view |
| **3** | read Hedi's `metrics` table as a second data source once it is fed, conflict handling between rules writing the same property (by `priority`) |

## 16. Files

All inside `custom_conductor/patched_files_iotronic/` unless noted. Constraint: the conductor runs **Python 3.6**.

| File | Change |
|---|---|
| `db/sqlalchemy/alembic/versions/f6a7b8c9d0e1_add_automation.py` | new tables (§10) |
| `db/sqlalchemy/models.py`, `db/sqlalchemy/api.py`, `db/api.py` | models and queries |
| `objects/automation.py`, `objects/__init__.py` | objects |
| `api/controllers/v1/automation.py`, `api/controllers/v1/__init__.py` | the API (§11) |
| `conductor/automation/engine.py` | pure evaluator and state machine (no I/O, unit tested) |
| `conductor/automation/targets.py` | selector resolution |
| `conductor/automation/executor.py` | action dispatch, reusing `action_plugin` / `action_board` |
| `conductor/manager.py` | call the engine from the existing loop |
| `common/policy.py`, `common/exception.py` | policies, errors |
| `conf_conductor/iotronic.conf` | `[automation]`: enabled, Ditto URL and read credential, twin-api URL, service user, stale_after |
| `scripts/s4t_twin_api.py` | record the rule name in the audit record when the caller is the automation user |
| `panels/iot_overview/*` | the Automated Actions page (§12): views, URLs, templates |
| `panels/_6006_iot_automation_panel.py`, `docker-compose.ditto.yml` | sidebar entry, one more file mounted into `iotronic-ui` (no new container) |

## 17. Testing

1. **Engine, no Docker:** every transition of §9, every data rule, cooldown and hysteresis, templates.
2. **Selectors:** project scoping, intersection, `max_targets`.
3. **API:** validation table of §11, `auto` refused on high-risk rules for non-admins.
4. **Approval:** a run waiting for confirmation is cancelled when the condition clears, expires after `approval_timeout`, runs once when approved.
5. **End to end** (`scripts/verify_automation.sh`) on the CNC model: example 1 fires once, sets the feed, and restores it on clear. Example 2 injects a test plugin on a board that does not have it.

Prerequisite for plugin, service and webservice tests: a board with Lightning-Rod fully onboarded (not automatic in this stack).

## 18. To agree with Hedi

1. The engine calls his executor functions and lives in the same loop. His `scheduled_actions` table and API stay unchanged.
2. `notify` uses his webhook engine, with a new event type `automation.fired`.
3. Whether time-based scheduling should later move into rules (one place for all automation) or stay separate.
4. Later: feeding and reading his `metrics` table.
