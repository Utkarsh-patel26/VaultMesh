FROM python:3.12-slim AS build
WORKDIR /src
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cargo libssl-dev pkg-config
COPY pyproject.toml README.md LICENSE ./
COPY vaultmesh/ vaultmesh/
RUN python -m pip wheel --wheel-dir /wheels .

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 vaultmesh && install -d -m 700 -o vaultmesh /state
COPY --from=build /wheels /wheels
RUN python -m pip install --no-index --find-links=/wheels vaultmesh && rm -r /wheels
USER vaultmesh
WORKDIR /home/vaultmesh
ENV PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["sh", "-c", "umask 077 && exec vaultmesh --data /state --port 8765 serve >/dev/null"]
