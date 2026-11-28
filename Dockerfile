# ---- dashboard build ----
FROM node:22-alpine AS dashboard
WORKDIR /dash
COPY dashboard/package*.json ./
RUN npm ci --no-audit --no-fund
COPY dashboard/ ./
RUN npm run build

# ---- python runtime ----
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY pyproject.toml README.md ./
COPY jetvo ./jetvo
COPY demo ./demo
COPY --from=dashboard /dash/dist ./jetvo/static
RUN pip install .
COPY jetvo.docker.yaml jetvo.yaml ./
# live sign-in check for operators (docker exec -it <jetvo> python /app/scripts/e2e_admin_2fa.py); prints no secrets
COPY scripts/e2e_admin_2fa.py ./scripts/
