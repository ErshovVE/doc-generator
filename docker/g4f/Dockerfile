# gpt4free (github.com/xtekky/gpt4free) as an OpenAI-compatible API server
# (`g4f api`, http://<host>:1337/v1), run next to the sandbox service so
# Coddy (docker/coddy/config.yaml) or docgen's own `openai` provider can
# point OPENAI_BASE_URL at it -- see docker/README.md's g4f section.
# curl_cffi: browser-impersonating HTTP client several free providers need.
FROM python:3.12-slim
ARG G4F_VERSION=8.5.8
RUN pip install --no-cache-dir "g4f[api]==${G4F_VERSION}" curl_cffi
EXPOSE 1337
ENTRYPOINT ["python", "-m", "g4f.cli", "api", "--no-gui", "--bind", "0.0.0.0:1337"]
