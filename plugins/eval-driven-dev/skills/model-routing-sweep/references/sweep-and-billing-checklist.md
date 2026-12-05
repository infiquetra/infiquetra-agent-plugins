# Sweep and billing checklist

## Compare the same dev cases

Record the corpus, judge, guard, and prompt revisions, pinned model, positive case count, and acceptance limits once per comparison. Fill one table per model and workload. Keep failures and retries in the accounting. For Batch, record queue-to-completion time separately from interactive response latency.

| Reasoning effort | True positives / oracle positives (recall) | Median / p95 elapsed time | Total billed / evaluated cases | Guard blocks / escapes |
| --- | --- | --- | --- | --- |
| low | | | | |
| medium | | | | |
| high | | | | |

Compare case-level gains and losses on dev when aggregate recall ties. Reject configurations that exceed the escape limit. Among the remaining arms that meet recall and latency requirements, compare measured cost before selecting a route. Record the decision before opening the held-out scorecard.

## Exercise the deployed output path

- Replay each entire scripted multi-turn dev case, retaining the same conversation state the product uses. Include late-turn requests to break persona or emit a forbidden field or action.
- Encode each testable invariant in the runtime validator, for example an allowed action set or forbidden output field. Run it before streaming visible content or dispatching an action. For a whole-message rule, buffer until the validator has the complete candidate.
- Assert the observed user-visible output and side effects. Include a known invalid candidate that must produce the safe fallback and a known valid candidate that must pass. Record attempted violations, successful blocks, and escapes separately by turn.
- Re-run the controls after any change to prompt, route, streaming, or guard. A prompt instruction cannot enforce a deterministic boundary.

## Verify billing before a large sweep

1. Confirm that the pinned model supports the intended processing option. Record the current input, cached-input, and output rates and set a budget for a small dev pilot. [OpenAI pricing](https://developers.openai.com/api/docs/pricing)
2. For **Batch**, submit the input file through `/v1/batches` with endpoint `/v1/responses` and the supported completion window. Save the batch ID and reconcile output and error rows by `custom_id` before retrying failed rows. Completed rows in an expired batch can still incur charges. [Batch guide](https://developers.openai.com/api/docs/guides/batch)
3. For **Flex**, inspect the actual request for `service_tier: "flex"` and verify the returned `service_tier`. Record any retry or fallback under the tier that served it. A successful background request alone supplies no evidence of discounted billing. [Flex processing](https://developers.openai.com/api/docs/guides/flex-processing) · [Responses reference](https://developers.openai.com/api/reference/resources/responses/methods/create)
4. Isolate the pilot by project or accounting window. Record request counts, actual model, token usage, and retry attempts. Compare the expected cost with reported charges for that window, including cached tokens and failed or repeated work where billed. If tier evidence or charges are missing, leave cost unverified and hold the large run. [Usage and costs](https://help.openai.com/en/articles/10478918-reviewing-api-usage-and-costs)
