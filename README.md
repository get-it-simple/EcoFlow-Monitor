# EcoFlow Monitor

Windows monitoring for **EcoFlow devices**, with optional CLI integrations
and automatic profile selection based on running applications, input power, and
battery charge.

The application uses the official EcoFlow developer API. DELTA 3 MAX is the
user-confirmed working reference. Other model profiles are untested examples
from the API documentation; see [device profiles](DEVICE_PROFILES.md).

Animated examples use demonstration data and cycle through charging,
discharging, and balanced power. The dashboard shows the energy balance and uses
25% background opacity over a gradient.

![Dashboard at 25% background opacity showing charging, discharging, and balanced power](assets/dashboard.gif)
![Minimal widget: charging, discharging, and balanced power](assets/widget-minimal.gif)
![Expanded widget: charging, discharging, and balanced power](assets/widget-expanded.gif)

## Install

Download the machine installer or portable ZIP from
[GitHub Releases](https://github.com/get-it-simple/EcoFlow-Monitor/releases).
The installer installs for all users in Program Files and requests administrator
approval. Windows 10 version 1809 or newer and Windows 11 x64 are supported.

For portable use, extract the ZIP to a writable folder and run `EcoFlowMonitor.exe`.
Installed copies save each user's data in `%LOCALAPPDATA%\GetItSimple\EcoFlowMonitor`.
On first launch after an update, the app copies existing data from
`%LOCALAPPDATA%\EcoFlowMonitor` if the new folder is absent. Portable copies use
their own folder when writable. Updates and uninstall preserve settings, logs and
developer keys. Updates close the installed application safely. Close copies running
in other Windows sessions before updating.

Open **Connection → Service** in the dashboard and enter your official EcoFlow developer access/secret keys.
In **Devices**, click **Load my devices**, select your station and its profile, then save. The list contains your bound
devices. Unsupported telemetry formats can be collected in local diagnostic logs
to help add support. Developer keys are different
from an EcoFlow mobile-app email/password.

<details>
<summary>Running from source</summary>

Use Windows and Python 3.11 or newer. From the repository root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
.\.venv\Scripts\python.exe -m ecoflow_monitor
```

If Python 3.11 is not installed, choose a newer installed version explicitly.
`--settings <path>` selects another non-secret preferences file.

</details>

<details>
<summary>Features</summary>

## Everyday controls

- The dashboard opens on manual startup. Enable **Start with Windows** in
  Appearance to start the installed or portable EXE in the tray after sign-in.
  A Windows notification opens the connection approval when action is needed.
  Use its sidebar for monitoring and settings,
  and enable the adaptive widget when needed. Closing the main window offers
  to save or discard pending changes, then hides it; use the tray menu to exit.
- Launching the application again restores and focuses the dashboard.
  Only one instance runs per user in a Windows session, even from another folder.
- Collapse AC outlets and Other outputs with the centered arrow shown on hover
  or keyboard focus. Compact AC can share a row with Other outputs when space permits.
- Time remaining shows an estimate to the upper charge limit when the battery is
  below that limit and fresh input power exceeds total output, including USB loads.
  Otherwise, fresh AC input shows an infinity symbol whose green contour reflects
  battery charge. A spinner marks an unavailable estimate. Notifications open a
  current-status list with shortcuts to the related settings.
- Press **Ctrl+Alt+NumPad 5** to show or hide monitoring. Change this shortcut and
  assign other actions in **Hotkeys**. A shortcut owned by another
  application is reported as unavailable.
- Resize the widget between a minimal numeric display, compact cards, a larger
  display, or a wide row. Choose readings for Small, Large, or only when expanded
  in Appearance. Small readings can also appear in Minimal and Large. Reorder by
  dragging or using Move up and Move down. Extra readings open in an attached
  details panel without moving the widget. Controls appear on hover or keyboard
  focus. The device name and full connection status are optional. Drag a free
  surface to move it.
- The widget has its own scale, background, pin, position lock and click-through. Click-through requires
  the tray menu and a working recovery shortcut. **Ctrl+Alt+W** restores widget
  controls; the tray offers the same action.
- Open **Integrations** to manage modules. Expand **Integrations** in Monitoring to
  select an enabled integration and profile, then click
  **Apply profile**. Manual selection turns off Auto for that integration only.
  Use **Integration activation history** beside the selector to review manual and
  automatic attempts from the current app session. Exiting the app clears the history.

## Features

- Monitoring cards with input/output power, charge, separate limits, port
  loads, approximate runtime without input power, and estimated time to the charge
  limit while charging (based on input minus output power).
- Optional CLI integrations with their own profiles, activation/deactivation
  actions, ordered rules, global hotkeys, and Monitor readings as command arguments.
- Optional [local telemetry export and Prometheus adapter](scripts/prometheus_bridge.md),
  with a ready-to-display RTSS block or individual Windows performance counters
  for custom overlays.
- Automatic profile selection using running applications, input power, and
  battery charge, with independent Auto controls for each integration.
- Independent interface and widget scale, adaptive metric visibility, and widget background opacity.
- Graphite surfaces, bundled Inter typography, mint actions and shared controls. Percentage
  settings provide both numeric input and a slider.
- Saved preferences, window placement, and English/Ukrainian interface languages.

### Appearance and monitoring status

In **Appearance → General**, set **Main window background opacity** from 0% to
100%. The title bar shows charge, input and output power, and connection status
on pages outside Monitoring. Use **Order of readings in the title bar** to arrange
the three readings. Appearance includes examples that respond to your changes.

Choose Panel, Overlay or Clear for the widget in Appearance. **Background opacity** ranges from
0% (no background) to 100% (solid); Overlay starts at 82%. Text and icons remain
opaque. Clear outlines text and offers a protective background if needed.
Appearance changes preview temporarily; Save keeps them and Cancel restores the
saved appearance. Drafts remain available when switching dashboard pages.

Turn off **Animations** in Appearance to stop energy waves, status motion and
animated value transitions everywhere. Windows animation preferences are also
respected. Animation timing follows elapsed time; heavy load can reduce the number
of displayed frames without slowing the cycle. Animations pause automatically
when neither the dashboard nor widget is visible (a minimized dashboard counts
as unavailable) and resume when either window is visible, if preferences allow.
Clear allows a faint decorative wave while keeping its base background at 0%.

Enable an optional charge limit with its checkbox, or disable it to leave the
limit unset. Manual limits are local fallback values and never change the station.

A stale/offline status retains the last received readings. Hover over the status
for the last successful retrieval time; this is not a device sample timestamp.

</details>

<details>
<summary>Extra details</summary>

## Integrations and automation

Open **Settings > Integrations > Add integration**, or import a JSON module.
Choose the application's local `.exe` or Windows shortcut, configure its CLI
commands and profiles, then enable the integration and save. Modules can be
edited, exported, or removed without rebuilding the application.

To start from the [CLI integration template](examples/integration.template.json),
download it, fill in `label` and `executable`, and use **Import JSON**. Give
each integration a distinct `id`. The template starts disabled. Configure the
commands, profiles, and automation conditions you need before enabling it.

Each integration has independent Auto settings and ordered rules. Application
rules take priority over system rules; the first matching rule wins. Auto waits
for fresh telemetry and an available target application, requires a stable
candidate for five seconds, and allows at least ten seconds between transitions.
An empty rule list leaves the current profile unchanged.

Profile changes run enabled deactivation actions for the previous profile,
followed by activation actions for the new one. Failures stop the transition and
show the command result. **Retry transition** starts the sequence again, so
completed commands may repeat. Disabling an integration or Auto, exiting, losing
fresh telemetry, or finding no matching rule leaves the external state unchanged.
Successful command dispatch does not confirm that an application applied a profile.

The last successful profile is saved locally for each integration. Auto avoids
resending it after sleep or restarting EcoFlow Monitor while the same target
process is still running. Restarting the target application requires a new
application of the matching profile. Auto can recover from a permission failure
once an approved helper connects. A command that may already have run requires
an explicit retry of that profile.

Integration rules use Windows process events when available. A shared check
every two seconds covers process discovery if the event subscription is unavailable.

Monitoring, process tracking, Auto and animations pause while Windows sleeps
or the session is locked. They also pause when the display turns off by default.
Change this in **Settings → Appearance → General → Pause when the display turns off**.
Work resumes automatically once all applicable pause conditions clear. Auto first waits
for new readings and a new target check, then applies its normal stability delay.
Display dimming alone does not pause work. Saved Auto choices, settings drafts and
window visibility are retained. The widget restores its transparent window after
wake without taking focus.

EcoFlow Monitor requests Windows Efficiency mode for its own process where
supported. Windows can still sleep and turn off its display normally. A CLI command
already running can finish within its existing timeout; remaining transition
commands are cancelled. A partial transition may repeat completed commands if Auto
selects that profile again after recovery. Key expiry includes time spent asleep;
expired 1Password keys still require **Get new keys**.

Use a profile's **Technical details** field for comments, shown in profile
tooltips. **Export JSON** includes local paths and rules; review paths before
sharing. If an integration requires administrator rights, approve its separate
helper and Windows UAC prompt. Approve only trusted integrations and executables.

## Settings and saved data

Non-secret preferences use `settings.json` beside the portable executable or
source tree, with `%LOCALAPPDATA%/EcoFlowMonitor` fallback if the directory is not
writable. Choose Windows Credential Manager or 1Password for EcoFlow keys;
keys never go in the JSON file. Close the application before editing settings by hand.

For 1Password, install its desktop app and CLI (`op` on PATH), then enable
Windows Hello and **Settings > Developer > Integrate with 1Password CLI** in
1Password. In **Connection → Service**, choose **1Password**, paste the access
and secret fields' **Copy Secret Reference** links (`op://…`), and fill the latest
keys before loading devices. Save settings to keep the references. Monitoring
keeps keys encrypted in temporary Windows storage for 1–168 hours (24 by default).
Every restart clears this cache and requests keys again. When the time expires,
monitoring pauses and shows **Get new keys**, with a tray notification when available.
1Password controls Windows Hello approval. Key references are masked with an
explicit show action. After a failed request, click the main connection status
to request keys again. Existing Windows credentials are retained when switching.

To store a new pair, choose **1Password** and expand **Save entered keys to 1Password**.
Enter both keys in that section, then the vault and item title, and create the
item. This creates a new Login immediately; save settings to use its references.
Canceling settings leaves the created item in your vault.

Settings use **Save**, **Reset draft**, and **Cancel**. A damaged settings file is
preserved; an explicit recovery Save creates `settings.json.bak` before replacing
it. **Connection → Diagnostics** offers Off, Normal (application actions), and Detailed
(API responses and telemetry processing). Save to apply the mode without restarting.
Known sensitive fields are masked while their presence remains visible; new API
fields may need additional masking. **Show log file in Explorer** selects the current
file. Logs stay locally in the settings directory's `logs` folder. A new file starts
on each local calendar day or before exceeding 3 MiB. Archives are kept for up to
14 days and 100 MiB in total. Turning logging off preserves existing files.

At startup, a confirmation lists the planned connection operations and possible
1Password/Windows Hello and administrator-helper/UAC windows. They run sequentially.
Declining pauses automatic access until you explicitly request it. Device discovery
and monitoring share the current credential session. Device names refresh once at
startup and remain available after saving or restarting.

Choose the telemetry API in **Settings → Connection → Service**. The default
uses MQTT for DELTA 3 MAX, switches to HTTPS polling if the stream is unavailable,
and returns to MQTT when fresh readings resume. **HTTPS only** uses the configured
polling intervals throughout. While MQTT is active, readings update as they arrive.
Monitoring shows the current transport next to the last update when space permits.
**Renew MQTT access** queues behind an in-progress HTTPS request and reconnects
with the replacement access once EcoFlow issues it.

**Collect device diagnostics** requests separate permission to record sanitized
official API responses locally, including when ordinary logging is Off. Nothing is
uploaded, and the saved logging mode stays the same. Review logs before sharing.

## Known limitations

- The verified telemetry profile is based on DELTA 3 Max documentation and a
  supplied runtime log. Other response formats need diagnostic review before
  support can be added. MQTT and selective polling still need live device verification.
  Port power retains the sign supplied by the API.
- Cloud monitoring requires internet, an authorized account-bound device, and
  valid developer keys. Connection settings provide separate update intervals and
  loading ages for main readings, ports and charge limits. Defaults are 30 seconds,
  one minute and five minutes. Widgets request visible readings and dependencies
  of calculations and enabled Auto rules. API failure alone does not prove internet loss.
- Runtime estimates use output power and charge above the discharge floor, only
  with measured zero input and the necessary fresh data. Approximate full-battery
  capacity improves from stable API power, charge-level and remaining-time samples
  during normal monitoring. It is retained per device; manual capacity is the
  fallback until enough samples are available. Charging losses and changing loads
  affect accuracy. Capacity sampling creates no separate polling cycles.
- EcoFlow monitoring is read-only. Manual values and automation never send control
  commands to the station.
- Exclusive-fullscreen games may cover the monitoring widgets.

</details>

<details>
<summary>Supported languages</summary>

| Language | Windows language code |
| --- | --- |
| English | `en` |
| Ukrainian | `uk` |

Choose a language in Settings, or use the system language selected by default.
Language changes take effect when Settings is saved. Missing translations appear
in English.

</details>

<details>
<summary>Contribute a translation</summary>

Copy `ecoflow_monitor/i18n/en/strings.json` into a new Windows-locale directory,
such as `ecoflow_monitor/i18n/de/strings.json`. Translate the values, keep the keys
and placeholders such as `{timestamp}` unchanged, and save the file as UTF-8.
Partial translations are supported through English fallback.

New language catalogs are discovered and packaged automatically; no registry
change is needed. Submit the JSON file to this project on GitHub.

</details>

<details>
<summary>Third-party packages</summary>

| Package | Purpose |
| --- | --- |
| PySide6 | Desktop interface |
| atomicshm | RTSS OSD synchronization on Windows; [MIT license](https://pypi.org/project/atomicshm/0.1.0/) |
| Inter | Bundled interface font; [SIL Open Font License](ecoflow_monitor/ui/assets/fonts/OFL.txt) |
| httpx | Official EcoFlow HTTPS requests |
| paho-mqtt | EcoFlow MQTT telemetry over TLS |
| psutil | Process discovery for integrations and application rules |
| PyInstaller | Portable builds only |
| packaging | Build tooling only |
| pytest | Tests only |
| pytest-xdist | Parallel tests only |

Credentials and global hotkeys use Windows APIs. This independent project is not
affiliated with EcoFlow.

</details>
