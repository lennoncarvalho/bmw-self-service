# BMW Self Service

Personal-use Python desktop app for BMW diagnostics, CBS, local service history
and coding over an ENET cable. Broad source-supported F/G/U/I coverage is the
goal; the current milestone is macOS source use with ISTA 4.29/HSFZ contracts.
Implementation and offline checks do not establish universal vehicle validation.

- [Plan](plan.md): wanted features and approved behavior.
- [Data guide](docs.md): source locations, recovered contracts and reproduction.
- [Tasks](tasks.md): remaining implementation and physical acceptance work.
- [Visual design](DESIGN.md): shared appearance and component rules.
- [Contributor rules](AGENTS.md): workflow, safety and quality gate.

## Run

Use Python 3.13 and the existing project virtual environment/dependencies:

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 main.py
```

For Windows activation use `.venv\Scripts\activate`. Windows and packaged-release
acceptance are later work. Runtime databases/job assets must already be generated;
see [asset reproduction](docs.md#reproducing-assets). Launching the app never
requires reference applications, source folders or REA.

## Connect and inspect

Connect the ENET cable to the computer's Ethernet adapter and the vehicle's OBD
port, using the vehicle's appropriate ignition/diagnostic state. Launch read-only
for observation:

```sh
.venv/bin/python3 main.py --debug --read-only
```

Select the series hint and Ethernet adapter, then connect. Discovery and exact
ECU identities determine support; year/chassis alone do not. Optional read
failures remain visible without discarding a valid connection. Service status
requires the explicit **Read service status** action.

Open **Functions** for supported lamp tests, component readings, wiper service
position and interior mirror darkening. On a lamp card, secure the parked vehicle
and confirm the conditions before switching the lamp on. **Switch off** ends
a timed lamp test early. The dialog shows the ECU result and lets you record what you see.
**Walk-around Lights** runs the supported exterior stages in order or lets you
select one. **End inspection** stops the active stage.
Bundled DEMO also offers **Speaker test tone**. It shows the virtual stereo
outputs and simulates a 100 Hz tone with a three-second stop timer.
The wiper card shows the stalk sequence for your vehicle and reads blade position
where supported.

DEMO mode in the gear menu connects a local virtual HSFZ vehicle through the
normal readers and write workflows. Simulated changes survive reconnects;
restarting the app or **Reset DEMO vehicle** restores the initial vehicle state.
DEMO records remain isolated under `~/BMW-Tool/demo/` and are retained after reset.
To preview a recorded HSFZ session, run
`python3 scripts/build_demo_profile.py --capture <debug-session.log>`, then
enable or reset DEMO. Add `--observed-mil off` or `--observed-mil on` if you
observed the lamp yourself and the log has no lamp read. DEMO uses the private
`~/BMW-Tool/demo/captured_vehicle.json` when present. Choose **Reset DEMO to bundled vehicle**
in the gear menu to exercise the synthetic service functions. Physical behavior
requires vehicle observation. Writes require exact source-backed gates,
confirmation and the state required by each feature. History shows staged
local records; it cannot read or
back up the existing car history. Replacement irreversibly removes omitted
entries. No operation is automatically replayed after an uncertain outcome.

Session logs go in `logs/` inside the app root, independently of the launch
directory, with `~/BMW-Tool/logs` as a reported fallback if that location is
unavailable. If neither location works, startup continues with console logging.
The log directory and files use owner-only permissions, including rotated segments.
Files always retain DEBUG request/reply details; `--debug` also shows
them on the console, and `--no-log` disables file logging. Each session retains
up to six 10 MiB segments; include rotated segments when sharing a large session.
Logs contain full vehicle identifiers. Existing `~/BMW-Tool/logs` files are preserved.

`~/BMW-Tool/cbs` stores reset intent/results and `backups` stores coding baselines
and outcomes. Keep these durable operation data until explicitly deleted. Service
history is a temporary staging area: **Load from file** and **Write to file** are
explicit actions, with no autosave, saved write journal or save prompt. Leaving
the page, disconnecting or closing discards the staged list. **Write this entry**
appends one record; **Write to car** replaces car history with every displayed
entry after confirmation. Existing files under `history` remain untouched. `investigations`
contains development research only and is never read or created by the running app.

## Development

```sh
scripts/preflight.sh          # full Ruff lint, format check and mypy
scripts/preflight.sh --fix    # safe lint fixes/formatting, then full gate
bash scripts/build_native.sh # native interpreter library
```

No automated suite is maintained under the current owner policy. Use focused
one-off source/native/Qt checks when appropriate; a green static gate is not
vehicle acceptance. CI also runs `pip-audit` separately from preflight.

Project skills under [`.agents/`](.agents/README.md) are development utilities.
See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and `licenses/` for included
third-party notices. This is a personal-use project, not a validated public release.
