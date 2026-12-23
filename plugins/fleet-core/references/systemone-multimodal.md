# System One: Liquid Decisions, TypeSafe and Fastino

This page covers the image-capable System One client,
`plugins/fleet-core/scripts/fleet_commons/systemone_client.py`, and the visual
verdict ledger, `plugins/fleet-core/scripts/fleet_commons/visual_verdict_log.py`.
Both are standard library only. The text-only TypeSafe client and its data rule
are in [`typesafe.md`](typesafe.md), and that data rule applies here too: state
and questions are redacted before they leave the machine.

Since 2026-12-22 that rule lets a redacted summary of one takeaway from a
Personal session or trace go to Fastino, TypeSafe and Liquid. Redaction does not
prove that the text is Personal, so the caller must check that, and that it is
not a transcript, before calling. Raw transcripts, secrets, customer data, and
Job or work laptop data stay barred from all three.

The Liquid and TypeSafe facts below were read from the vendors' published
documentation on 2026-11-29. Live probes on 2026-12-22 confirmed the model names
in the next two sections marked as probed. The Fastino facts come from Fastino's
documentation and have not been checked against its live endpoint. No request in
this package's tests reaches a live endpoint. Checking the client against a live
endpoint is the operator's step after the keys are sealed.

## Choosing a provider

| | Liquid (`provider="liquid"`, the default) | TypeSafe (`provider="typesafe"`) |
|---|---|---|
| Endpoint | `POST https://api.liquid.ai/decisions/v1/systemone` | `POST https://api.typesafe.ai/v1/systemone`, base overridable with `TYPESAFE_BASE_URL` (HTTPS only) |
| Key | `LIQUID_API_KEY` | `TYPESAFE_API_KEY` |
| Models | `d1.3-ultra` (default), `d1.3`, `d1.2-ultra`, `d1.2` (fast), all probed | `jev-1.16.0` (default, probed), any `jev-*` |
| Model override | `LIQUID_MODEL` | `TYPESAFE_MODEL` |
| Other names accepted | `d3.ultra`, `d3-ultra`, `d3` for `d1.3-ultra` | `jev-1.16`, `jev-v1.16`, `v1.16` for `jev-1.16.0` |
| Refused models | `d1`, `d1.1`, `d1-ultra` (deprecated: no images, no typed answers) and any unknown name | names not starting `jev-` |
| Image transport | top-level `images` array of `data:<type>;base64,` URLs | `assets` map, referenced from the state |
| Image formats | PNG, JPEG, WebP | PNG, JPEG |
| Data handling | Standard endpoints may save prompts and outputs; the data page does not say whether this endpoint is zero data retention (see below) | Not stated. Images and box questions are off by default and refused unless `allow_typesafe_retained_images=True` |
| Question types | `noul`, `choice` (with `multiple`), `score`, `number`, `spans`, `box`, `boxes` | `noul`, `choice`, `score`, `box` |
| Retried statuses | 429, 502, 503, 504 | 429, 529 |

All providers honor `Retry-After` through `retry_backoff.py`, with three
attempts inside a 60 second deadline by default.

An explicit model argument wins over the environment variable, which wins over the
default. An unknown name raises `SystemOneConfigError` before any request. The
client never replaces it with an older model. Each result records the name that
was asked for in `requested_model` and the name the vendor reported in
`resolved_model`, so a request for `d3.ultra` reports `d1.3-ultra` as the model
that answered.

### Fastino GLiDE is text only here

`provider="fastino"` posts to `https://api.fastino.ai/v1/systemone` with
`FASTINO_API_KEY` in an `X-API-Key` header. The default model is `fastino/GLiDE`.
Size variants that start `fastino/GLiDE-` are accepted, `glide` and `glide-v1.3`
are other names for the default, and `FASTINO_MODEL` overrides it. The client
retries 429, 502, 503 and 504.

- The body holds `model`, `state` and `questions` and nothing else, because the
  endpoint answers any other top-level key with HTTP 422.
- The client sends `noul`, `choice` and `score` questions. It refuses images.
- A `noul` question with no criteria is sent with `{"true": "Yes", "false": "No"}`.
- A score answer carries the most likely whole level in `score` and a decimal in
  `expected_level`. `Answer.level` and `Answer.expected_level` hold both, and for
  the other two vendors the client works out `level` from the probabilities.

Instructions may be text or a mapping of `question` and `policy`. Fastino and
Liquid receive the mapping as one string, `question`, a blank line, `Policy:` and
the policy. State and questions for every provider pass through the same
`prepare_state` step, which redacts and then truncates.

### What each vendor says about your data

Neither Liquid's nor TypeSafe's documentation, as read on 2026-11-29, says the
image endpoint used here discards what it receives. Treat every capture as
leaving the machine. This page makes no statement about what Fastino keeps, so
read its data terms before sending it anything sensitive.

- **Liquid.** The [data page](https://docs.liquid.ai/api/guides/your-data) says
  "Liquid may save prompts and outputs and use them to improve our models and
  services" on standard endpoints. Only "endpoints identified as zero data
  retention (ZDR)" keep no request content. The page does not list which
  endpoints those are, and the Decisions pages do not mention ZDR. Before
  sending sensitive captures, confirm with Liquid whether the Decisions endpoint
  is ZDR for your account.
- **TypeSafe.** The [images page](https://docs.typesafe.ai/images) says images
  and box questions "aren't yet up to our standards to call ready for
  production" and are "off by default". It requires the
  `TypeSafe-Danger-Zone-Images: true` header on every request that carries an
  image or asks a `box` question. It does not say how long images are kept.

### TypeSafe images are opt-in

The client never sends the TypeSafe header on its own. A TypeSafe request with
images, or with a `box` question, raises `SystemOneRequestError` unless the
caller passes `allow_typesafe_retained_images=True`. The parameter name was
fixed by issue #382. Read it as "allow images to leave the machine for
TypeSafe", not as a statement of TypeSafe's retention policy.

TypeSafe documents four question types. The client refuses `boxes`, `number`,
`spans` and multiple choice for TypeSafe instead of sending them and misreading
the answer.

### How a question refers to an image

On Liquid, questions refer to images by position in prose: "the first image",
"the second image". On TypeSafe the client builds the state as
`{"context": <your state>, "images": [<reference>, ...]}`. Each reference is
`image-<first 16 hex digits of the image's SHA-256>-<position>`. Questions refer
to an image by path in backticks, for example `` `images[0]` ``. The references
are added after redaction, so the redactor never sees them or the image data.

## The pre-flight budget

Everything below is checked before a socket opens. A breach raises
`ImageBudgetExceededError`, which lists every breach together with each image's
format, dimensions, patch count and byte size, so the caller can downsample
deterministically instead of retrying a request the vendor would refuse with
HTTP 413 or 422.

- **Format** comes from the image's leading bytes, never a filename. Bytes that
  are not PNG, JPEG or WebP, or that end before the header that holds the
  dimensions, raise `ImageInputError`.
- **Count.** Liquid accepts 1 to 8 images. With no images the request is text only.
- **Box rule.** A request with a `box` or `boxes` question must carry exactly
  one image. The client applies this to both providers. A review that compares a
  reference with a candidate asks its `noul` and `score` questions in one
  two-image request and its box questions in a separate candidate-only request.
- **Per-image size.** 5,000,000 bytes on Liquid, 16 MiB on TypeSafe.
- **Aspect ratio.** No image may be more than 100 times as long as it is wide.
- **Patches (Liquid).** Each image costs `ceil(width / 32) * ceil(height / 32)`
  patches, and the request may hold at most 10,000. One 2880x1800 capture is
  5,130 patches, so two of them (10,260) are refused.
- **Token estimate (Liquid).** Each image costs `ceil(patches * 1.5)` input
  tokens. `ImageBudget.estimated_image_tokens` reports the total.
- **Sides (TypeSafe).** Each side must be from 280 to 1568 pixels. TypeSafe
  rejects other sizes rather than resizing them.
- **Serialized body.** 4,500,000 bytes on Liquid (the documented 4.5 MB, read as
  decimal megabytes, the stricter reading), 32 MiB on TypeSafe.

`build_request()` runs all of these checks and returns the body, headers (without
the key) and budget without sending anything, which is what a dry run prints.

## Answers

`ask()` returns a `SystemOneResult` whose `answers` map each question key to an
`Answer`. An answer that is missing, unasked, of a different type from its
question, or in a schema the vendors do not document raises
`SystemOneProtocolError`.

| Type | `Answer.value` | Other fields |
|---|---|---|
| `noul` | probability, 0 to 1 | |
| `choice` | option name | `probabilities`, `confidence` |
| `choice` with `multiple` | tuple of option names (those at 0.5 or more) | `probabilities`, `multiple=True`, no confidence |
| `score` | expected level | `level`, `expected_level`, `legend`, `probabilities`, `confidence` |
| `number` | number, or `None` when not found | `unit`, `text`, `span`, `found`, or `interval` for an estimate |
| `spans` | tuple of `Span(text, start, end, found)` | `count`, `at_least`, `presence` |
| `box` | `NormalizedBox`, or `None` when `found` is under 0.5 | `found`, `confidence` |
| `boxes` | tuple of `NormalizedBox`, ordered by left edge then top | `count`, `at_least`, `presence` |

Both vendors document one box form: `{"box": {"top", "bottom", "left", "right"}}`,
each edge a fraction from 0 to 1 measured from the image's top-left corner.
Liquid adds `found`, the probability that the object is present, and returns
`"box": null` when `found` is under 0.5. TypeSafe's box answer has no `found`
field. The client turns each box into
`NormalizedBox(left, top, right, bottom, found, label, confidence)`, where
`label` is the question key and `found` is `None` for TypeSafe. It refuses a
list of coordinates, an `{x, y, width, height}` mapping, edges outside 0 to 1,
inverted edges, and a box that disagrees with its `found` value.

## Errors

| Error | Meaning |
|---|---|
| `SystemOneConfigError` | Unknown provider, refused model, missing key or a non-HTTPS base URL |
| `SystemOneRequestError` | A question shape, the box rule or the TypeSafe opt-in |
| `ImageInputError` | Image bytes that are not a recognizable PNG, JPEG or WebP |
| `ImageBudgetExceededError` | A size, count, ratio, patch or body limit, with every image's numbers |
| `SystemOneTransportError` | An HTTP refusal or an unreachable endpoint after retries. `degraded` is the summary a command prints before exiting 2 |
| `SystemOneTimeoutError` | A request, or the whole retry deadline, timed out |
| `SystemOneProtocolError` | A body that is not JSON, or an answer in an unknown schema |

Every message is composed by the client and scrubbed with the TypeSafe redactor.
The vendor's free-text error message is never passed on, because it may quote
the request. Only its error `type` and `code`, when they are short lowercase
tokens, appear in `vendor_error`.

## The visual verdict ledger

`visual_verdict_log.py` appends to `visual-verdicts.jsonl` in
`INFIQUETRA_VISUAL_VERDICT_LOG_DIR`, or `~/.config/infiquetra/reviews/` when that
is unset.

- `record_visual_verdict()` writes a `visual_verdict` record. It holds the
  `reference_sha256` and `candidate_sha256` digests, every image's role, format,
  dimensions, byte size and patch count, the provider, the requested and
  resolved models, a hash of the questions, the structured answers, the verdict,
  and a redacted rationale. Its `verdict_hash` names it.
- `record_visual_override()` writes a `visual_override` record that names the
  verdict it overrides by that hash.
- The writer refuses any record that holds raw bytes, a `data:image/` URL or a
  run of 200 or more base64 characters. `describe_image()` keeps only the allowed
  image fields, so image data cannot ride along on an extra key.
- Readers skip a truncated final line and report how many they skipped. Writers
  start a new line first, so a record is never glued onto a broken one.

When `ask()` is given `cache_dir`, answers are cached in `visual-cache.jsonl` under
the provider, the model name sent, the image digests, the state hash and the
questions hash. A text request has an empty list of digests. An entry is served
only while the pin file records the version that produced it.
`visual-model-pins.json` records what each provider's alias last resolved to.
When a response shows the alias now resolves to a different model, every entry
cached under that alias is dropped before the new answer is stored.

## Calibration

`plugins/fleet-core/scripts/fleet_commons/decision_eval.py` scores each provider
alone and the routed cascade on labeled fixtures. The routing itself is described
in [`typesafe.md`](typesafe.md), section 9.

```bash
python3 plugins/fleet-core/scripts/fleet_commons/decision_eval.py \
  --fixtures rows.jsonl --modes fastino,liquid,typesafe,cascade --cache-policy bypass
```

From the `fleet_commons` directory, `python3 -m decision_eval` does the same. It
makes paid requests to every provider that has a key. `bypass` draws fresh
answers. `replay` answers from the cache and asks only for what is missing.

A fixture file holds one JSON object per line:

```json
{"id": "ctrl-01", "verb": "risk-tier", "state": {"title": "Fix README typo"}, "expected_label": "tier-0", "expected_prob": 0.0, "control": true}
```

| Field | Meaning |
|---|---|
| `id`, `verb`, `state` | Required. Each `id` appears once |
| `expected_label` | Required. An option name, a score level or its criterion, or true/false (1/0) for a yes/no question |
| `question` | Which of the verb's questions to score. Defaults to `risk_tier`, `direction` or `type` for `risk-tier`, `tier` and `triage`, and to the only question of a verb that has one |
| `expected_prob` | Optional note from the author, from 0 to 1. It is checked and used in no figure |
| `control` | Marks a known answer. A control a mode misses is listed in `control_failures` |
| `questions_hash` | Optional. The run is refused when the verb's wording has changed since the label was written |

| Figure | Definition |
|---|---|
| `answered_accuracy` | correct / answered, and 0.0 when nothing was answered |
| `effective_accuracy` | correct / total, and 0.0 when there are no fixtures |
| `unavailable_count` | total minus answered |
| `brier_error` | mean over answered fixtures. Yes/no: `(p - y)^2`. Choice and score: `sum((p_k - y_k)^2) / K` over the `K` declared classes |
| `latency_ms_mean`, `latency_ms_p95` | whole milliseconds over every fixture. The 95th percentile is the nearest rank |
| `total_tokens` | input and output tokens over every provider asked, second opinions included |

One right answer, one wrong answer and one unavailable answer give an
`answered_accuracy` of 0.5 and an `effective_accuracy` of one third. A yes/no
answer counts as yes at the verb's confidence floor, which is where a caller acts
on it. `memory-curate` is the exception: its verdict acts at 0.50, and this script
still scores its yes/no answers at 0.60. An answer with no probabilities counts toward accuracy and not toward
Brier error, and `brier_count` says how many were scored. A single provider is
scored on its own answer. The cascade is scored on what the router decided, using
the probabilities of the provider whose answer it kept.

The arithmetic checks in the test suite inject made-up answers and say nothing
about any vendor. Keep their figures apart from a live run's. The outside corpora
named in the planning documents, `saga-review-corpus` and `eval-foundry`, are not
in this repository.

## Bundling

A consumer that bundles `decision_router` must also bundle `jev_verbs`,
`jev_widen`, `jev_log` and everything `systemone_client` needs. `jev_sweep` needs
`decision_router`, and `decision_eval` needs `decision_router`. `jev_verbs` and
`typesafe_client` do not need the router.

A consumer that bundles `systemone_client` must also bundle `typesafe_client`,
`retry_backoff` and `visual_verdict_log`. A consumer that bundles
`visual_verdict_log` must also bundle `typesafe_client` and `retry_backoff`.
Each module loads its siblings from its own directory.

## Sources

Retrieved 2026-11-29:

- [Liquid Decisions guide](https://docs.liquid.ai/api/guides/decisions)
- [Liquid Make Decisions API reference](https://docs.liquid.ai/api/reference/decision-models/make-decisions)
- [Liquid d1 model family](https://docs.liquid.ai/lfm/models/d1)
- [Liquid error codes](https://docs.liquid.ai/api/reference/error-codes)
- [TypeSafe images](https://docs.typesafe.ai/images)
- [TypeSafe Box primitive](https://docs.typesafe.ai/primitives/box)
- [TypeSafe errors](https://docs.typesafe.ai/api/errors.md)
- [Liquid: how your data is used](https://docs.liquid.ai/api/guides/your-data)
