FROM node:22-alpine AS builder

ARG NPM_REGISTRY=""

RUN if [ -n "$NPM_REGISTRY" ]; then \
      export COREPACK_NPM_REGISTRY="$NPM_REGISTRY"; \
    fi && \
    corepack enable && corepack prepare pnpm@12.9.1 --activate

WORKDIR /app

COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN if [ -n "$NPM_REGISTRY" ]; then \
      npm_config_registry="$NPM_REGISTRY" pnpm install --frozen-lockfile; \
    else \
      pnpm install --frozen-lockfile; \
    fi

COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN pnpm build

FROM nginx:alpine

COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
