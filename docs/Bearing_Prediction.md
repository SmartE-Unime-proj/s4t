# Bearing prediction in Stack4Things

The model from `SmartE-Unime-proj/ML-AnomalypredictionModule` (v1.2.1, commit `ce94107`) runs as one extra container, `bearing-ml`. It reads a board's vibration features from the digital twin and writes its result back to the same twin. Horizon shows it in **IoT > Overview**.

```
device -> bridge -> twin (telemetry)
                      |  GET  /twin/<uuid>/status       every 5 s
                  bearing-ml
                      |  POST /twin/<uuid>/prediction   once per new reading
                    twin (prediction) -> Horizon, and the audit log as prediction.write
```

## Install

From the root of this repository, with the stack running:

```bash
git clone https://github.com/SmartE-Unime-proj/ML-AnomalypredictionModule.git ../ML-AnomalypredictionModule
git -C ../ML-AnomalypredictionModule checkout ce94107

python3 scripts/bearing_ml.py setup

docker compose -f docker-compose.yml -f docker-compose.ditto.yml \
               -f docker-compose.bearing-ml.yml up -d --build
docker exec iotronic-ui apachectl -k graceful
```

Keep every `-f` file you normally use and add the new one last. Where `.env` sets `COMPOSE_FILE` (VM1, VM2), append `:docker-compose.bearing-ml.yml` to it instead.

`setup` creates the Keystone user `bearing-ml` with only the role `twin_predictor`, and writes its password to `conf_ml/bearing.env`. That file is gitignored; `.env` is not, so do not move the secrets there. Run `setup` on each host.

The build needs the Docker registry and PyPI. Build on the VM itself: an image built on an Apple Silicon Mac will not run there.

## Demo: 52 recorded readings in under a minute

Use a board reserved for testing: each write replaces the twin's current prediction. Open it in **IoT > Overview**, then:

```bash
# terminal 1: one reading a second
docker exec -it s4t-ditto-bridge python3 s4t_mock_board.py <board uuid> \
    --host crossbar --profile bearing --fast

# terminal 2, within 10 seconds
python3 scripts/bearing_ml.py demo <board uuid>
```

The replay keeps reading 1 on the twin for 10 seconds, so there is time to start the second command. That command registers the board if needed, clears its history, polls every 0.2 s during the demo and returns to 5 s afterwards. Run the same two commands to repeat the demo.

| Reading | About | Overview shows |
|---|---|---|
| 1 to 19 | | Collecting readings: n of 20 |
| 20 | 30 s after the start | Earlier life, score 0.147 |
| 41 | 50 s after the start | Late-life warning, score 0.525, and a mark in the machine list |
| 52 | 1 min after the start | Late-life warning, score 0.695 |

Overview refreshes every 3 seconds, so it skips some readings; terminal 2 prints every one. The readings come from `scripts/bearing_demo_input.csv`. Their timestamps stay 60 s apart and are moved so that the last one is close to the present. The model needs that spacing.

If terminal 2 says a reading was missed, the 20-reading window has restarted: start both commands again.

Without `--fast` the replay sends one reading a minute. `--interval 10` sends one every 10 s and works with the normal polling: use `add` instead of `demo`, or `recalibrate` on a board used before.

## Prediction history

The twin keeps the latest reading and prediction. The audit log keeps every one, in full, as `telemetry.report` and `prediction.write`. **Prediction history**, on the Prediction card and in the Activity log, puts them side by side: one row per reading with its vibration, score and result, a chart of the score, all 33 features when a row is opened, and a CSV export.

A prediction is matched to its reading by time: its `source_timestamp` equals the reading's `timestamp`. If the log does not hold the reading, the row says so.

The Activity log hides predictions by default, like telemetry. Untick *Hide predictions*, or choose the *Predictions* category, to see the raw records.

`AUDIT_RETENTION_DAYS` in `.env` also limits this history. 0 keeps everything.

## What a real board must send

Its telemetry `state` must contain, from one measurement:

- `timestamp`: ISO 8601 with a time zone, advancing 60 s (±1 s) per reading
- `features`: exactly the 33 numbers defined in the model's README

Any other spacing, or one lost reading, restarts the 20-reading window. The simulated CNC mill reports a single `vibration_mm_s`, which is not enough for this model.

## When there is no prediction

`python3 scripts/bearing_ml.py status` prints the last error.

| Error | Meaning |
|---|---|
| 422 | The twin does not report `timestamp` and all 33 `features` |
| 409 | The reading is older than one already seen: `recalibrate` |
| 404 | No twin for this board |
| 401, 403 | Account or role: run `setup` again, then recreate `bearing-ml` |
| 503 | Keystone or the Twin API cannot be reached |

After repeated errors the model waits up to 60 s between attempts.

## Reading the score

The score estimates whether the bearing is in the last 20 % of its observed life. The model was trained on four bearings at one speed and load (XJTU-SY condition 1, 35 Hz, 12 kN). It is not a failure probability, does not confirm damage and gives no replacement date.

## Remove

Stop and remove the container with `docker compose <same -f files> rm -sf bearing-ml`, then drop the overlay from your command. The twin keeps its last prediction, which Overview marks as not updated.
