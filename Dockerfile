FROM public.ecr.aws/docker/library/python:3.13-slim

# Lets an ordinary web server run on Lambda and stream its responses.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py chat.py config.py data.py drawing.py store.py prompt.md ./
# Lambda's file system is read-only, so compile now to keep cold starts short.
RUN python -m compileall -q /app

ENV AWS_LWA_PORT=8080 \
    AWS_LWA_READINESS_CHECK_PROTOCOL=tcp \
    AWS_LWA_INVOKE_MODE=response_stream \
    CHAT_KEY_PARAMETER=/data542-chat/anthropic-api-key \
    PYTHONUNBUFFERED=1

CMD ["uvicorn", "--factory", "app:create_app", "--host", "127.0.0.1", "--port", "8080", "--no-access-log", "--log-level", "warning"]
