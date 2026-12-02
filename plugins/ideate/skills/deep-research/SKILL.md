---
name: deep-research
description: Research a question across independent sources, verify claims against primary evidence, and return findings with inline citations.
---

# Deep research

Define the question, the decision it informs, and the evidence that would change the answer.
Split it into independent subquestions. Use parallel subagents where available, or cover the
same assignments sequentially. Give each reader a distinct question and a stop condition.

- Set a search budget before dispatch. Default to three readers, three searches each, and
  five minutes per reader. Reserve time for the coordinator to open and check the sources.
- Give public searchers only public terms. Keep private material in the local analysis.
- Ask each reader to open original papers, official documentation, datasets or first-party
  records. For each claim return the supporting passage or data location, its date and inline URL.
  Record limitations, disagreements and unsuccessful searches.
- At the straggler cutoff, stop outstanding work and synthesize the evidence already returned.
  Identify any unanswered subquestion and its effect on the decision.
- Reopen the primary sources for consequential claims. Verify that the cited material supports
  the specific assertion, including version and conditions. Mark unsupported claims unverified.
- Merge duplicate claims, retain material disagreements, and preserve the inline URL next to
  each finding. Distinguish observation from inference.
