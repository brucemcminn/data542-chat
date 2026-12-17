# data542 chat: spec

The plan for the chat, and the reasons behind it. Launched December 16, 2026.

## Decisions

- **Budget:** at most $15 a month.
- **Stored questions:** kept for 30 days, with a notice on the page.
- **Placement:** its own page at `/chat/`, linked from the home page.
- **Code:** a public GitHub repo, `data542-chat`.

## Goal

A public chat on data542.com where anyone can ask about the weather, swing trading, and currency data in plain English. It answers from live data and shows the SQL it ran.

## How it works

```
Chat page (data542.com)  ->  data542-chat Lambda  ->  Claude API
                                     |
                                     +-> data542 MCP server (already live)
```

1. The visitor's browser sends the question to the chat Lambda.
2. The Lambda checks the limits, then asks Claude, giving it the MCP server's four tools.
3. When Claude wants data, the Lambda calls the MCP server and hands back the result.
4. The answer streams to the page as it is written, with the SQL in a collapsed section below it.

## The parts

**Page: `data542.com/chat/`**
- Plain HTML, CSS, and JavaScript in the `data542` repo, using the site's colors and fonts. It works on phones.
- Starts with four example questions to click.
- Says plainly that this is a small personal project on a small budget: it has daily limits, it may be slow to start, it may be turned off at times, and its answers can be wrong.
- Shows progress ("Looking up the data"), small result tables, and a clear message when a limit is reached.
- Can show the site's own architecture diagram, and flow charts or sketches that Claude draws. The server checks each drawing, and the page shows it as an image, so nothing in it can run.
- Treats everything else from the model as text, never as HTML, so an answer can't run code on the page.

**Lambda: `data542-chat`**
- A new repo with the same structure as `data542-mcp`: Python in a container image, a deploy script, tests, and alarms.
- Streams through a public Function URL. Lambda streams Python only with an add-on, so it uses AWS's Lambda Web Adapter.
- Runs the tool loop itself with the Claude SDK. Claude's API could call the MCP server directly, but its docs show no way to cap the number of calls. A public page needs that cap.

**Storage: one DynamoDB table**
- Holds the daily counters, today's spend, and the conversations. Expired records are deleted automatically.
- The server keeps the conversation (questions, SQL, and answers), so a visitor can't fake earlier messages.

## Limits

| Limit | Starting value |
| --- | --- |
| Claude API spend | Normally $15 a month, set on a Console workspace used only by the chat |
| Daily spend | $5 (it launched at $1), tracked by the Lambda, which then stops taking questions until midnight Pacific time |
| Busy week | An email when seven days add up to $7.50. The chat keeps running. |
| Questions per visitor | 10 a day, by IP address, starting over at midnight in the visitor's time zone |
| Question length | 500 characters |
| Conversation length | 10 questions |
| Data calls per question | 6, one at a time |
| Rows returned to Claude per query | 100 |
| Time per question | 90 seconds |
| Questions at once | 4, which leaves one of the MCP server's five slots free for other users |

The workspace limit is the backstop, because it holds even if the Lambda's own count is wrong. A setting on the Lambda turns the chat off right away.

People in one office can share an IP address, so 10 a day may need to go up.

## What it will and won't do

- Answers questions about the three projects, their data, and how the pipelines work. It politely declines anything else.
- Reads a dataset's definitions before querying it, and mentions known problems that affect the answer, such as the September 2025 wind sensor failure.
- Says so when the data can't answer the question. It never makes up a number.
- Describes the swing trading data as a record of scan results. It gives no trading advice.

## Security and privacy

- The API key is stored in AWS Parameter Store as an encrypted value. It never reaches the browser or the repo.
- The Lambda's role can read that one parameter, use that one table, and write logs. It has no access to the data lake.
- Only data542.com pages can call it from a browser. Scripts can get around that, so the limits are the real protection.
- IP addresses are stored only as a scrambled code that changes daily, and are deleted after two days.
- Questions, SQL, and answers are kept for 30 days to improve the chat. The page says so, says that Anthropic processes the questions, and asks visitors not to enter personal information.

## Choosing the model

The chat was built with Claude Opus 5.5. Before launch, the same 20 questions went through Opus 5.5, Sonnet 5.5, and Haiku 5.5. The plan was to launch with the cheapest one that passed.

The questions cover all three projects, known data problems, follow-ups, off-topic requests, requests for trading advice, and attempts to make it ignore its rules. Correct answers come from SQL checked ahead of time. To pass, a model must get every number right, refuse what it should, and never invent data.

Opus and Sonnet passed, and Haiku didn't. Sonnet was cheaper, but the chat launched with Opus, because traffic will be light and it gave the best answers. Sonnet is the one to switch to if cost matters more. One full round cost $1.17. The results are in [tests/model-test.md](tests/model-test.md).

## Done when

- A visitor can ask a question on data542.com and get a correct answer with its SQL, on desktop and on a phone.
- The question limit and the daily spending limit have been reached on purpose, and the page explained them clearly.
- The alarms cover errors, and an email goes out when daily spend reaches its limit.

## Not in version 1

Sign-in, charts, file uploads, saved conversations that visitors can return to, and data from outside the lake.

## Rough cost

In the 20-question test, a question cost 4.3 cents on Opus 5.5, 1.4 cents on Sonnet 5.5, and 0.1 cents on Haiku 5.5. At those rates $15 covers about 350, 1,070, or 11,000 questions. Expect fewer in real use, because spread-out questions can't share the cache. AWS costs should be small by comparison.
