# TypeSafe (Jev): the data rule, the verdict log, and the house rules

This is the policy that governs every use of the TypeSafe System One endpoint from this fleet. The client that enforces it is `plugins/fleet-core/scripts/fleet_commons/typesafe_client.py`; the command-line front door is `plugins/fleet-core/scripts/jev.py`.

The named verbs and the sweep can also reach Liquid and Fastino, through the decision router described in §9. The data rule in §1 and the house rules in §3 apply to all three vendors.

Read this before wiring a judgment into any skill, hook, or command.

---

## 1. The data rule — what may leave the machine

State sent to TypeSafe, Liquid or Fastino leaves this machine and reaches a third-party vendor. The rule below was decided once and is recorded in `docs/engineering-journal/DECISIONS.md`; it is not a per-caller judgment.

### May be sent, after redaction

Issue bodies, plan and requirements text, code-review findings, diffs, commit messages, file paths,
and the repository's own policy documents. This is content this fleet already sends to other model
vendors through the external-engine HTTP bridge, so sending it here creates no new class of
exposure. The sweep may send, after redaction, the changed function, the changed block with 20 lines
on each side, and a whole file of at most 400 lines. The sweep returns at most 60 items and spends
at most $1. Inside an item the questions are listed most likely first, and questions with the same
probability keep the question bank's order.

A short summary of one takeaway from a Personal agent session or trace may also be sent, to all
three vendors, once `prepare_state()` has redacted it. The operator settled this on 2026-12-22
(decision D1 of issue #440), and the `memory-curate` verb is what uses it. Redaction does not show
where a summary came from. The caller must check, before it calls, that the text is from Personal
work and is a summary, not a transcript. Nothing in this package can check that for it.

### May never be sent

Credentials of any kind, raw session transcripts, customer content, and anything from the Job area or the work laptop, summaries included. A transcript is excluded even after redaction: it is long, it is uncontrolled, and it routinely contains material nobody vetted for this purpose.

### The rule is a mechanism, not a promise

Redaction is not something a caller remembers to do. `prepare_state()` redacts and then truncates, and it stamps its output with a marker; `build_body()` refuses any state without that marker. There is no path from a caller to a transport that skips it, including from inside the client module itself. The test `test_redaction_is_on_the_only_path_to_a_transport` asserts exactly this.

### What redaction replaces

Every match is replaced with the literal `[REDACTED]`.

| Shape | Example |
|---|---|
| Bearer tokens | a scheme word followed by the secret |
| Named assignments | a secret-shaped name, an equals sign, and the value |
| Private-key blocks | a PEM header and footer around the key material |
| Vendor key forms | Amazon access key identifiers, GitHub `ghp_`-style tokens, `sk-` prefixed keys |
| Secret-named mapping keys | values under `api_key`, `secret`, `token`, `password`, `credential`, `private_key`, `authorization` and compound names such as `access_token` |
| High-entropy runs | 40 or more characters from the base64 alphabet with a Shannon entropy of at least 4.0 bits per character |

Token accounting names survive in mapping keys and text assignments. The client
recognizes `token_` or `token-` followed by `count`, `counts`, `delta`, `deltas`,
`budget`, `usage`, `limit`, `limits`, `cost`, `rate`, `window`, `total` or `estimate`,
regardless of case. It also preserves totals such as `max_tokens`, `prompt_tokens`
and `completion_tokens`. The client still checks the value for secrets. For
example, it keeps `token_budget: 640000` and redacts a key placed in that field.

The high-entropy rule deliberately does **not** fire on a line that looks like a lock-file integrity hash. Without that exemption the first real diff sent would arrive as mostly placeholders, and the answer would be wrong in a way no ordinary test catches. This catalog has no `uv.lock`. `test_a_long_repository_path_survives_redaction` keeps a long path from being shredded.

### The key itself

`TYPESAFE_API_KEY` is read through an injected environment reader at request-build time and placed only in the `Authorization` header. It is not a field of any result, it is never logged, and it is never interpolated into an exception message — vendor exceptions are re-raised with text this repository composes, so a vendor string quoting request details cannot reach a log unexamined. This holds on both transports: the SDK is handed the key explicitly rather than being left to read the environment through its own code.

`FASTINO_API_KEY` and `LIQUID_API_KEY` follow the same rule. Fastino's key travels in an `X-API-Key` header and Liquid's in `Authorization`. A redirect to another host loses both headers, whatever their letter case. A redirect from HTTPS to HTTP is refused, even on the same host.

Because the key lives only in the header, `jev ask --dry-run` is safe to print and safe to paste into an issue.

---

## 2. The verdict log

Every answer is recorded outside any model's context, so the evaluation harness has something real to score and so an operator can audit what was asked.

### Where it lives

`~/.claude/typesafe/verdicts.jsonl` by default, overridable with `INFIQUETRA_TYPESAFE_LOG_DIR`.

The home directory, not the repository, and that is load-bearing. Agents here run in git worktrees under `.claude/`, which is git-ignored, so a repository-rooted log would be per-worktree and would vanish with the worktree — taking the accumulated evidence with it. This matches where `audit_store.py` puts the delegation audit store, for the same reason.

### The record

One JSON object per line, appended, never rewritten.

| Field | Meaning |
|---|---|
| `kind` | `verdict`, `override`, or `invalidation` |
| `decision_id` | which judgment point asked; the join key the harness scores on |
| `state_hash` | a hash of the state, never the state itself |
| `questions_hash` | a hash of the question set |
| `answer` | the typed answer as returned |
| `confidence` | the answer's confidence, or `null` — see below |
| `threshold` | the confidence floor in force when the answer was taken |
| `resolved_model` | the version that answered, such as `jev-1.13.0`, never the alias |
| `label` | the known-correct value when one is known, else null; the harness scores against it. A caller whose label arrives later may write the verdict then, from the `state_hash` and `questions_hash` it kept, rather than at consult time (§7) |
| `at` | an ISO 8601 timestamp |
| `verdict_hash` | the identity an override points back to |

An override record carries `verdict_hash`, the `chosen` value, and a `rationale`.

An invalidation record carries `verdict_hash` and a `reason`. It retires a verdict whose label
turned out to be bogus — the log is append-only, so the verdict itself is never rewritten or
removed. The evaluation harness drops invalidated verdicts from scoring and reports the count;
a verdict's linked overrides retire with it. Invalidation is for corrupt evidence, not for
disagreement: a genuine difference between an answer and its label is what the harness scores,
and stays scored.

### Confidence, and the one asymmetry worth knowing

A yes/no (`noul`) answer carries a probability and **no confidence field**; choice and score answers carry both. This was verified against the live endpoint, not taken from the documentation. So a yes/no verdict records `confidence` as `null`, and the harness bands it by the probability's distance from one half, doubled. Every caller uses `typesafe_client.answer_confidence()` rather than deriving this again.

### The model alias and the cache

The default model is the pinned version `jev-1.16.0`, not the moving `jev-latest` alias, so cached answers and evaluations name one model. `TYPESAFE_MODEL` overrides it and an explicit argument overrides both. `jev-1.16`, `jev-v1.16` and `v1.16` are accepted as other names for `jev-1.16.0`, because the endpoint itself refuses the first two. `jev-latest` and older versions such as `jev-1.14.0` still work when asked for.

The client scopes its cache keys to the provider. It serves an entry only while the pin file records the version that produced it, so an entry with no recorded pin is a miss. The cache is keyed on the **requested** model alias, because the resolved version is only known from the response while a lookup necessarily happens before the call. A pin file records what each alias last resolved to; when the resolution moves, the whole bucket for that alias is invalidated rather than served. Keying on the alias alone would silently replay a `jev-1.13.0` answer after the alias moved on.

---

## 3. House rules for any use

1. Code owns control flow. Jev returns a probability; a typed answer never executes an action by itself.
2. Three bands per decision — act, confirm, escalate. The uncertain middle resolves to the cheaper mistake. Thresholds come from the evaluation harness, never from a cookbook.
3. Any existing regex or hard-coded pattern is a **floor**. Jev may only widen what triggers a mandatory gate, never narrow it.
4. One literal condition per question. Pass policy text as state. Write criteria from this repository's actual practice, with examples — generic criteria get the generic meaning, which is how a skills repository ends up with prose classified as though it were not behavior.
5. Batch every question about one state into one request.
6. Redact before sending, never send raw transcripts or Job or laptop data, and obey the data rule above.
7. Log every verdict with the resolved model version, outside model context. Pin it, and re-judge when the alias moves.
8. Fail open by documented policy, per gate, and say which side fails open.

The sweep fails open to no items and a degraded mark, and the review continues. That open side can hide a real defect.

9. Never use it for arithmetic, counting, date comparison, adversarial screening, live external state, generation, main-session model routing, or controller staffing from benchmark tables.

The sweep only points and never blocks or clears, so adversarial screening does not cover it.
10. Suggest first. A decision becomes automatic only after a recorded harness run at the chosen band, and the operator can always override. One raise-only exception, decided 2026-10-04 (`docs/engineering-journal/DECISIONS.md`): saga staffing's tier judgment (§7) applies a tier raise by itself at confidence 0.8 or above — one step, effort first, never to Fable, never past the palette's top effort, never over a tier the operator set — and records the raise with its reason in the run record, where the operator can still override it. A raise from 0.6 up to 0.8 waits for the operator. A suggestion to lower a tier stays advisory until the harness has scored about thirty labeled verdicts; nothing lowers a tier automatically. Below 0.6 a judgment is logged and not shown.

---

## 4. Measuring a judgment before trusting it

Ship each judgment in suggest mode and record operator overrides beside its verdicts.
After roughly thirty labeled decisions, join verdicts and labels on `decision_id`
and compare agreement within each confidence band.

| Confidence | Decision |
|---|---|
| 0.0 ≤ p < 0.6 | Escalate to the operator. |
| 0.6 ≤ p < 0.8 | Confirm the suggestion. |
| 0.8 ≤ p ≤ 1.0 | Act when agreement supports automation under the gate's policy. |

Record the evidence and resulting policy in `docs/engineering-journal/LEARNINGS.md`.

---

## 5. The widen-only union

House rule 3 says a pattern is a floor the model may raise and never lower. `jev_widen.py` is the one place that implements it, so no caller writes the rule twice.

```python
# Loaded through the per-plugin bundle loader, the way plugins/saga/scripts/bundled_fleet.py
# and its callers (plugins/saga/scripts/parse_issue.py is the worked example) load it.
jev_widen = bundled_fleet.load("jev_widen")
result = jev_widen.widen(state, "issue-flags", floors, decision_prefix="issue-flags")
```

`floors` maps a question key to the pattern's verdict. Every key comes back carrying the floor, the probability, the union (`floor or probability >= threshold`) and which side produced it. There is no path in which a floor of `True` returns a union of `False`.

**Failure is always the floor.** An error, a timeout, a malformed body, a missing key, a missing answer or a non-numeric probability all return the caller's floors unchanged with a reason in `note`, and write no verdict. A caller that ignores `note` behaves exactly as it did before it asked anything.

**The question sets live in the verb registry**, not in the callers, so `jev issue-flags` and `jev journal-nudge` work from the command line for free.

| Verb | Keys | Threshold | Who asks |
|---|---|---|---|
| `issue-flags` | the five keyword flags plus the seven approval boundaries | 0.70 | `plugins/saga/scripts/parse_issue.py --flags` |
| `journal-nudge` | `earns_entry` | 0.60 | `plugins/saga/hooks/journal_nudge_hook.py` |

**The `consequence` verb is not a widening.** It asks which of saga's eleven review consequences a reproduced finding shows (`consequence`, one choice question, floor 0.60). Saga's targeted-reviewer check (`plugins/saga/scripts/reviewer_answer.py records`) asks it beside the reviewer's own pick and the lower of the two applies; an error, a missing key or an answer below the floor counts as no answer, and the finding is marked `unconfirmed`. There is no floor to fall back to, because the reviewer's pick is the fallback.

Both thresholds are **provisional**: they come from which mistake is cheaper, not from measurement. A false flag costs an extra review lens; a false nudge costs one line on standard error, which is why the nudge can afford to be readier. Every verdict records the threshold in force, and §4 is how they get settled.

**Which side each caller fails open on.** `parse_issue.py` returns the keyword result and still exits 0, because four saga skills read its JSON and a missing key would break them. The hook stays silent, asks at most once with a two-second request timeout and a three-second deadline, and never blocks a commit; `INFIQUETRA_TYPESAFE_JOURNAL_NUDGE=off` skips the call entirely.

**The seven approval boundaries report; they do not approve.** `issue-flags` also answers the seven categories from the sdlc chapter `docs/process/operator-escalations.md`. They have no pattern floor, nothing in this repository reads them, and no code grants or withholds an approval on them. They exist so a human sees the category named.

---

## 6. Which transport runs

The official `typesafe-sdk` package where it can be imported; a dependency-free `urllib` transport everywhere else, which is what lets a hook or a script run outside this project's environment. `INFIQUETRA_TYPESAFE_TRANSPORT` forces one or the other. An unrecognized value, or a request for the SDK where it is not installed, fails loudly — the two transports differ in how the key is handled, so a silent substitution would be a behavior change nobody could see.

The package is pinned to a single minor version with a guard test, because it is pre-1.0 and shipped breaking changes in two consecutive releases four days apart. When the guard reds, read the vendor changelog before widening the range.

---

## 7. The tier judgment

Saga staffing asks Jev one question per unit: does this unit need a weaker tier than its default, the same tier, or a stronger one? It asks once at admission for every staffed role, given the issue, and once when `/plan` renders its per-unit tier table, for every plan unit, given that unit. The question is the `tier` verb's `direction` question, whose policy text names each work shape's default exactly as `staffing.json` declares it. The implementation is `consult_tier_suggestions` and `classify_judgment` in `plugins/fleet-core/scripts/fleet_commons/staffing.py`; saga's glue is `plugins/saga/scripts/tier_judgment.py`.

**What it sends**, all permitted by §1: the issue's title and body; the four keyword flags `parse_issue.extract` computes from the body (security, API, infrastructure, privacy); and per unit its description, goal, expected file paths, work shape and default tier. Never a transcript, never customer content.

**The bands.** The verb's confidence floor is 0.6 and its automatic floor is 0.8.

| Band | When | Applied |
|---|---|---|
| `auto-raise` | `above` at 0.8 or more, on a tier no operator set | yes: one step, effort first, recorded as the role's or unit's `jev_raise` |
| `confirm-raise` | `above` from 0.6 up to 0.8, or `above` over an operator-set tier | no: pre-filled in admission question 4, proposed in `/plan`'s table |
| `raise-at-ceiling` | `above` where no automatic step exists (the default is already `opus/xhigh`, or Fable) | no: shown only |
| `advisory-lower` | `below` at 0.6 or more | never: shown as advisory |
| `agrees` | `same` at 0.6 or more | nothing to apply |
| `log-only` | any answer below 0.6, or one with no usable direction | no: logged, not shown |
| `not-consulted` | switched off, failed, or no answer for the unit | no: the default stands |

The staffing resolver (`resolve_shape`) honors a recorded `jev_raise` as its `jev-raise` layer and refuses one that is not exactly one step above the default or that names Fable. A raise recorded for the `planner` role affects only planner spawns after admission; it never re-routes the session already running, so house rule 9's bar on main-session model routing is not engaged.

**Decision ids carry the run.** A role's verdict is `staffing/tier-direction:<repo>#<issue>:role:<role>`; a plan unit's is `staffing/tier-direction:<repo>#<issue>:unit:<id>`. The harness skips a repeated decision id and drops one that carries two labels, so an id without the run's identity could be scored once in all, not once per run.

**Labels come from the operator.** Each verdict is written once its label is known, from the hashes kept in the run record: at admission, when question 4 is answered (the label is the direction from the default to the role's final tier); in `/plan`, when `tier_judgment.py label` records the tier the plan finally chose. A dry run logs nothing. These labels are what will let the harness decide whether lowering may ever become automatic.

**The off switch and failing open.** `INFIQUETRA_TYPESAFE_TIERING=off` makes no request: the consult returns before the client is loaded, and every unit keeps its default. With the switch on and no `TYPESAFE_API_KEY`, the client fails open and says so. A slow or failing endpoint costs admission or `/plan` at most twenty seconds and two attempts; then the defaults stand, the reason is recorded under the staffing map's `_tier_judgment`, and any raise an earlier consult recorded is left as it was. The judgment never fails the step that asked it.

---

## 8. Question craft, repeat variance, and the repository question log

Give Jev the situational facts and the applicable rule text in `state`, within
the data limits in §1. Ask a narrow yes/no (`noul`) question for each fact that
needs interpretation. For example, suppose a package requires a release note
when an existing command's default output changes. Supply the rule and the change
description (“the list command now hides archived items unless requested”).
Ask “Does this change what users see with the default options?” Code can check
whether a release note exists and apply the rule to the two answers.

Include inline control cases with known answers in every run. For the example,
use the changed default as a known yes and a spelling correction to a source
comment as a known no. Give controls and live decisions separate `decision_id`
namespaces, such as `control/run-1/default-output` and `live/run-1/change-7`,
so a control can never supply a label for a live decision. Freeze the questions
before collecting a baseline. Check the frozen `questions_hash` before comparing
runs. A changed hash starts a new wording revision. To compare revisions, hold
the control states and resolved model fixed and sample each revision repeatedly.

The response cache makes a run replayable. Asking the service again draws a
fresh sample. In 100 pairs of identical control requests to `jev-1.14.0`, 52
pairs matched exactly. The median absolute change was 0 and the mean was 0.011.
Five pairs moved by more than 0.05 and two by more than 0.10. The largest move
was 0.12. One known yes fell from 0.86 to 0.74 across its 0.8 mark. One known
no rose from 0.14 to 0.25 across its 0.2 mark. Near a hard mark, use repeated
asks or an explicit margin. A one-off shift of about 0.10 after a wording edit
would fit within the observed tail. Attribute a difference to wording only when
repeated samples distinguish it from the controls' own spread.
[Repeat-sampling results](https://github.com/infiquetra/infiquetra-agent-plugins/issues/273#issuecomment-6379103601)

Keep multi-step decisions in code. Batch independent questions over the same
facts. Ask a follow-up when an answer changes which facts the next question
needs. Keep plausible alternatives open when an early answer is uncertain.
If five successive decisions each have a 0.9 chance of being correct given
that the preceding decisions were correct, the chance of getting the whole
path right is only `0.9^5 ≈ 0.59`.

Keep a question history in each consuming repository at
`docs/research/jev-question-log.md`. For each revision, record the public-safe
wording, its hash, what prompted the edit, the resolved model, and the control
results (expected answer, number of fresh samples, observed spread and decision
margin). This gives the next author a baseline for trying different wording.

---

## 9. The three-provider decision router

`plugins/fleet-core/scripts/fleet_commons/decision_router.py` sends each verb to the provider matched to it. `jev <verb>` and `jev sweep` use it. Callers that use `typesafe_client.ask` or `jev_widen.widen` directly still ask TypeSafe alone.

| Verbs | First | Then | Second opinion, in order of preference |
|---|---|---|---|
| `journal-nudge`, `journal-route`, `bucket`, `dedupe`, `status`, `roster-check`, `sweep` | TypeSafe | Fastino, Liquid | Liquid, Fastino, TypeSafe |
| `triage`, `tier`, `risk-tier`, `issue-flags`, `qa-strategies`, `lenses`, `consequence`, `handoff-check`, `memory-curate` | Fastino | Liquid, TypeSafe | Liquid, Fastino, TypeSafe |
| `readiness`, `preflight` | Liquid | Fastino, TypeSafe | Fastino, Liquid, TypeSafe |

**Failover.** The router moves to the next provider when one has no key, refuses the request, times out, returns a body the client cannot believe, or answers none of the questions with a usable value. A reply that gives at least one usable value counts as an answer, and any answer without a confidence sends the result to the operator. `failover_reason` records why, as a provider name and a short code.

**Second opinion.** The router asks a different provider when the lowest confidence in the answer set is below 0.80 or missing. It also asks when `has_security` or one of the seven approval boundaries has a yes probability of 0.35 or more. That second test reads the raw probability, not the confidence. `memory-curate` also asks when the class is `operator_preference`, or when `contradicts_prior` has a yes probability of 0.35 or more. The provider that answered is never asked to confirm itself, and a provider that already failed during the same call is not asked again.

**Combining two answers.** Answers with an order take the more severe one: the higher `risk_tier`, `direction` or score level, and the more severe consequence group (harm, then visible, then upkeep). Yes answers that add a flag, a lens, a testing strategy or a place to look take the higher probability. Every other question keeps the first provider's answer. Two yes/no answers agree when they fall on the same side of the verb's threshold, which for `memory-curate` is 0.50 and not its 0.60 floor. When the two providers agree on every question the combined confidence is the higher of the two, and otherwise it is the lower.

**When a person decides.** `escalate_to_operator` is true when no provider answered, when the two disagree, when a required second opinion could not be had, when a confidence is missing, or when the combined confidence is below 0.60.

**The `risk-tier` verb.** It returns `tier-0`, `tier-1` or `tier-2` in `risk_tier`, with the boundaries it touched in `boundary_flags`. Regular expressions over the titles, text, paths and file names in the state look for the same boundaries on this machine. Any match, or any flag at the verb's 0.60 threshold, makes the tier `tier-2` whatever the models answered. The patterns are deliberately broad, so a documentation change that mentions a deployment is `tier-2` too.

**The `memory-curate` verb.** It judges whether one session takeaway belongs in long-term memory. The state is `{"takeaway": "...", "prior": ["..."]}`, where `prior` lists related memories and is optional. It is for background jobs: do not call it from a session-start or prompt hook, where a person would wait for it. No person is there to take an escalation, so the router adds a verdict. The first rule that applies wins:

| Order | When | `disposition` | `promote` |
|---|---|---|---|
| 1 | no provider answered | `router_unavailable` | false |
| 2 | `durable_worthy` or `memory_class` is missing, the providers disagree, a required second opinion could not be had, the combined confidence is missing or below 0.60, or a provider that answered was sent a shortened state | `below_confidence_floor` | false |
| 3 | `durable_worthy` is below 0.50, or the class is `ephemeral_noise` | `ephemeral_noise` | false |
| 4 | everything else | `promote` | true |

Rule 2 comes before rule 3 so that a disputed "not durable" is held and never counted as noise.

An oversized state is held because nobody judged all of it. Above roughly 95,000 characters, `prepare_state()` cuts the middle out of long strings, drops tool output and replaces long lists with a count. A long `prior` list can lose the one memory the takeaway contradicts in this way. The `truncation` field names what was done. Send a short takeaway and only the memories related to it.

The verdict also carries `memory_class`, `durability_score` (the combined confidence, or 0.0 when there is none), `contradicts_prior` (true from a probability of 0.50) and `router_model` (the version that answered, then `+` and the second one when a second opinion answered). When no provider answered, `memory_class` and `router_model` are null.

From Python, call `ask_memory_curate(state)` for one takeaway or `ask_batch("memory-curate", states)` for many. From the command line, use `jev memory-curate`, with `--batch` when the state is a JSON list. All four add the same six fields to the usual result. A batch returns `{"status": "ok", "items": [...]}` with one item per state in the same order. TypeSafe screens each state first and drops noise it is at least 0.80 sure of, unless one of the two triggers above applies. Everything else goes through the full cascade. If the cascade would then promote on one provider's answer, that answer is compared with the screening answer, and any conflict holds the item with `disagreed` set and the questions named in `disagreements`. When two providers in the cascade agree, they outvote the screen. The screening answer never promotes by itself, but TypeSafe is also the last fallback in the cascade, so its answer can promote when neither Fastino nor Liquid answers. The batch `status` only says that the list was processed: read each item's own `status`. State that is missing or is not JSON (`NaN` and `Infinity` are not), a batch that is not a list, and flags that do not go together exit 2 and send nothing. A state file that cannot be opened, nesting too deep to parse, and a model name the provider does not accept under `--dry-run` exit 1, and also send nothing.

**When nobody answers.** `status` is `router_unavailable`, `ok` is false and `jev` exits 1. `risk_tier` is then `tier-1`, or `tier-2` when a pattern matches. The sweep turns the same outage into its usual degraded result with no items and exits 0.

**What the sweep pays.** `requests`, `seconds` and `spend` count every attempt, including retries, failover and second opinions. A TypeSafe answer is priced at the rate passed in and a cached answer costs nothing. A reply whose answers are refused is still priced at its provider's rate, from the usage it reported. A live request to Fastino or Liquid has no price in the table, so it sets `unpriced` and stops further paid requests. Such a provider gets one try with no retry, because each retry is another request at an unknown price. In practice, once a Fastino or Liquid key is set, the first uncertain answer that gets a second opinion ends the live part of the sweep, and the remaining questions are marked `spend`. When the $1 cap or an unpriced request prevents a required second opinion, or when no other provider has a key, `second_opinion_unavailable` names the piece and the reason.

**Pinning a call.** `--provider`, `--model` or `--transport` sends the call to one provider with no failover and no second opinion. A verb's uncertain answer then goes to the operator. `jev ask` asks TypeSafe unless told otherwise.

None of the router's fields are added to the verdict record in §2.
