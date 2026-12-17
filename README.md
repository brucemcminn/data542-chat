# data542 chat

The backend for the public chat on [data542.com](https://data542.com). A visitor asks about the weather, swing trading, or currency data in plain English. Claude looks up the answer in live data and replies, along with the SQL it ran.

The chat page itself is in the `data542` repo. The data comes from the [data542 MCP server](https://github.com/brucemcminn/data542-mcp). The plan and the reasons behind it are in [SPEC.md](SPEC.md).

## How it works

1. The page sends a question to this Lambda.
2. The Lambda checks the limits and sets aside money for the question.
3. Claude reads the question and asks for data, one call at a time. The Lambda passes each call to the MCP server and hands back the result.
4. The answer streams to the page as Claude writes it.
5. The Lambda records the real cost and saves the question, the SQL, and the answer for 30 days.

## Limits

Most are in `config.py`.

| Limit | Value |
| --- | --- |
| Daily spend | $5, starting over at midnight Pacific time |
| Questions per visitor | 10 a day, starting over at midnight in their time zone |
| Question length | 500 characters |
| Conversation length | 10 questions |
| Data calls per question | 6, one at a time |
| Data Claude reads per call | 100 rows and 20,000 characters |
| Cost per question | After $0.20, Claude must answer with what it has |
| Time per question | 90 seconds, with no new data calls after 60 |
| Questions at once | 4, set in `deploy/deploy.sh` |

Each question sets aside $0.10 when it starts, and the real cost replaces it at the end. The chat stops for the day when less than $0.10 is left. A monthly limit on the Claude Console workspace, normally $15, backs this up.

Seven days that add up to $7.50 send a warning email, at most once a week. The chat keeps running.

IP addresses are never stored. The table holds a scrambled code made with a random value that changes daily. DynamoDB deletes both after the day ends, usually within a couple of days.

## The endpoint

`POST /ask` with JSON: `question`, `timezone` (such as `America/Chicago`, or Pacific time if left out), and `conversation_id` to continue a conversation. The reply is one JSON object per line:

| Type | Meaning |
| --- | --- |
| `status` | What is happening now, in `text` |
| `text` | The next piece of the answer |
| `reset` | Discard the text so far. It was a note, not the answer. |
| `query` | SQL that ran, with `columns`, up to 20 `rows`, and `truncated` |
| `drawing` | A picture Claude drew, with `title`, `description`, and `svg`. It replaces an earlier one. |
| `platform_diagram` | Show the site's own architecture diagram |
| `done` | The answer is complete, with `conversation_id`, `questions_left_today`, and `questions_left_here` |
| `error` | Something went wrong, with a `code` and a `message` for the visitor |

A question that is turned away before it starts gets a 4xx or 5xx status and a JSON body with a `code` and a `message`. The two daily limits also send `resets_at`.

## Files

| File | What is in it |
| --- | --- |
| `app.py` | The web endpoint, the limits check, and error messages. |
| `chat.py` | The conversation with Claude. |
| `prompt.md` | Claude's instructions. |
| `data.py` | The four data tools and the size limits on results. |
| `drawing.py` | The two picture tools, and the safety check on drawings. |
| `store.py` | The DynamoDB table. |
| `config.py` | Settings, limits, and model prices. |
| `deploy/` | The deploy script and the IAM policies. |
| `tests/` | Tests that run without AWS or Claude. |

## Run it locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

`.venv/bin/python -m pytest -m live` also checks the tools against the real MCP server.

`.venv/bin/python tests/dev_server.py` runs the site and the chat together at http://localhost:8002/chat/, with the page connected to the live chat. Questions cost real credits, and the live chat must be turned on. It expects the `data542` repo to be next to this one.

`.venv/bin/python tests/run_questions.py` asks the 20 questions in [tests/questions.md](tests/questions.md) on each model and saves the answers to grade. It needs an API key and spends up to $3.

## Deploy

One-time setup in the AWS Console:

1. Store the Claude API key in Parameter Store as a SecureString named `/data542-chat/anthropic-api-key`.
2. Create a role named `data542-chat-lambda` that Lambda can assume (`deploy/iam/lambda-trust-policy.json`), with `deploy/iam/lambda-role-policy.json` as an inline policy and the AWS managed policy `AWSLambdaBasicExecutionRole` for logs.
3. Add the statements in `deploy/iam/deployer-statements.json` to the policy of the user that deploys.

Then, with Docker running:

```bash
./deploy/deploy.sh
```

A new function starts turned off. Later deploys leave that setting alone.

## Turn it on or off

```bash
aws lambda update-function-configuration --profile claude-agent --region us-west-2 --function-name data542-chat --environment 'Variables={CHAT_ENABLED=true}'
```

Use `false` to turn it off. This replaces every setting on the function, so include any others that are in use, such as `CHAT_MODEL`.

## Alarms

Each one emails the `data542-alerts` topic.

| Alarm | Meaning |
| --- | --- |
| `data542-chat-errors` | The Lambda crashed or timed out. |
| `data542-chat-failures` | A question failed because of Claude, the data server, or the table. |
| `data542-chat-daily-limit` | The day's spending limit was reached. |
| `data542-chat-busy-week` | The last seven days cost $7.50 or more. |
| `data542-chat-high-usage` | The function ran for more than 20 minutes in an hour. |

Logs are in the CloudWatch log group `/aws/lambda/data542-chat` for 30 days. They are not meant to hold questions or IP addresses.
