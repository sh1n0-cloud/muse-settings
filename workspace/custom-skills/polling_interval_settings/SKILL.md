# Polling Interval Settings

## Know the layers before you touch an interval

- Read every layer that can hold an interval before you change any of them, because the effective cadence is set by the slowest layer, not by the layer you happened to edit.

- Find the outer interval in the hook definition as `poll_interval_secs`, shown by `hooks.list`, and find the inner interval for a source served by the unified gate in `~/hooks/unified/gate.json` as `interval_min` for that source.

- Remember that agent jobs carry their interval in their cron schedule instead, so a watch can look aligned in one tool while a second tool quietly governs it.

- Expect every source in the unified gate to measure its spacing from the last delivery, so a change that lands just after a delivery waits a full inner interval before the next one.

  - In one deployment an answer gate polled every 60 seconds outside and evaluated every 30 minutes inside, and answers submitted just after a delivery waited about 30 minutes while the work looked stalled.

- Distinguish level-triggered sources from change-based ones before you align anything, because a level-triggered source fires whenever its target set is non-empty and its inner interval is only a throttle on re-delivery.

  - An answer gate and a server inbox gate are level-triggered, while a queue driver gate is change-based and fires only when its target set changes (including when it empties), with a long safetynet on top.

  - Setting a level-triggered source to the outer poll interval makes it re-deliver the same set on every poll until the set empties, which was observed in production as five wakes in five minutes after an alignment to one minute.

## Register or update an interval

- Decide the intended effective interval first, then set every layer with that interval in mind so no layer silently overrides the one you meant to change.

- Match the inner interval to the outer poll for a change-based source, and give a level-triggered source a bounded inner interval instead of the outer poll value; five minutes is a reasonable starting point.

- Copy `~/hooks/unified/gate.json` to a backup named `gate.json.bak-YYYYMMDD-<label>` in the same folder before you edit it, so earlier states stay recoverable.

- Run `python3 ~/hooks/unified/validate_gate.py ~/hooks/unified/gate.json` after every edit of that file and keep the change only when it prints OK.

  - Pass the file path as the argument, because the validator errors with a misleading config message when the argument is missing.

- Change one mechanism at a time and re-read both configs afterwards, so a formatting rewrite cannot hide an unintended change in another field.

## Verify the change landed

- Watch `hooks.logs` for the hook after the edit and confirm the polls continue without errors under the new config.

- Treat the first real wake under the new interval as the live proof, and say plainly that the cadence is config-verified but not yet observed until that wake happens.

- Check the gate state file when a wake seems late, because spacing measured from the last delivery can explain a wait that looks like a stall.

## Report the effective interval

- Tell the user the effective interval, meaning the slowest layer, whenever you state how often a check runs, and name the layer that sets it when the layers differ.

- State that a new or changed watch is registered as the hook-version token-free gate and give its name, so the user can tell it apart from an agent cron at a glance.

- Explain that the polling script itself uses no tokens and only a wake runs an agent, so shortening an interval does not by itself raise token cost.

## Available connectors

- Search `muse.connector_search` for a connector and `muse.skill_search` for a related skill when the task depends on a service. This skill itself uses no connector.

- Follow `custom_connector_setup` to create a connector when nothing fits.
