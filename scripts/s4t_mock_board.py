#!/usr/bin/env python3
"""
s4t_mock_board.py

Stands in for a physical board, or for lightning-rod, when no hardware is
attached. It speaks the same WAMP topics a real board would, so nothing
downstream can tell the difference: the bridge, Ditto, the Explorer UI and
the Phase 3 predictor all see an ordinary device.

    publishes  s4t.telemetry.<uuid>.report   with board_uuid, state, ts
    subscribes s4t.command.<uuid>.apply      and applies the delta it receives

Run it against a board UUID that already exists in the `boards` table, so the
twin the provisioner creates and the telemetry this produces line up.

DEPENDENCIES
------------
    pip install autobahn

USAGE
-----
    ./s4t_mock_board.py <board_uuid>
    ./s4t_mock_board.py <board_uuid> --host crossbar --interval 2
    ./s4t_mock_board.py <board_uuid> --drift 0.8 --spike-every 20

    # a realistic machine: a CNC milling machine modelled on the AI4I 2020
    # dataset, with real controls and its four failure modes. See
    # s4t_machine_model.py. --time-scale speeds up machine time so tool wear
    # is visible in a demo (60 = one machine minute per real second).
    ./s4t_mock_board.py <board_uuid> --host crossbar --profile cnc
    ./s4t_mock_board.py <board_uuid> --host crossbar --profile cnc --time-scale 60

    # a bearing wearing out, for the prediction model: 52 recorded readings
    # from the XJTU-SY dataset, one a minute, or one a second for a demo
    ./s4t_mock_board.py <board_uuid> --host crossbar --profile bearing
    ./s4t_mock_board.py <board_uuid> --host crossbar --profile bearing --fast

PROFILES
--------
    basic   the original: temperature drifts, `fan_on` is the only control
    cnc     the simulated CNC mill. Seed its nameplate on the twin once with
            scripts/seed_machine_profile.py so the allow list offers its
            controls.
    bearing replays bearing_demo_input.csv from its first row: `timestamp` plus the 33 vibration
            `features` the bearing model needs. The timestamps are always 60 s
            apart, whatever --interval is, because the model rejects any other
            spacing; the last one falls on the present.
            --fast sends one reading a second. It first keeps reading 1 on
            the twin for 10 s (--hold): run scripts/bearing_ml.py demo <uuid>
            in that time. It makes the model poll fast enough, and clears the
            board's history, which a second replay needs because the model
            refuses readings older than the last one it saw.
"""

import argparse
import asyncio
import csv
import os
import random
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone

BEARING_STEP = 60.0         # seconds between readings, fixed by the model
BEARING_MIN_INTERVAL = 10.0  # the model polls every 5 s; faster would skip readings
BEARING_FAST_INTERVAL = 1.0  # --fast; needs `bearing_ml.py demo` on the model's side
BEARING_FAST_HOLD = 10.0     # --fast; time to start that command


def insecure_ssl_context():
    """Crossbar here serves TLS only with a self signed certificate from the
    local ca_service, so verification is disabled."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def publish(session, topic, **kwargs):
    """session.publish() returns an awaitable only when an acknowledgement is
    requested. A plain fire and forget publish returns None in this version of
    autobahn, and awaiting None raises TypeError."""
    result = session.publish(topic, **kwargs)
    if result is not None:
        await result


def bearing_readings(path, interval, now):
    """The recorded readings with new timestamps: BEARING_STEP apart, and
    placed so that the last one is sent at the moment it claims to be from."""
    with open(path, newline="") as f:
        rows = [{k: float(v) for k, v in row.items() if k != "timestamp"}
                for row in csv.DictReader(f)]
    start = now - timedelta(seconds=(BEARING_STEP - interval) * (len(rows) - 1))
    return [{"timestamp": (start + timedelta(seconds=BEARING_STEP * i))
             .strftime("%Y-%m-%dT%H:%M:%SZ"), "features": features}
            for i, features in enumerate(rows)]


def build_component(args, state, machine=None):
    from autobahn.asyncio.component import Component

    replay = []
    if args.profile == "bearing":
        replay = bearing_readings(args.replay, args.interval, datetime.now(timezone.utc))

    comp = Component(
        transports=[{
            "type": "websocket",
            "url": f"wss://{args.host}:{args.port}/",
            "endpoint": {"type": "tcp", "host": args.host, "port": args.port,
                         "tls": insecure_ssl_context()},
            "max_retries": -1,
        }],
        realm=args.realm,
    )

    @comp.on_join
    async def joined(session, details):
        print(f"[board {args.board_uuid[:8]}] joined realm '{args.realm}'")

        def apply_delta(delta):
            if not isinstance(delta, dict):
                print(f"[board] ignoring malformed command: {delta!r}")
                return
            if machine is not None:
                refused = machine.apply(delta)
                ok = {k: v for k, v in delta.items() if k not in refused}
                if ok:
                    print(f"[machine] applied {ok}")
                for k, why in refused.items():
                    # Not applied, so the twin keeps showing it as not reached.
                    print(f"[machine] REFUSED {k}={delta.get(k)!r}: {why}")
                return
            state.update(delta)
            print(f"[board] applied {delta}, state now {state}")

        # Subscribing here also picks up a retained command published while
        # this board was offline, which is how an outstanding instruction
        # survives a disconnect.
        await session.subscribe(lambda delta: apply_delta(delta),
                                f"s4t.command.{args.board_uuid}.apply")
        print(f"[board] listening on s4t.command.{args.board_uuid}.apply")

        if args.profile == "bearing":
            # `replay` lives outside this handler, so a reconnect carries on
            # where it stopped instead of starting the bearing's life again.
            while replay:
                reading = replay[0]
                await publish(session,
                              f"s4t.telemetry.{args.board_uuid}.report",
                              board_uuid=args.board_uuid,
                              state=dict(state, **reading),
                              ts=reading["timestamp"])
                replay.pop(0)          # only once it was really sent
                print(f"[bearing] {reading['timestamp']}  "
                      f"h_rms {reading['features']['h_rms']:.2f} g  "
                      f"v_rms {reading['features']['v_rms']:.2f} g  "
                      f"{len(replay)} left")
                if args.hold:
                    print(f"[bearing] holding this first reading for {args.hold:g} s. Now run:\n"
                          f"          python3 scripts/bearing_ml.py demo {args.board_uuid}")
                    await asyncio.sleep(args.hold)
                    args.hold = 0
                await asyncio.sleep(args.interval)
            print("[bearing] replay finished, Ctrl-C to stop")
            return

        tick = 0
        last_alarm = ""
        while True:
            tick += 1
            if machine is not None:
                machine.step(args.interval * args.time_scale)
                report = machine.state()
                await publish(session,
                              f"s4t.telemetry.{args.board_uuid}.report",
                              board_uuid=args.board_uuid,
                              state=report,
                              ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                if report["alarm_code"] != last_alarm:
                    print(f"[machine] ALARM {report['alarm_code']}: {report['alarm_text']}"
                          if report["alarm_code"] else "[machine] alarm cleared")
                    last_alarm = report["alarm_code"]
                print(f"[machine] {report['machine_state']:<11} "
                      f"{report['spindle_speed_rpm']:>5} rpm  {report['torque_nm']:>5} Nm  "
                      f"{report['spindle_power_kw']:>5} kW  wear {report['tool_wear_min']:>6} min  "
                      f"parts {report['parts_produced']}")
                await asyncio.sleep(args.interval)
                continue
            state["temperature"] = round(
                state["temperature"] + random.uniform(-args.drift, args.drift), 2)
            if args.spike_every and tick % args.spike_every == 0:
                state["temperature"] = round(state["temperature"] + args.spike, 2)
                print(f"[board] injected a fault spike")

            await publish(session,
                          f"s4t.telemetry.{args.board_uuid}.report",
                          board_uuid=args.board_uuid,
                          state=dict(state),
                          ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            print(f"[board] reported {state}")
            await asyncio.sleep(args.interval)

    return comp


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("board_uuid", help="A uuid from the boards table")
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=8181)
    p.add_argument("--realm", default="s4t")
    p.add_argument("--interval", type=float, default=None,
                   help="Seconds between reports (default 5; bearing: 60, at least 10)")
    p.add_argument("--start-temp", type=float, default=21.0)
    p.add_argument("--drift", type=float, default=0.5,
                   help="Maximum random change per report")
    p.add_argument("--spike-every", type=int, default=0,
                   help="Inject a fault spike every N reports. 0 disables. "
                        "Useful for testing anomaly detection in Phase 3.")
    p.add_argument("--spike", type=float, default=25.0, help="Size of the spike")
    p.add_argument("--profile", choices=("basic", "cnc", "bearing"), default="basic",
                   help="basic: temperature and fan_on. cnc: a simulated CNC mill. "
                        "bearing: recorded vibration readings for the prediction model")
    p.add_argument("--replay",
                   default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "bearing_demo_input.csv"),
                   help="bearing only: CSV with a timestamp and the 33 features")
    p.add_argument("--fast", action="store_true",
                   help="bearing only: one reading a second, timestamps still 60 s apart")
    p.add_argument("--hold", type=float, default=None,
                   help="bearing only: seconds to keep the first reading before "
                        "continuing (default 0; with --fast 10)")
    p.add_argument("--time-scale", type=float, default=10.0,
                   help="cnc only: machine seconds per real second (default 10)")
    p.add_argument("--seed", type=int, default=None,
                   help="cnc only: make the run repeatable")
    args = p.parse_args(argv)

    if args.fast and (args.profile != "bearing" or args.interval is not None):
        p.error("--fast is for --profile bearing, and sets the interval itself")
    if args.hold is None:
        args.hold = BEARING_FAST_HOLD if args.fast else 0
    if args.fast:
        args.interval = BEARING_FAST_INTERVAL
    if args.interval is None:
        args.interval = BEARING_STEP if args.profile == "bearing" else 5.0
    if args.profile == "bearing" and not args.fast \
            and not BEARING_MIN_INTERVAL <= args.interval <= BEARING_STEP:
        p.error("--profile bearing needs --interval between %g and %g, or --fast"
                % (BEARING_MIN_INTERVAL, BEARING_STEP))

    state = {} if args.profile == "bearing" else {"temperature": args.start_temp, "fan_on": False}
    machine = None
    if args.profile == "cnc":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from s4t_machine_model import CncMill
        machine = CncMill(seed=args.seed)
        print(f"[machine] simulated CNC mill, time x{args.time_scale:g}. "
              f"Start it from the twin: run=ON")

    from autobahn.asyncio.component import Component  # noqa: F401  (import check)
    comp = build_component(args, state, machine)

    async def run():
        loop = asyncio.get_running_loop()
        await comp.start(loop)

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("\n[board] stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
