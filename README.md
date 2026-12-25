# deye-tapo-watch-bot

A small service for a home with a Deye hybrid inverter and a battery. Once a minute it reads the inverter over the
home network and tells a Telegram chat when the power goes off and comes back: how long it lasted, the battery
charge, the grid voltage. It warns when the battery runs low and says when it is charged. If power-hungry appliances
on the TP-Link Tapo smart plugs you list (a water heater, a dryer) are on while the home runs on the battery, it
reminds you every minute to turn them off or, if you set a plug so, turns it off itself; the plugs are optional, and
without them the bot watches the power and the battery only. At midnight it sends a summary of the day: hours with and without power and the number of outages.
Which messages come with a sound, which silently, and which not at all, and the quiet hours of the night, are up
to you: by default only the plug alerts must be heard at any hour.
It only reads the inverter and never changes anything in it. The plugs it only reads too, unless you let it turn one
off; it never turns anything on. Errors go to the log.

Installing and running it: [SETUP.md](SETUP.md).
Changing the code: [DEVELOPMENT.md](DEVELOPMENT.md).

## What it works with

- **A Deye hybrid inverter**, through its Wi-Fi logger (the stick that sends the data to the Solarman / Deye Cloud
  app). The bot talks to the logger in the home network, Solarman V5 on TCP port 8899 (`pysolarmanv5`), and reads
  five registers in one request (see [Deye registers](#deye-registers)). It needs the logger's serial number and
  writes nothing.
- **TP-Link Tapo smart plugs**, optional: without them the bot watches the power and the battery only. They are
  read in the home network with `python-kasa` and the Tapo account's e-mail and password: only whether a plug is
  on and its name in the Tapo app. The one command the bot can give a plug is "off", and only
  [if you let it](#turning-the-plugs-off).
- **Telegram**, for the messages: a bot of your own and the chats it writes to.
- An always-on Linux computer with Python 3.11+ and systemd in the same network: a Raspberry Pi (even a Zero W
  is enough), an Orange Pi or the like, an old laptop. After a start the bot waits for the clock to be set from the
  internet, by the mark of systemd-timesyncd (`/run/systemd/timesync/synchronized`; Raspberry Pi OS has it); with
  another time service (chrony, ntpd) that mark never comes, and the checks begin 10 minutes after each start.

Tested only with a Deye SUN-6K-SG05LP1-EU (single-phase, 6 kW, 48 V battery) and its Wi-Fi logger, and with Tapo
P100 plugs (hardware 2.0, firmware 1.4.6). Anything else is untested:

- other Deye inverters: the registers differ between models, and three-phase ones are reported to use another
  register map, so check yours before relying on the bot;
- inverters of other brands, even with a Solarman logger: other registers, not supported;
- other Tapo plugs (P110, P115 and so on) and Kasa plugs: the bot uses only the calls `python-kasa` has for every
  device (find, read, name, on or off, turn off), so the plugs it supports may well work, but none were tried; the tests
  replay what the P100s answered.

## What it says and when

### Power off and back

A power switch is announced once:

- power off: the battery charge, how long the power was on (if the bot saw it come back) and, if something is
  on, what to turn off, or what the bot has [turned off itself](#turning-the-plugs-off); after that, every minute,
  only about the plugs that are on;
- power back: the grid voltage at the check that saw the station back on the grid (marked if outside the norm,
  see below), the charge and how long the power was off (if the bot saw the outage start).

If a switch message didn't get through, the bot repeats it on the next run. The power source, the switch time
and the "announced" mark are kept in `state.json` → `power`; at each switch this record starts afresh.

### The light back while the station waits

After an outage the station takes the grid back only a minute or two after its voltage returns (in the real logs all
37 returns took 1–2 checks). So the first check that sees voltage on the grid while the station is still on the
battery says the light is back: "💡 Power is back, the station will take the grid in 1–2 min" and the voltage
(outside the norm, see below, it promises nothing: "…the station stays on the battery for now"). The usual
power-back message follows when the station takes the grid. If the voltage goes away again before that, the bot says
"🔌 Power is off again, the home runs on the battery" with the charge, and the next return is announced again. The
plug alerts go on while the station waits: it is still on the battery. These messages go as `power_back` and
`power_off` (see [Sound and quiet hours](#sound-and-quiet-hours)), wait for the power-off message, are repeated until they get through and show the time of the check that saw the change; a
change undone before it got through leaves nothing to send. State: `state.json` → `power` → `grid_change`.

### The station on the battery with the grid up

The station can also go to the battery on its own while the grid is up, when it doesn't like the grid voltage
(it did so several times in the real logs). Register 150 measures the voltage on the grid side even on the battery:
~5 V without power, 180 V and more with it. So the bot looks at the voltage at the switch, and if it is above
50 V (`LIVE_GRID_VOLTAGE`), it says not that the power went off but that the station went to the battery while
the grid had voltage, and what voltage. The norm is the voltage range the station takes the grid back in after it
left it: `[grid]` in `config.toml`, copied from the station's settings ([SETUP.md](SETUP.md#the-grid-voltage-configtoml)),
or 186–253 V without it (`DEFAULT_RECONNECT_VOLTAGE`); a voltage outside it is marked. It is a reading, not the bot's guess, but taken once a minute: a spike between checks is not seen
(once the bot found the station on the battery at 240 V, and a minute later it was 254 V).
If the grid had voltage all the time the station was on the battery, on the return the bot says the station is
back on the grid, with the voltage and how long it was on the battery; charge messages then also say how long
the station has been on the battery, not how long the power has been off. If the power goes off meanwhile (the
grid voltage is gone), the bot says so as of any outage, "🔌 Power is off, the home runs on the battery", with the
charge and how long the station has been on the battery; from then on the power counts as off, in the charge
messages and on the return. The light coming back and going again is said as after any outage (above).
State: `state.json` → `power` (`voltage` is the voltage at the switch, `grid_live`, `light_off_since`).

### Reminders while the grid is up

While the station is on the battery and the grid has voltage, every 15 minutes from the switch
(`LIVE_GRID_REMINDER_EVERY`) the bot reminds about it, silently by default (`grid_voltage_reminder`): the voltage of
that check, the charge and how long the station has been on the battery. Short trips to the battery (usually 1–3
minutes) give no reminders. If the power went off meanwhile, there are no more reminders. A reminder that didn't get
through is repeated on the next check; after a gap in checks (the Pi was off) one comes, not all the missed ones.
State: `state.json` → `power` → `reminded` (how many 15-minute periods have been reminded about).

### Fully charged

When the battery charges to 100%, the bot says from what charge and in how long, silently by default (`charged`). The charge is counted
from the last reading at the minimum after which the charge only rose. If the power went off in the middle of
charging, the count starts again from the new minimum. The message comes after any charge, even from 99%; 100% at
the bot's first check is not a charge. If the bot didn't see the charge start, it only says the station is
charged. A message that didn't get through is repeated on the next run. State: `state.json` → `battery`.

### The battery running down

While the home is on the battery, the bot reports how the charge goes down: at 50, 40, 30, 20, 10 and 5%
(`LOW_SOC_LEVELS`), with the charge and how long the power has been off (if the bot saw the outage start). Each
level once per outage and only if the charge was above it in this outage: no messages while charging from the grid,
and an outage that began at 45% skips 50% (the charge is in the power-off message anyway). Wobbles like 40↔41%
give no repeats. If the charge skipped several levels at once (say, the Pi was off), one message comes. A message
that didn't get through is repeated until the power is back; if the next level is passed meanwhile, only that one
is repeated. State: `state.json` → `power` (`max_soc`, `level_reached`, `low`).

### The day's summary

At the first check after midnight the bot sums up the day just over, silently by default (`day_summary`), counting it from its own log
(`deye_tapo_watch_bot.log`, and the rotated copies before it if the day began in them): how long the light was on
and off, and how many outages; a day with the light on all along is just "Power was on all day". The light is the
grid voltage at the home's input (above 50 V), not the station's source. Of the light, the time the station spent on
the battery after leaving a live grid (the voltage wobbling) gets its own line, "of it, the station on the battery
due to voltage swings"; the minute or two the station waits after the light is back is plain light. The time between
two readings of the Deye in the log goes as the earlier one found it, split at midnight. A gap longer than 5 minutes
(`DAY_GAP`; the Pi was off, the Deye didn't answer) is not guessed: the summary gives it as "No data" and then
doesn't say "all day"; so does the time before the bot's first check. The minutes are rounded so that the lines add
up to the whole day (24 h; 23 or 25 h when the clocks change). An outage going on at midnight counts in both days.
If the Deye is silent at midnight, the summary waits up to 5 minutes for a reading, then goes with the rest unknown;
a day with no reading at all has no summary. A summary that didn't get through is repeated on the next run; several
days waiting go in order. Real logs give days of, say, 47 min on the battery with the light on; 5 outages, 14 h 35
min without light; 5 h 10 min of no data (the Pi was off). State: `state.json` → `day` → `next`, the first day whose
summary is not yet sent; it changes once a day.

### Who gets the messages and how they look

Recipients are chat_ids, comma-separated, in `TELEGRAM_CHAT_IDS`; each must first press Start in the bot.
All messages (alerts and "can't reach" notices alike) go to everyone. The first line of each is the time by the Pi's
local clock: for power switch messages, the time of the check that saw the switch, even if the message went
out later; for the rest, the time of sending. Then one item a line: what happened, what to turn off, what the bot turned off, the voltage,
the charge, how long it lasted; what the bot doesn't know has no line. "Can't reach" notices are plain prose.
In the log a message is written on one line, its lines joined with " | ".

The messages are in English or, set in `.env`, in Ukrainian or in texts of your own: see
[SETUP.md](SETUP.md#the-language-of-the-messages). The log is always in English.

### Sound and quiet hours

Each kind of message has a level, set in `config.toml` (`[notifications]`, see
[SETUP.md](SETUP.md#sound-and-quiet-hours-configtoml)):

| Level | How the message comes |
|---|---|
| `critical` | with a sound, at any hour |
| `normal` | with a sound, but silently in the quiet hours |
| `quiet` | always silently |
| `off` | not at all |

| Kind | What | Level by default |
|---|---|---|
| `plugs_on` | a plug on while the home runs on the battery: in the power-off message and the alerts every minute after it; can't be `off` (for no plug alerts, list no plugs) | `critical` |
| `plugs_turned_off` | the plugs the bot has turned off itself: in the power-off message, or a message of its own | `normal` |
| `power_off` | the power is off; off again while the station waits; off after the station had left a live grid | `normal` |
| `power_back` | the power is back; back while the station still waits | `normal` |
| `battery_low` | the battery running down to 50, 40, 30, 20, 10, 5% | `normal` |
| `unreachable` | the Deye or a plug unreachable for 3 hours | `normal` |
| `grid_voltage` | the station on the battery though the grid has voltage: the switch and the return to the grid | `normal` |
| `grid_voltage_reminder` | the reminders every 15 minutes while it stays on the battery so | `quiet` |
| `charged` | charged to 100% | `quiet` |
| `day_summary` | the summary of the day | `quiet` |

The quiet hours, say 01:00–09:00, are optional; without them `normal` always comes with a sound. They go by the Pi's
local clock, may run across midnight (23:00–07:00), and take in their start but not their end: at 09:00 a message
comes with a sound. What counts is the time a message is sent: one held back by Telegram at 08:59 and sent at
09:00 comes with a sound, showing 08:59 on its first line.

The power-off message with a plug on is about both, so it comes at the higher of the two levels: at night too, with
a sound. If the power-off kind of that switch (`power_off`, or `grid_voltage` when the station left a live grid) is
`off`, the message says only what to turn off, as the alerts after it do. An `off` message counts as sent: what
waits for it goes on (the light back while the station waits comes after the power-off message, sent or not), and
it isn't tried again. The plugs the bot has turned off itself count the same way (`plugs_turned_off`), so by default
such an outage makes no sound in the quiet hours; if the power-off kind is `off`, they get a message of their own. The log says it as "not sent, off in config.toml". The messages about a broken `config.toml`
or texts file are `normal` and can't be changed.

A broken `[notifications]` (an unknown kind or level, a time not as "HH:MM", `plugs_on = "off"`) doesn't stop the
bot or the plugs: it says at once what is wrong, and until it is fixed the messages come as by default, without
quiet hours. The problem is said again if it changes, or comes back after a fix. State: `state.json` →
`notifications`. A broken `[grid]` is the same: said at once, and until it is fixed the norm is 186–253 V. State:
`state.json` → `grid`.

### A slow Telegram

If Telegram didn't answer within 15 s, the bot treats the message as not delivered and repeats it on the next check.
With a bad connection Telegram may take a request but answer late, and then copies arrive (once, after the power
came back, 4 identical "power is back" messages arrived, and the attempts of the first 4 minutes never did). This is
on purpose: a copy is better than a lost message.

### The plugs

The plugs are listed in `config.toml` (with the [sound settings](#sound-and-quiet-hours), if any): any number of them, or none. Without `config.toml`, or with no plugs in it,
the bot watches the station only: no plug is read or searched for, and `.env` needs no Tapo account. Its keys,
with examples in English and Ukrainian: [SETUP.md](SETUP.md#the-plugs-configtoml). One of them, `on_battery`, says
whether the bot only tells you that the plug is on, or turns it off: see [below](#turning-the-plugs-off).

`config.toml` is read at every check, so a change needs no restart. A broken one (not valid TOML, a missing or
unknown setting, two plugs with one key or one name in the Tapo app) doesn't stop the bot: it says at once what
is wrong, puts "config.toml is broken" on the last line of every message after that, and reads (and turns off) no plug until the
file is fixed; the station is watched all the same, with the messages as by default, without quiet hours. The problem is said again if it changes, or comes back after
a fix. State: `state.json` → `config`.

### Turning the plugs off

By default the bot only says that a plug is on. A plug with `on_battery = "turn_off"` in `config.toml` it turns off
itself, in the same check that finds the home on the battery: in an outage, and when the station has left a live grid
just the same. The power-off message then says so: "⚠️ Turned off the water heater and the dryer".

- It turns off what was on when the home went to the battery, once. A plug it has seen off since then, whoever turned
  it off, is yours: turn it on, and it stays on, with the alert every minute as for any plug, until the next outage.
- When the power is back, it neither turns the plugs on nor asks you to.
- Before the command it checks the plug's name in the Tapo app, as at every reading, so another plug that got the old
  address is never touched; after it, it reads the plug again. If the plug is still on or didn't take the command, the
  bot says to turn it off, as without this setting, and tries again every minute. A plug that doesn't answer at all it
  turns off once it does, if it is on.
- If Telegram didn't take the message, the bot repeats it, after the power is back too.
- Without a reading of the Deye it doesn't know what the home runs on, and turns nothing off.

State: `state.json` → `power` → `seen_off` (the plugs seen off since the switch) and `turned_off` (those the bot
turned off and hasn't said so yet).

Turn off only what may lose its power at any moment: a heater may, a tumble dryer in the middle of a cycle had better
not (hot laundry stays in the drum without the cool-down).

### Read only

Deye is only read (Modbus 0x03 through the Wi-Fi logger, port 8899); nothing is written.
This is built into the code: `ReadOnlySolarman` refuses to send any Modbus request but 0x03.
The guard relies on the internals of `pysolarmanv5` 3.0.6: re-check it when the library is upgraded.

## Finding the devices and an IP that changed

Fixed addresses aren't needed, and `.env` has none: the bot
finds the devices itself and remembers each address in `state.json`. If a device has no known address yet (the
first start) or can't be read at it, the bot looks for it on the network. That covers no answer, a plug with
another name, and a plug that doesn't take our password: once the router hands out the addresses anew, the old
one may go to a plug of another Tapo account (it has happened). The search:

- the Deye logger: among `x.x.x.1–254` of the Pi's own address with port 8899 open; only the logger with our
  serial number answers. The Pi's address is what the system picks for a UDP socket "connected" to `192.0.2.1`
  (reserved for documentation): a UDP connect sends nothing;
- a plug: by Tapo broadcast discovery, by its `tapo_name` in `config.toml`.

The search runs in the same check, so a message that is due goes out in that check too, only 5–15 s later.
While a device is missing, every check searches for it again, so one that comes back to the network late
(say, a plug still starting after a power cut) is found in the first check after that. The address found is
remembered in `state.json`.
If a device is unreachable for 3 hours in a row, the bot says so once a day until it's fixed.

## What it survives

`state.json` is written to a temporary file, flushed to the card and only then replaces the old one,
so a reboot or a power loss in the middle of writing doesn't corrupt it.

What could otherwise fail a check every minute, or repeat a message every minute, is handled:

- a section of `state.json` (`power`, `battery`, a device) without a field the code reads or with a field of
  another type, say after a change of its format or a hand edit, is dropped with a warning in the log and starts
  afresh, as at the bot's first run (for `power`: the source as it is at the next check, no switch announced);
- if `state.json` can't be written (a card gone read-only), the error goes to the log and the service goes on
  from the state in its memory, so the messages already sent aren't sent again; it writes the file as soon as it
  can; a restart of the service loses that memory;
- if a check breaks halfway (a bug), what it has sent so far is still written down, and the error goes to the log.

The tests check that every `state.json` the bot writes passes its own check of the shape.

A Pi reboot doesn't disturb the timers: the times of the power switch and of the charge start are kept in
`state.json`, and a switch that happened while the Pi was off is noticed on the first check. The Pi Zero has no
clock battery: after a power loss it starts with the time saved before it went off, until it gets the exact time
from the internet (once it was ~5.5 min behind for 2 min). So after boot the bot waits for the clock sync
(`/run/systemd/timesync/synchronized`), but no longer than 10 minutes, or a broken sync would silence it forever.
On a `restart` of the service without a Pi reboot it doesn't wait.

## Deye registers

| Register | What | Units |
|---|---|---|
| 150 | grid voltage (on the grid side, measured on the battery too) | 0.1 V |
| 178 | load: the power the home takes | W |
| 184 | battery charge | % |
| 190 | battery power, signed: above 0 it discharges, below 0 it charges | W |
| 194 | grid status: 0 = off-grid (on the battery), 1 = on-grid | — |

Checked on the SUN-6K-SG05LP1-EU: with the power off 194 = 0, grid voltage ~5 V, 0 Hz, the battery discharges;
with the power on 194 = 1, ~217 V, 50 Hz, the battery charges. At night, with no solar power, the power taken from
the grid (register 169) was the load (178) plus the battery's charge (190) plus ~50 W the inverter itself used.

The load and the battery's power go only to the log, in each reading's line
(`deye: grid 238.5 V, grid status 1, SOC 100%, load 1882 W, battery -44 W -> grid`), for a chart of them, say;
no message uses them.

## License

MIT: [LICENSE](LICENSE).
