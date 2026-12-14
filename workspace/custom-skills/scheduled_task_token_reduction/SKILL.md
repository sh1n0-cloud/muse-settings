# Scheduled Task Token Reduction

## Register new polling on the gate mechanism

- Build every new polling or watch job on the gate mechanism by default, because a bare agent cron pays the full agent startup cost on every run and most runs of a watch find nothing.

- Split the job into a hook script that polls the condition, a deterministic part that owns any mechanical judgement and state change, and an agent that wakes only when real work exists and only delivers or decides.

- Poll with a bounded check that costs no tokens, such as file presence, a registry or state diff, a read-only database query, or a flag file read over SSH. Prefer adding an item to the unified gate in `~/hooks/unified/gate.json` when one of its built-in source kinds fits; write a dedicated hook script in bash under `~/hooks/scripts/` only when none does. End each poll silent when nothing changed and wake with only the payload the agent needs when something did.

- Keep state writes with one deterministic writer when several chats or jobs read the same state, and leave any cron on the delivery side only, because two agents updating the same record race and lose each other's changes.

- Add a low-frequency safetynet run of the full check, such as every 6 hours, whenever a missed wake would matter, because a gate bug then costs hours of delay instead of a lost event.

- Register a bare agent cron only when no script can check the condition cheaply or the periodic content is itself the work, and write that reason into the job definition so a later review does not mistake the exception for an oversight.

## Measure first

- Measure before changing anything, because an empty run still pays the full startup cost of an agent launch. In the deployment this skill was distilled from, the measured baseline over 7 days was 6,992 runs in total, 6,271 of them (89.7 percent) ending with nothing to report, and those empty runs taking about 265 million of the about 328 million input tokens, 80.8 percent of all input. The measured floor was about 20,000 input tokens for the lightest run and about 26,000 on average for the lightest poll job.

- Read per-run input and output tokens from the run records with `muse.db`: join the scheduled run records to the per-message token usage records through the agent ancestry, so a run count includes the tokens of the subagents under its worker. Verify which usage table is actually populated in your deployment before trusting it; an empty look-alike table is never the source.

- Report each candidate job with its run count, its empty-run share, and its average input tokens per run over the last 7 days. Pick targets from those numbers, never from a feeling about which job looks wasteful.

- Keep a running note of the measured baseline, each applied change, and its measured result, and read it before proposing a change so a settled decision is not re-proposed.

## Choose the method

- Prefer a gate when the job only acts on a condition a script can check, because a hook script spends no tokens and wakes the agent only when work exists. A space database can be opened read-only from a script, so space state can drive a gate without the model.

- Move deterministic judgement out of the model when the job mostly filters candidates, by adding an action or script that returns only the candidates and leaving the agent just the notification or decision step.

- Widen the interval when the watch tolerates delay, because going from 10 to 20 minutes halves the launches. Never widen a watch whose value is immediacy.

- Narrow what one run reads when the job must run every time, instead of reducing how often it runs.

- Check for an applied marker before gating a job whose records carry none, because the gate then has to track the applied position itself or it will drop records. Sequence such a gate after the change that adds the marker.

- Treat a runonce job that fired long ago as cleanup material. A gate script can scan definitions hourly and wake an agent only to list expired ones, and the deletion itself stays with the agent or user who is allowed to delete job definitions.

## Switch safely

- Run every new gate in shadow mode first, recording each poll's evaluation so what it would have woken can be reconstructed without doing the work. Switch to live only after a comparison window shows zero false negatives against the old path. For a change-based gate, which the unified gate cannot shadow-compare directly, reconstruct would-be wakes offline from each item’s logged digest, count, and evaluation status (compare consecutive polls and apply the configured timing rules), or run it live alongside the old path with the old path still delivering.

- Keep the old job definition in place, disabled, when you switch, so the change can be rolled back. Add a low-frequency safetynet run of the old full check when a missed wake would matter.

- Retire the rollback copy one month after the switch, once the successor has run stably for a month, by surfacing it as a deletion candidate and deleting only with the user's approval. Never auto-delete a rollback copy.

- Verify the switched path end to end with one real firing before calling it done. A gate that has never woken on real data is unverified, however clean its script looks.

- Leave a gate untouched while it is in its shadow comparison window, until that window's results have been reviewed.

## Report honestly

- Label every projected saving as an estimate until run records show the target job input tokens actually falling after the switch. Never present an estimate as a measured reduction.

- Record each applied change and its measured result in the running note, so the next review starts from evidence instead of recollection.

## Available connectors

- Use `muse.skill_search` to find a related skill and `muse.connector_search` to find connectors. This skill itself uses no connector.

- If nothing here fits, look on the web for a maintained API or MCP server and set it up with the `custom_connector_setup` skill, or build what the task needs.
