# Local telemetry export

## Sensor output

In **Settings → Connection → Service → RTSS and Windows counters**, choose a
**Sensor output** mode and click **Save**. **Off** is the default for new
settings. The independent **Local HTTP service** section has its own switch.

- **RTSS** sends a ready-made block to RivaTuner Statistics Server. Enable its
  on-screen display as usual. Monitor connects when RTSS is available.
- **External sensors** publishes individual Windows performance counters. Click
  **Register sensors** and approve the one-time Windows administrator prompt.
  Registration is separate from saving the mode and works in the portable
  release. Windows keeps the registration when the selected mode is Off.
  Subsequent monitoring runs with regular user permissions.
  For a source checkout, prepare the registration tool with
  `python -m scripts.build_performance_counter_setup` using the MSVC x64 build
  tools and Windows SDK. The portable build prepares and bundles it automatically.

### Remove the counters from Windows

Click **Remove sensors** in **RTSS and Windows counters**, confirm removal, and
approve the Windows administrator prompt. This removes the entire EcoFlow
Monitor group from the Windows counter catalog, including a registration from
an older release, and preserves the selected output mode. The action is available while
sensor output is Off or set to RTSS. To resume external output, click
**Register sensors** again. If the old counters still appear in an overlay
picker, reopen the picker or restart the overlay program.

### Add the counters to an overlay

Save the **External sensors** mode and wait for fresh station readings. In
**RTSS OverlayEditor**, add a data source
of type **Windows performance counter**. In **MSI Afterburner**, open
**Settings → Monitoring**, enable the bundled `PerfCounter.dll` monitoring plugin
and use its **Setup** dialog to add the counters. Expand **EcoFlow Monitor** and
select each counter you want:

| Counter | Unit |
| --- | --- |
| `Battery percent` | % |
| `Input watts` | W |
| `Output watts` | W |
| `Remaining seconds` | s (estimated) |

If an older version was registered on this PC, use **Register sensors** again
to upgrade the Windows registration. Reopen the counter picker, or restart the
overlay program if it still shows the old `Value` entry. Replace any saved
`Value` sources with the named counters.

Set the label, unit suffix, order and style in your overlay program. You can
also read the same counters in Windows Performance Monitor. Monitor withdraws
each reading when it expires and clears its output on pause, station change,
mode change or exit. A consumer may keep its last rendered value until it
refreshes or reacts to the missing reading.

## Local HTTP service

Enable the HTTP service in **Settings → Connection → Service → Local HTTP service**
and save. The default address is `http://127.0.0.1:9469`. Monitor keeps requesting supported readings
even while its windows are closed. The sensor settings still control EcoFlow
polling. Choose publication after Monitor updates or at a fixed interval.
The standalone Prometheus bridge can expose those snapshots as Prometheus metrics.

| GET path | Data |
| --- | --- |
| `/v1/telemetry` | Latest Monitor snapshot as JSON |
| `/v1/telemetry/stream` | Initial snapshot and subsequent publications as SSE |
| `/v1/telemetry/raw` | Optional SSE feed of incoming HTTPS telemetry responses and MQTT reports |
| `/v1/commands` | Optional SSE feed of integration command starts and results |

Snapshots carry `version: 1`, a UTC `timestamp`, connection `state`, telemetry
`source`, and a `values` object keyed by the same names as the CLI tokens.
`serial_number` and `device_name` are optional top-level fields.

```json
{"version":1,"timestamp":"2026-01-01T12:00:00+00:00","state":"connected","source":"https","values":{"battery_level":66,"input_power":0,"output_power":72}}
```

Each SSE message has a single JSON `data:` line. For example,
`curl.exe -N http://127.0.0.1:9469/v1/telemetry/raw` reads live raw events.
Raw events contain a UTC timestamp, source, and the filtered API payload.
Command events include a UTC timestamp, dispatch ID, integration/profile IDs,
activation or deactivation phase, step, trigger, and outcome. The two optional
feeds deliver events after subscription. Reconnect after a pause, configuration
change, or slow-client disconnect. Monitor keeps no replay history for these feeds.

Two independent settings control the serial number and other private fields.
Both start hidden. Recognized secrets and authorization data are always filtered.
Unknown raw fields can contain private data that the filter does not recognize.
Enabled feeds are readable by local software. Changes apply to future reads.
Data previously collected by external software follows that software's retention
settings.

## Prometheus

Run the standalone adapter with Python 3.11 or newer on the computer running
Monitor. The script uses the Python standard library.

```powershell
python scripts/prometheus_bridge.py --monitor-port 9469 --port 9470
```

Add this job to Prometheus on the same computer.

```yaml
scrape_configs:
  - job_name: ecoflow_monitor
    static_configs:
      - targets: ["127.0.0.1:9470"]
```

All metric names are prefixed with `ecoflow_monitor_`.

| Suffix | Meaning |
| --- | --- |
| `up`, `telemetry_live` | Snapshot service reachable and Monitor connection live, respectively |
| `battery_percent`, `minimum_discharge_percent`, `maximum_charge_percent` | Charge and effective limits in percent |
| `input_power_watts`, `output_power_watts`, `port_watts{port="…"}` | Power in watts |
| `capacity_watt_hours` | Effective capacity in Wh |
| `remaining_time_seconds`, `device_discharge_seconds`, `device_charge_seconds` | Monitor estimate and device times in seconds when available |
| `charging_state`, `ac_output_enabled`, `dc_output_enabled` | Charging state and outlet switches |
| `device_info` | Device name and/or serial number labels when enabled in Monitor |

Each scrape fetches the snapshot on demand. Expired and unavailable readings are
omitted. A missing service yields `ecoflow_monitor_up 0`. Read raw and command
events using their own HTTP paths.

## CLI profile values

Use **Insert token → Monitor values** in a CLI profile's activation or
deactivation editor. A value can be a whole argument or follow a switch with
`=`, for example `{app} --battery={value:battery_level} --watts {value:output_power}`.
The menu lists the available token names. Power is in watts, battery and limits
in percent, capacity in Wh and times in seconds. Output switches use `0` and `1`.
Monitor resolves each profile transition from the same set of fresh readings.
