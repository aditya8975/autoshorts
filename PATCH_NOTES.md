# What this patch fixes

## Why your run failed
Nothing in the infrastructure was broken (trends, Gemini, Wikipedia, fact-check and state saving all worked).
The editorial judge rejected every script because the **topic** was weak, and the pipeline retried that same topic 5 times:

1. The topic prompt allowed biographies and encyclopedia-style questions. Gemini picked a trending person (Ansel Adams) with
   the question "What are the historical origins, techniques and subjects associated with...". An article summary cannot
   become a story, so the judge (correctly) scored hook/storytelling/originality 3-5 every time.
2. The script loop never changed topic, rewrote at a low, fixed temperature (so drafts were near-identical), and once gave
   the writer an empty complaint ("judge score 6 below threshold 7: ").
3. A script-quality rejection was treated as a malfunction: red workflow, failure counter +1, toward auto-pause.

Second bug: `selftest` could never pass in your version: the offline stub had no answer for the topic-relevance check.

## Changes
- `scriptgen.py`: topic prompt now demands curiosity puzzles about things/animals/phenomena (not people); deterministic
  filters reject biographies and "history of / associated with / key facts" questions; new story rules (one surprising
  fact as hook, open loop, payoff); rewrites use rising temperature; `iter_topics()` yields topics best-first.
- `pipeline.py`: `_get_script()` tries up to 3 topics x 2 attempts, abandons a topic whose first draft scores <= 4,
  passes the judge's concrete instructions to the rewrite, accepts the best fact-checked script scoring >= 6 as a fallback,
  and otherwise skips the day. A skip exits 0, sends an alert and does NOT count toward auto-pause.
- `quality.py`: `judge_detail()` computes the score from the four category scores, never returns empty feedback, and asks
  for `rewrite_instructions`.
- `factcheck.py`: the paid LLM audit only runs when the cheap checks already passed (fewer API calls).
- `llm.py`: offline stub answers the relevance check. `state.py`: `skips` counter. `config.yaml`: new keys below.
- `tests/test_selection.py`: 13 new tests, including the exact failure from your log. 28 tests pass.

## Knobs (config.yaml)
| Key | Default | Meaning |
|---|---|---|
| script.max_topics | 3 | topics tried per run |
| script.attempts_per_topic | 2 | rewrites per topic |
| script.topic_abandon_score | 4 | first draft this low = switch topic at once |
| quality.min_judge_score | 7 | publish immediately at or above this |
| quality.fallback_min_score | 6 | after all topics, accept the best script at or above this (set 7 for strict) |
| channel.allow_biographies | false | allow person articles |
| limits.max_consecutive_skips | 4 | skips in a row before the alert says to change something |

Each run now makes roughly 8-20 LLM calls in the worst case. Keep a second provider key (Groq) so the free tier of one does not block you.

---
# v2 patch: "no video today, every candidate was rejected"

Symptom: the run was green but produced nothing (`no usable topic: every candidate was rejected`; the artifact step says
"No files were found"). A skipped day exits successfully on purpose, so it looks like a success.

Cause: topic selection was QUESTION-first. The model invented a narrow, trending question (power-line drones,
zeptosecond X-ray flashes, how Don McLean "encoded" American Pie), then named a Wikipedia article that does not
answer it, and the source check correctly rejected the mismatch. Live signals (Hacker News, news) made the questions
even narrower.

Fix:
- Selection is now ARTICLE-first: the model proposes classic articles (things, animals, phenomena, inventions), and the
  question is written FROM the article text, so they always match.
- 110 evergreen articles are the fallback (also used when the topic LLM is down), so a day can no longer end with no topic.
  Add your own under `channel.evergreen_titles` in config.yaml.
- Every rejected candidate is logged with its reason; a cap (`script.max_topic_scans`, default 12) bounds LLM calls.
- A skipped day now shows a yellow "NO VIDEO TODAY" warning on the Actions run page.

---
# v3 patch: "failed fact/length check" on every attempt (log showed: 28% key words, 82 words)

Cause: mechanical checks, not content quality.
- A vocabulary-overlap heuristic (needed 35%) ran BEFORE the real LLM fact audit and rejected good storytelling prose,
  which naturally uses words the article does not. It is now a soft signal: it uses 5-letter stems, needs 25%, and the
  LLM audit decides (the heuristic only blocks if the audit is unavailable).
- A script of 82 words failed a minimum of 85 and burned a full rewrite. Minimum is now 75 (about 26 s of speech; the
  25-second video gate is the real limit) and the writer is asked for about 115 words because LLMs undershoot.
- Length/grounding failures used up the only 2 attempts per topic. They now have their own retries
  (`script.extra_mechanical_retries: 3`) and do not count as editorial attempts. A manually chosen topic has no
  alternative topics, so this matters most for it.
- The first log line of every run is now `autoshorts version 0.3.0`. If you do not see it, the new code is not deployed.
