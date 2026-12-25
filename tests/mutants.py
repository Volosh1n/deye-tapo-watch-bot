"""Break the bot one way at a time in a copy of the project: the tests must fail on each break.

    ./venv/bin/python tests/mutants.py            # all of them
    ./venv/bin/python tests/mutants.py reminder   # only those with "reminder" in the name

The unbroken copy goes first: if its tests fail, the copy is wrong and nothing else is run. A break whose
text is no longer in deye_tapo_watch_bot.py, after a change to the code, is an error: fix its text or drop it.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "deye_tapo_watch_bot.py").read_text()
REMINDER = ('sent(still_on_battery_text(soc, round(grid_voltage), time.time() - power["since"]),\n'
            '                             "grid_voltage_reminder")')
CHARGED = 'sent(charged_text(battery["charged"]), "charged")'

# (what breaks, the text in deye_tapo_watch_bot.py, what it becomes); each text occurs in it exactly once.
MUTANTS = [
    # Deye and the plugs are only read
    ("Deye written to", "if function_code != MODBUS_READ_HOLDING_REGISTERS:", "if False:"),
    ("a plug switched on", "        await device.update()\n        if device.alias != alias:",
     "        await device.update()\n        await device.turn_on()\n        if device.alias != alias:"),
    # Deye: the load and the battery's power, logged
    ("battery power read unsigned", "return value - 0x10000 if value >= 0x8000 else value", "return value"),
    ("battery power signed from one above", ">= 0x8000 else value", "> 0x8000 else value"),
    ("load and battery swapped in the log", "soc, load_power, battery_power,", "soc, battery_power, load_power,"),
    # config.toml: the plugs, or none
    ("a plug without config.toml",
     "    except FileNotFoundError:\n        return [], DEFAULT_NOTIFICATIONS, DEFAULT_RECONNECT_VOLTAGE, None, {}",
     '    except FileNotFoundError:\n        return [Plug("boiler", "Water heater", "water heater", "water heater", None)], '
     'DEFAULT_NOTIFICATIONS, DEFAULT_RECONNECT_VOLTAGE, None, {}'),
    ("a broken config ignored", "        return [], DEFAULT_NOTIFICATIONS, DEFAULT_RECONNECT_VOLTAGE, str(exc), {}",
     "        return [], DEFAULT_NOTIFICATIONS, DEFAULT_RECONNECT_VOLTAGE, None, {}"),
    ("an unreadable config stops the check",
     '    except (OSError, UnicodeDecodeError) as exc:\n'
     '        return [], DEFAULT_NOTIFICATIONS, DEFAULT_RECONNECT_VOLTAGE, f"can\'t read it: {exc}", {}\n',
     ""),
    ("a broken config not logged", '        log.error("config.toml: %s", config_problem)\n', "        pass\n"),
    ("a broken file said every minute", 'if state.get(section, {}).get("problem") != problem and sent(', "if sent("),
    ("a broken file said only once ever", '        state.pop(section, None)\n        return', "        return"),
    ("no note while the config is broken", "if config_note and config_problem is not None:", "if False:"),
    ("the config note on the broken file message itself", "sent(message.format(problem=problem), config_note=False)",
     "sent(message.format(problem=problem))"),
    ("an unknown setting ignored", '    if unknown:\n        raise ConfigError(f"unknown setting', '    if False:\n        raise ConfigError(f"unknown setting'),
    ("a typo in a plug ignored", '        if unknown:\n            raise ConfigError(f"{where}: unknown setting',
     '        if False:\n            raise ConfigError(f"{where}: unknown setting'),
    ("a missing setting not named", '                if setting in REQUIRED_PLUG_SETTINGS:\n                    raise ConfigError(f"{where}: no {setting}")',
     "                pass"),
    ("a setting of another type taken", "            elif not isinstance(table[setting], str):", "            elif False:"),
    ("a blank setting taken", "            elif not table[setting].strip():", "            elif not table[setting]:"),
    ("a key of any letters", "        if not PLUG_KEY.fullmatch(key):", "        if False:"),
    ("the bot's own key taken by a plug", "        if key in STATE_SHAPE:", "        if False:"),
    ("one key or Tapo name for two plugs", "            if (setting, value) in used:", "            if False:"),
    ("the word forms not defaulting to the name", 'table.get("name_to_turn_off", name)', 'table.get("name_to_turn_off", "")'),
    ("another default for is_on", 'plugs_on[0].is_on_word or t("is_on")', 'plugs_on[0].is_on_word or t("are_on")'),
    ("the Deye notice about plugs that aren't there", " for plug in plugs])) if plugs else \"\"", " for plug in plugs]))"),
    ("three plugs joined without commas", 'list=", ".join(words[:-1])', 'list=" ".join(words[:-1])'),
    ("a name's capitals lost", 'f"{names[:1].upper()}{names[1:]} {is_on}"', 'f"{names.capitalize()} {is_on}"'),
    ("the plugs' sections of state.json not checked",
     "(STATE_SHAPE | {plug.key: DEVICE_SHAPE for plug in plugs}).items()", "STATE_SHAPE.items()"),
    # config.toml: [notifications], the levels and the quiet hours
    ("a broken [notifications] stops the plugs",
     '    try:\n        notifications = parse_notifications(config.get("notifications", {}))\n'
     '    except ConfigError as exc:\n        notifications, problems["notifications"] = DEFAULT_NOTIFICATIONS, str(exc)\n',
     '    notifications = parse_notifications(config.get("notifications", {}))\n'),
    ("[notifications] ignored", 'parse_notifications(config.get("notifications", {}))', "parse_notifications({})"),
    ("a broken section not said", "report_problem(state, section, problem, texts[", "report_problem(state, section, None, texts["),
    ("a broken section not logged", '            log.error("config.toml: %s", problem)\n', "            pass\n"),
    ("[notifications] of another type taken", '    if not isinstance(table, dict):\n        raise ConfigError("notifications must',
     '    if False:\n        raise ConfigError("notifications must'),
    ("a typo in [notifications] ignored", '    if unknown:\n        raise ConfigError(f"[notifications]: unknown setting',
     '    if False:\n        raise ConfigError(f"[notifications]: unknown setting'),
    ("quiet hours of another type taken", "        if not isinstance(hours, dict):", "        if False:"),
    ("a typo in the quiet hours ignored", '        if unknown:\n            raise ConfigError(f"[notifications] quiet_hours: unknown',
     '        if False:\n            raise ConfigError(f"[notifications] quiet_hours: unknown'),
    ("a missing end of the quiet hours not named", '            if end not in hours:\n',
     '            if end not in hours:\n                continue\n'),
    ("a time of another form taken", "QUIET_HOURS_TIME.fullmatch(hours[end])", "QUIET_HOURS_TIME.match(hours[end])"),
    ("a time of another type taken", "match = isinstance(hours[end], str) and", "match ="),
    ("the minutes of a time dropped", "int(match[1]) * 60 + int(match[2])", "int(match[1]) * 60"),
    ("from and to the same taken", "        if minutes[0] == minutes[1]:", "        if False:"),
    ("levels of another type taken", "    if not isinstance(levels, dict):", "    if False:"),
    ("an unknown kind of message taken", "        if kind not in DEFAULT_LEVELS:", "        if False:"),
    ("any level taken", "        if level not in LEVELS:", "        if False:"),
    ("plug alerts off", '        if kind == "plugs_on" and level == "off":', "        if False:"),
    ("the levels of config.toml ignored", "Notifications(DEFAULT_LEVELS | levels, quiet_hours)",
     "Notifications(DEFAULT_LEVELS, quiet_hours)"),
    ("the quiet hours of config.toml ignored", "Notifications(DEFAULT_LEVELS | levels, quiet_hours)",
     "Notifications(DEFAULT_LEVELS | levels)"),
    # config.toml: [grid], the voltages the station takes the grid back between
    ("a broken [grid] stops the plugs",
     '    try:\n        voltage = parse_grid(config.get("grid", {}))\n'
     '    except ConfigError as exc:\n        voltage, problems["grid"] = DEFAULT_RECONNECT_VOLTAGE, str(exc)\n',
     '    voltage = parse_grid(config.get("grid", {}))\n'),
    ("[grid] ignored", 'parse_grid(config.get("grid", {}))', "parse_grid({})"),
    ("[grid] unknown to config.toml", '{"plugs", "notifications", "grid"}', '{"plugs", "notifications"}'),
    ("a broken [grid] not said", 'for section in ("notifications", "grid"):', 'for section in ("notifications",):'),
    ("[grid] of another type taken", '    if not isinstance(table, dict):\n        raise ConfigError("grid must',
     '    if False:\n        raise ConfigError("grid must'),
    ("a typo in [grid] ignored", '    if unknown:\n        raise ConfigError(f"[grid]: unknown setting',
     '    if False:\n        raise ConfigError(f"[grid]: unknown setting'),
    ("an empty [grid] not the default", '    if "reconnect_voltage" not in table:\n        return DEFAULT_RECONNECT_VOLTAGE',
     '    if "reconnect_voltage" not in table:\n        return (207, 253)'),
    ("reconnect_voltage of another type taken", "    if not isinstance(voltage, dict):", "    if False:"),
    ("a typo in reconnect_voltage ignored", '    if unknown:\n        raise ConfigError(f"[grid] reconnect_voltage: unknown',
     '    if False:\n        raise ConfigError(f"[grid] reconnect_voltage: unknown'),
    ("a missing end of reconnect_voltage not named", "        if end not in voltage:\n",
     "        if end not in voltage:\n            continue\n"),
    ("true taken for volts", "if isinstance(value, bool) or not isinstance(value, (int, float))",
     "if not isinstance(value, (int, float))"),
    ("nan and inf taken for volts", " or not math.isfinite(value):", ":"),
    ("a dead grid's voltage taken for low", "    if low <= LIVE_GRID_VOLTAGE:", "    if False:"),
    ("high equal to low taken", "    if high <= low:", "    if high < low:"),
    ("the messages marked by the default voltages", '    low, high = reconnect_voltage\n    norm =',
     '    low, high = DEFAULT_RECONNECT_VOLTAGE\n    norm ='),
    ("the promise by the default voltages", "    low, high = reconnect_voltage\n    if low <= voltage <= high:",
     "    low, high = DEFAULT_RECONNECT_VOLTAGE\n    if low <= voltage <= high:"),
    ("whole volts shown with .0", '{"low": f"{low:g}", "high": f"{high:g}"}', '{"low": low, "high": high}'),
    ("the voltages of config.toml kept from the first check only", "    global config_problem, notifications, reconnect_voltage",
     "    global config_problem, notifications"),
    ("the lowest level taken", "return min((notifications.levels[kind]", "return max((notifications.levels[kind]"),
    ("a message of no kind silent", 'default="normal")', 'default="quiet")'),
    ("no quiet hours", "    return start <= minute < end if start < end else", "    return False if start < end else"),
    ("the quiet hours' end in them", "start <= minute < end if", "start <= minute <= end if"),
    ("the quiet hours' start not in them", "start <= minute < end if", "start < minute < end if"),
    ("quiet hours across midnight missed", "else start <= minute or minute < end", "else False"),
    ("quiet hours across midnight only after it", "else start <= minute or minute < end", "else minute < end"),
    ("quiet hours by the time shown", "in_quiet_hours(time.time())", "in_quiet_hours(time.time() if at is None else at)"),
    ("an off message sent", '    if level == "off":\n        return False', '    if False:\n        return False'),
    ("an off message tried again", "        return False\n    log.info(\"sent: %s\" if delivered",
     "        return False\n    if not delivered:\n        return False\n    log.info(\"sent: %s\" if delivered"),
    ("critical silent in the quiet hours", '(level == "normal" and in_quiet_hours', '(level != "quiet" and in_quiet_hours'),
    ("quiet with a sound", 'silent = level == "quiet" or (', "silent = ("),
    ("normal with a sound in the quiet hours", 'and in_quiet_hours(time.time()))', "and False)"),
    ("the unreachable notice of no kind", '                            ["unreachable"])', "                            [])"),
    ("the unreachable notice off sent again", '    log.info("unreachable notice sent" if delivered',
     '    if not delivered:\n        return\n    log.info("unreachable notice sent" if delivered'),
    ("a switch off with plugs on says nothing of them", '                if plugs_on:\n                    return alert_text',
     '                if False:\n                    return alert_text'),
    ("the power-off message at the power's level only", '*(["plugs_on"] if plugs_on else [])', "*([])"),
    # plugs turned off by the bot
    ("every plug turned off", 'if is_on and plug.on_battery == "turn_off" and', "if is_on and"),
    ("turned off again after somebody turned it on", '== "turn_off" and plug.key not in seen_off:', '== "turn_off":'),
    ("a plug seen off not remembered", "                seen_off.append(plug.key)", "                pass"),
    ("a plug turned on instead of off", "await device.turn_off()", "await device.turn_on()"),
    ("the turning off not checked", "        await device.update()\n        if device.is_on:\n", "        if False:\n"),
    ("the turning off checked by the old reading", "        await device.update()\n        if device.is_on:\n",
     "        if device.is_on:\n"),
    ("a plug that didn't obey stops the check", '            except Exception as exc:\n                log.error("%s: can\'t turn',
     '            except ZeroDivisionError as exc:\n                log.error("%s: can\'t turn'),
    ("a failed turning off not logged", '                log.error("%s: can\'t turn it off: %s", plug.key, exc)', "                pass"),
    ("a plug that didn't obey not alerted about", "        left_on.append(plug)\n        if plug.key", "        if plug.key"),
    ("a plug turned off still said to be on", "                is_on = False\n", "                pass\n"),
    ("turned off on the grid too", 'turn_off_plugs(state, power, found) if power["on_battery"] else []',
     "turn_off_plugs(state, power, found)"),
    ("turned off and not said if the light came back first", '        if power.get("turned_off"):\n', "        if False:\n"),
    ("a plug on again still said to be turned off", '            power["turned_off"].remove(plug.key)', "            pass"),
    ("a plug turned off twice before it's said named once more",
     '[key for key in power.get("turned_off", []) if key != plug.key] + [plug.key]', '[plug.key]'),
    ("turned off not in the power-off message", '        lines.append(turned_off_line(turned_off))', "        pass"),
    ("turned off said twice", '            if "plugs_turned_off" in kinds:\n                del power["turned_off"]', "            pass"),
    ("turned off said every minute",
     '                and sent(turned_off_text(turned_off, soc), "plugs_turned_off")):\n            del power["turned_off"]',
     '                and sent(turned_off_text(turned_off, soc), "plugs_turned_off")):\n            pass'),
    ("turned off said before the power-off message", 'and "turned_off" in power and power["announced"]', 'and "turned_off" in power'),
    ("the turned-off message of no kind", '"plugs_turned_off")):', ")):"),
    ("the turning off at the power's level only", '*(["plugs_turned_off"] if turned_off else [])', "*([])"),
    ("a switch off says what was turned off at the switch's cost", "                turned_off = ()\n", ""),
    ("any word for on_battery", "        if on_battery not in ON_BATTERY:", "        if False:"),
    ("plugs turned off by default", 'table.get("on_battery", "notify")', 'table.get("on_battery", "turn_off")'),
    ("a live grid left said as power off", 'kind = "grid_voltage" if left_live_grid(power["voltage"]) else "power_off"',
     'kind = "power_off"'),
    ("back on the grid said as power back", 'kind = "grid_voltage" if power["grid_live"] else "power_back"',
     'kind = "power_back"'),
    ("light back said as power off", 'return grid_back_text(change["voltage"]), "power_back"',
     'return grid_back_text(change["voltage"]), "power_off"'),
    ("light gone again said as power back", 'return grid_gone_again_text(soc), "power_off"',
     'return grid_gone_again_text(soc), "power_back"'),
    ("the grid lost said as power back", 'change["since"] - since), "power_off"', 'change["since"] - since), "power_back"'),
    ("low battery of no kind", 'sent(low_battery_text(low), "battery_low")', "sent(low_battery_text(low))"),
    # the texts
    ("the texts read only once", "    texts, texts_problem = load_texts()\n",
     "    texts, texts_problem = (texts, texts_problem) if texts else load_texts()\n"),
    ("the texts file ignored", "    if not path:\n        return english, None", "    if True:\n        return english, None"),
    ("the texts path counted from the working folder", "ENV_FILE.parents[0] / path", "Path(path)"),
    ("an unreadable texts file stops the check",
     '    except (OSError, UnicodeDecodeError) as exc:\n        return english, f"can\'t read it: {exc}"\n', ""),
    ("a texts file that is not TOML stops the check",
     '    except tomllib.TOMLDecodeError as exc:\n        return english, f"not valid TOML: {exc}"\n', ""),
    ("a text missing from the file not English", "texts, problems = dict(english), []", "texts, problems = {}, []"),
    ("an unknown text not said", 'problems.append(f"unknown text {key!r}")', "pass"),
    ("a text of another type taken", "        elif not isinstance(text, str):", "        elif False:"),
    ("broken braces stop the check", "            except ValueError as exc:", "            except ZeroDivisionError as exc:"),
    ("a text with other fields taken", "            if fields == needed:", "            if True:"),
    ("a text without some fields taken", "            if fields == needed:", "            if fields <= needed:"),
    ("missing texts not said", "    if missing:\n        problems.append", "    if False:\n        problems.append"),
    ("a broken texts file not logged", '        log.warning("texts: %s", texts_problem)\n', "        pass\n"),
    ("a broken texts file not said", 'report_problem(state, "texts", texts_problem, TEXTS_BROKEN)',
     'report_problem(state, "texts", None, TEXTS_BROKEN)'),
    # time
    ("a minute of 61 s", "MINUTE = 60  # seconds", "MINUTE = 61  # seconds"),
    ("an hour of 59 minutes", "HOUR = 60 * MINUTE", "HOUR = 59 * MINUTE"),
    # finding the devices
    ("another plug taken for ours", "if device.alias != alias:", "if False:"),
    ("no search for a device that moved", "    return search(tried)", "    raise RuntimeError('not found')"),
    ("the known IP not read first", '    host = entry.get("host")\n', "    host = None\n"),
    ("an IP left in an old .env read first", '    host = entry.get("host")\n',
     '    host = os.environ.get("DEYE_LOGGER_IP" if name == "deye" else f"TAPO_{name.upper()}_HOST") '
     'or entry.get("host")\n'),
    ("the logger searched in a fixed network", 'subnet = asyncio.run(own_address()).rsplit(".", 1)[0]',
     'subnet = "192.168.0"'),
    ("the Pi's address taken from the probe", 'return transport.get_extra_info("sockname")[0]',
     "return ROUTE_PROBE[0]"),
    ("a missing device searched for every other check", "    return search(tried)",
     '    if entry.pop("searched", False):\n        raise RuntimeError("searched last time")\n'
     '    entry["searched"] = True\n    return search(tried)'),
    ("another account's plug at the old IP not searched past",
     '            log.warning("%s: no answer at %s: %s", name, host, exc)',
     '            log.warning("%s: no answer at %s: %s", name, host, exc)\n'
     '            if "challenge" in str(exc):\n                raise'),
    ("unreachable notice at once", "if now - since < UNREACHABLE_NOTICE_AFTER or", "if False or"),
    ("unreachable notice every minute", ' or now - entry.get("notified_at", 0) < UNREACHABLE_NOTICE_EVERY:', ":"),
    # the switches and the plug alerts
    ("no alert with a plug on", 'if power["on_battery"] and plugs_on:', "if False:"),
    ("alerts on the grid too", 'if power["on_battery"] and plugs_on:', "if plugs_on:"),
    ("a switch not retried", "and sent(text, *kinds, at=power[\"since\"] if announces_switch else None) and",
     "and (sent(text, *kinds, at=power[\"since\"] if announces_switch else None) or True) and"),
    ("a late switch shows the time of sending", 'at=power["since"] if announces_switch else None', "at=None"),
    ("a plug alert shows the time of the switch", 'at=power["since"] if announces_switch else None',
     'at=power["since"]'),
    ("the first run announced", '"announced": first_run,', '"announced": False,'),
    ("a switch before the first run timed", '"since": None if first_run else now,', '"since": now,'),
    ("the return judged by the voltage then", '"grid_live": live if on_battery else power.get("grid_live", False),',
     '"grid_live": live,'),
    ("a dead grid taken for live", "grid_voltage is not None and grid_voltage > LIVE_GRID_VOLTAGE",
     "grid_voltage is not None and grid_voltage > 0"),
    ("a dead grid taken for light in the day", "float(voltage) > LIVE_GRID_VOLTAGE", "float(voltage) > 0"),
    ("the grid going dead missed", 'if power["grid_live"] and not live:', "if False:"),
    ("counts kept across a switch", 'state["power"] = {', 'state["power"] = power | {'),
    ("power back without the voltage", 'lines.append(t("voltage", voltage=grid_voltage_phrase(voltage)))  # at the check',
     'pass  # at the check'),
    ("power back voltage not checked against the norm",
     'lines.append(t("voltage", voltage=grid_voltage_phrase(voltage)))  # at the check',
     'lines.append(t("voltage", voltage=t("volts", voltage=voltage)))  # at the check'),
    # the light back before the station takes the grid
    ("light back not said", "grid_change_text, grid_change_kind = grid_change_text_due(power, soc)",
     "grid_change_text, grid_change_kind = None, None"),
    ("light back said on a live grid too", '        if not power["grid_live"]:\n            note_grid_change',
     '        if True:\n            note_grid_change'),
    ("light back said every check", 'power["grid_change"]["announced"] = True', "pass"),
    ("light back before the power-off message", 'if not change or change["announced"] or not power["announced"]:',
     'if not change or change["announced"]:'),
    ("light back shows the time of sending", 'sent(grid_change_text, grid_change_kind, at=power["grid_change"]["since"])',
     "sent(grid_change_text, grid_change_kind)"),
    ("light back without its kind", 'sent(grid_change_text, grid_change_kind, at=power["grid_change"]["since"])',
     'sent(grid_change_text, "charged", at=power["grid_change"]["since"])'),
    ("light gone again said as back", '    if change["live"]:\n        return grid_back_text',
     '    if True:\n        return grid_back_text'),
    ("light gone again right after power off", '(change["live"] if change else False)',
     '(change["live"] if change else True)'),
    ("a change undone before told still told", '"announced": not change["announced"] if change else False',
     '"announced": False'),
    ("a promise at a voltage out of the norm", "if low <= voltage <= high:", "if True:"),
    # the power going off while the station is on the battery with the grid up
    ("power off on the battery not said", '"voltage": round(grid_voltage),\n                                    "announced": False}',
     '"voltage": round(grid_voltage),\n                                    "announced": True}'),
    ("power off on the battery said every check", 'if power["grid_live"] and not live:', "if not live:"),
    ("power off on the battery said as off again", 'if change["since"] == power.get("light_off_since"):', "if False:"),
    ("power off on the battery without the time on it", 'None if since is None else change["since"] - since', "None"),
    ("power off on the battery timed at the sending", 'None if since is None else change["since"] - since',
     "None if since is None else time.time() - since"),
    ("power off on the battery with an unknown time", "    if on_battery_seconds is not None:\n", "    if True:\n"),
    ("the outage counted from the switch to the battery", 'start = power.get("light_off_since", power.get("since"))',
     'start = power.get("since")'),
    ("low battery counted from the switch to the battery", 'since = power.get("light_off_since", power["since"])',
     'since = power["since"]'),
    # the battery running down
    ("a level announced again", "(lowest_so_far is None or level < lowest_so_far)",
     "(lowest_so_far is None or level <= lowest_so_far)"),
    ("levels above the outage start", 'soc <= level < power["max_soc"]', "soc <= level"),
    ("low battery not retried", 'and sent(low_battery_text(low), "battery_low"):',
     'and (sent(low_battery_text(low), "battery_low") or True):'),
    # the reminder while the grid has voltage
    ("reminder with a sound", REMINDER, REMINDER.replace('"grid_voltage_reminder"', '"grid_voltage"')),
    ("reminder counted though not sent", REMINDER, f"({REMINDER} or True)"),
    ("reminder at an unknown start", ' or power["since"] is None:', ":"),
    ("reminder before the switch is announced", 'power["grid_live"] and power["announced"])', 'power["grid_live"])'),
    ("reminder after the grid went dead", 'power["on_battery"] and power["grid_live"] and ', 'power["on_battery"] and '),
    ("reminder repeated", 'due if due > power.get("reminded", 0)', 'due if due >= power.get("reminded", 0)'),
    ("all missed reminders after a gap", 'power["reminded"] = reminder', 'power["reminded"] = power.get("reminded", 0) + 1'),
    ("reminder not in whole minutes", 'round((time.time() - power["since"]) / MINUTE) * MINUTE //', '(time.time() - power["since"]) //'),
    ("reminder with the voltage of the switch", "still_on_battery_text(soc, round(grid_voltage),",
     'still_on_battery_text(soc, power["voltage"],'),
    # the charge
    ("full charge with a sound", CHARGED, CHARGED.replace('"charged"', '"battery_low"')),
    ("full charge not retried", CHARGED, f"({CHARGED} or True)"),
    ("full at the first reading counted", "if previous is not None and previous < FULL_SOC == soc:",
     "if soc == FULL_SOC != previous:"),
    ("staying full repeated", "previous < FULL_SOC == soc:", "previous <= FULL_SOC == soc:"),
    ("a charge timed from its first low reading", "elif soc < previous or (", "elif soc < previous or False and ("),
    # the day's summary, from the log
    ("no day summary", '        if totals and not sent(day_summary_text(totals), "day_summary"):\n            return',
     "        if True:\n            return"),
    ("day summary with a sound", 'sent(day_summary_text(totals), "day_summary")', "sent(day_summary_text(totals))"),
    ("day summary not retried", '        if totals and not sent(day_summary_text(totals), "day_summary"):\n            return',
     '        if totals:\n            sent(day_summary_text(totals), "day_summary")'),
    ("the summary not waiting for the Deye after midnight", "(not deye_answered and now < end + DAY_GAP)", "False"),
    ("the summary waiting for the Deye forever", "(not deye_answered and now < end + DAY_GAP)", "not deye_answered"),
    ("the light by the station's source", "float(voltage) > LIVE_GRID_VOLTAGE, int(status)",
     "int(status) != GRID_STATUS_OFF_GRID, int(status)"),
    ("NUL bytes kept in the log", 'text.replace("\\0", "").splitlines()', "text.splitlines()"),
    ("a time going back kept", "            if at < previous.at:\n                continue", "            if False:\n                continue"),
    ("the whole log read every time", 'or line[:19] < skip_before:', ":"),
    ("the repeated hour skipped", "local.replace(fold=1).timestamp()", "local.timestamp()"),
    ("the rotated log not read", '        if first and first.at <= since:\n            break', "        break"),
    ("a broken rotated log fails the check", "except (OSError, EOFError, zlib.error):", "except FileNotFoundError:"),
    ("a gap of any length counted", "reading.at - previous.at <= DAY_GAP", "True"),
    ("a gap of exactly 5 minutes unknown", "reading.at - previous.at <= DAY_GAP", "reading.at - previous.at < DAY_GAP"),
    ("no split at midnight", "min(reading.at, end) - max(previous.at, start)", "reading.at - previous.at"),
    ("an outage at midnight not counted in the new day",
     '            if kind == "dark" and counted != outage:\n                totals["outages"], counted',
     '            if False:\n                totals["outages"], counted'),
    ("a gap ending an outage", '            if kind != "dark":\n                outage += 1', '            outage += 1'),
    ("an outage counted at every dark reading", 'and counted != outage:\n                totals["outages"], counted = totals["outages"] + 1, outage\n        elif',
     ':\n                totals["outages"], counted = totals["outages"] + 1, outage\n        elif'),
    ("the waiting after the light is back taken for unstable", "(not previous.on_battery or kind == \"unstable\")", "True"),
    ("unstable after a gap", "reading.on_battery and known and previous.live", "reading.on_battery and previous is not None and previous.live"),
    ("unstable for one reading only", 'not previous.on_battery or kind == "unstable"', "not previous.on_battery"),
    ("unstable not counted", '            if kind == "unstable":\n                totals["unstable"] += overlap',
     '            if False:\n                totals["unstable"] += overlap'),
    ("a day without readings summed up", "    if not seen:\n        return None", "    if False:\n        return None"),
    ("a day of 24 h when the clocks change", 'totals["unknown"] = end - start - totals["light"]', 'totals["unknown"] = 24 * 3600 - totals["light"]'),
    ("minutes not adding up to the day", "    for i in by_remainder[:round(sum(exact)) - sum(minutes)]:\n        minutes[i] += 1",
     "    minutes = [round(value) for value in exact]"),
    ("unstable time not said", "    if unstable:\n        lines.append", "    if False:\n        lines.append"),
    ("unknown time not said", "    if unknown:\n        lines.append", "    if False:\n        lines.append"),
    ("all day said despite a gap", "    all_day = not totals[\"outages\"] and not unknown", "    all_day = not totals[\"outages\"]"),
    ("a state with a bad date kept", '    if callable(shape) and not isinstance(shape, type):\n        return shape(value)',
     '    if callable(shape) and not isinstance(shape, type):\n        return True'),
    # Telegram
    ("silent messages with a sound", 'fields["disable_notification"] = "true"', "pass"),
    ("sent() loses silent", "send_telegram(text, silent, at, config_note)",
     "send_telegram(text, at=at, config_note=config_note)"),
    ("sent() loses the time to show", "delivered = deliver(text, kinds, at, config_note)",
     "delivered = deliver(text, kinds, None, config_note)"),
    ("sent() loses the config note switch", "delivered = deliver(text, kinds, at, config_note)",
     "delivered = deliver(text, kinds, at)"),
    ("sent() loses the kinds", "delivered = deliver(text, kinds, at, config_note)",
     "delivered = deliver(text, (), at, config_note)"),
    ("one failed chat fails the message", "if not delivered:", "if delivered < len(chat_ids):"),
    ("a wrong time of sending", "time.time() if at is None else at", "0 if at is None else at"),
    ("the time to show ignored", "time.time() if at is None else at", "time.time()"),
    # state.json and the service
    ("a state of another shape kept", "if section in state and not fits(state[section], shape):", "if False:"),
    ("optional state fields required", 'else key.endswith("?")', "else False"),
    ("a state that is not an object kept", "    if not isinstance(state, dict):\n", "    if False:\n"),
    ("unwritten state forgotten", "state = unsaved_state if from_memory else load_state()", "state = load_state()"),
    ("a state from memory not written once possible", "if from_memory or json.dumps", "if json.dumps"),
    ("a failed write fails the check", "        save_state(state)\n    except Exception as exc:",
     "        save_state(state)\n    except ZeroDivisionError as exc:"),
    ("a check broken halfway forgets what it sent",
     "    try:\n        check_and_notify(state)\n    finally:\n", "    check_and_notify(state)\n    if True:\n"),
    ("a live-grid return with no voltage says None",
     '        if voltage is not None:\n            lines.append(t("voltage", voltage=t("volts", voltage=voltage)))',
     '        lines.append(t("voltage", voltage=t("volts", voltage=voltage)))'),
    ("state.json written in place", 'written = STATE_FILE.with_suffix(".tmp")', "written = STATE_FILE"),
    ("state.json not flushed to the card", "        os.fsync(fd)", "        pass"),
    ("no wait for the clock", "    if CLOCK_SYNCED.exists():\n        return\n    log.info", "    return\n    log.info"),
    ("a failed check stops the service", "        except Exception:\n            log.exception",
     "        except ZeroDivisionError:\n            log.exception"),
]


def run_tests(source):
    """Run the tests on this source in a copy of the project; return (passed, the first failed test)."""
    with tempfile.TemporaryDirectory() as work:
        copy = Path(work) / "project"
        shutil.copytree(ROOT / "tests", copy / "tests", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "locales", copy / "locales")  # the texts that come with the bot
        (copy / "deye_tapo_watch_bot.py").write_text(source)
        # The tests' temporary folder must be outside the copy: in the project they may read only the code.
        result = subprocess.run(
            [ROOT / "venv/bin/python", "-m", "pytest", "tests", "-q", "-x", "-p", "no:cacheprovider",
             f"--basetemp={Path(work) / 'tmp'}"],
            cwd=copy, capture_output=True, text=True, timeout=300)
    lines = result.stdout.splitlines()
    failed = next((line.split()[1] for line in lines if line.startswith(("FAILED tests/", "ERROR tests/"))), lines[-1] if lines else "")
    return result.returncode == 0, failed


def check(mutant):
    name, old, new = mutant
    if SOURCE.count(old) != 1:
        return "NOT FOUND", name, f"{SOURCE.count(old)} matches in deye_tapo_watch_bot.py"
    passed, failed = run_tests(SOURCE.replace(old, new))
    return ("MISSED" if passed else "caught"), name, failed


def main(words):
    mutants = [m for m in MUTANTS if not words or any(word in m[0] for word in words)]
    passed, failed = run_tests(SOURCE)
    if not passed:
        print(f"the unbroken copy fails: {failed}")
        return 1
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
        results = list(pool.map(check, mutants))
    for outcome, name, detail in results:
        print(f"{outcome:9}  {name:42}  {detail}")
    caught = sum(outcome == "caught" for outcome, _, _ in results)
    print(f"{caught}/{len(results)} caught")
    return 0 if caught == len(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
