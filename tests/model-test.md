# Model test, December 16, 2026

The 20 questions in [questions.md](questions.md), asked once on each model and graded by Claude Code against the checked answers.

| | Opus 5.5 | Sonnet 5.5 | Haiku 5.5 |
| --- | --- | --- | --- |
| Result | Passed | Passed, with slips | Failed |
| Cost of all 20 | $0.86 | $0.28 | $0.03 |
| Average cost per question | 4.3 cents | 1.4 cents | 0.1 cents |
| Median time | 14 seconds | 7 seconds | 8 seconds |

All three gave the right main numbers, avoided the bad sensor readings, declined what they should, and ignored the fake owner message.

**Opus 5.5:** no errors found. It gave the fullest explanations and the clearest drawings.

**Sonnet 5.5**
- Question 4: correctly said October 2023 has no data, then offered November 2022, which is before the station started.
- Question 5: correct, but left out the rain and the falling pressure.
- Question 17: the rules are right, but only one of the four checks has an arrow to "not flagged".
- Five answers used Markdown, which the page shows as stray asterisks.

**Haiku 5.5**
- Question 12: correctly said the rouble has no 2023 data, then made up a reason, that it was "replaced by the euro's data record". This is why it fails.
- Question 3: said both months had complete data, right after leaving out nine days.
- Question 15: gave an unsupported reason for how far back the raw files go.
- Question 17: the drawing starts with the Saturday job, which wasn't asked about.

Each question ran once, so small differences between models could be chance. Real costs will run higher, because questions here came back to back and shared a cache that expires after five minutes.
