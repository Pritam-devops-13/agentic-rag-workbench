FROM node:22-alpine AS dependencies
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

FROM node:22-alpine AS builder
WORKDIR /app
ARG API_BASE_URL=http://apisix:9080
ENV API_BASE_URL=${API_BASE_URL}
# Optional: where the sign-in page's "Contact support" link goes (https:// or mailto:).
ARG NEXT_PUBLIC_SUPPORT_URL=
ENV NEXT_PUBLIC_SUPPORT_URL=${NEXT_PUBLIC_SUPPORT_URL}
# Likewise for the footer's Privacy, Terms and Status links. Unset, they stay in place and do nothing when clicked.
ARG NEXT_PUBLIC_PRIVACY_URL=
ENV NEXT_PUBLIC_PRIVACY_URL=${NEXT_PUBLIC_PRIVACY_URL}
ARG NEXT_PUBLIC_TERMS_URL=
ENV NEXT_PUBLIC_TERMS_URL=${NEXT_PUBLIC_TERMS_URL}
ARG NEXT_PUBLIC_STATUS_URL=
ENV NEXT_PUBLIC_STATUS_URL=${NEXT_PUBLIC_STATUS_URL}
# Optional: where the Observability page's console links go. Unset, each opens its usual port on the host the UI was
# reached on. Set one only when a console sits behind its own address (https:// or http://).
ARG NEXT_PUBLIC_MLFLOW_URL=
ENV NEXT_PUBLIC_MLFLOW_URL=${NEXT_PUBLIC_MLFLOW_URL}
ARG NEXT_PUBLIC_GRAFANA_URL=
ENV NEXT_PUBLIC_GRAFANA_URL=${NEXT_PUBLIC_GRAFANA_URL}
ARG NEXT_PUBLIC_ALERTMANAGER_URL=
ENV NEXT_PUBLIC_ALERTMANAGER_URL=${NEXT_PUBLIC_ALERTMANAGER_URL}
ARG NEXT_PUBLIC_RABBITMQ_URL=
ENV NEXT_PUBLIC_RABBITMQ_URL=${NEXT_PUBLIC_RABBITMQ_URL}
ARG NEXT_PUBLIC_SEAWEEDFS_URL=
ENV NEXT_PUBLIC_SEAWEEDFS_URL=${NEXT_PUBLIC_SEAWEEDFS_URL}
ARG NEXT_PUBLIC_SENTRY_DSN=
ENV NEXT_PUBLIC_SENTRY_DSN=${NEXT_PUBLIC_SENTRY_DSN}
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=dependencies /app/node_modules ./node_modules
COPY frontend/ ./
RUN npm run build

FROM node:22-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
RUN apk upgrade --no-cache \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx \
    && addgroup --system --gid 1001 nodejs && adduser --system --uid 1001 nextjs
COPY --from=builder --chown=nextjs:nodejs /app/public ./public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static
USER nextjs
EXPOSE 3000
CMD ["node", "server.js"]
