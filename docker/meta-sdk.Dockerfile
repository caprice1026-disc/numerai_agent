FROM python@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
RUN python -m pip install --no-cache-dir --only-binary=:all: \
    openai-codex==0.174.0 openai-codex-cli-bin==0.174.0 \
    packaging==26.4 pydantic==2.14.4 pydantic-core==2.50.5 \
    annotated-types==0.8.0 typing-inspection==0.4.5 typing-extensions==4.16.0
