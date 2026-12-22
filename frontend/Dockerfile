# MAINTENANCE_MODE picks the final stage: "false" serves the app, "true" serves
# the static 503 page. It is a Railway service variable, so flipping it and
# redeploying switches modes. Any other value fails the build on purpose.
ARG MAINTENANCE_MODE=false

# Pinned by digest (owner norm: pin anything deployed). Refresh with:
# curl -s "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/node:pull" | python3 -c "import sys,json;print(json.load(sys.stdin)['token'])"
# then HEAD https://registry-1.docker.io/v2/library/node/manifests/22-alpine with an
# Authorization: Bearer <token> header and Accept: application/vnd.oci.image.index.v1+json
# (plus the docker.distribution.manifest.list/v2 variants), and read Docker-Content-Digest.
FROM node:22-alpine@sha256:0a7108bf6c7bf5de370ffb1a3ed6be93d405b43ff159f681a8d18c0e2bc2e402 AS builder
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci
COPY . .
ARG VITE_API_BASE_URL
ARG VITE_MAPBOX_TOKEN
ARG VITE_SENTRY_DSN
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
ENV VITE_MAPBOX_TOKEN=$VITE_MAPBOX_TOKEN
ENV VITE_SENTRY_DSN=$VITE_SENTRY_DSN
RUN npm run build

# Pinned by digest; refresh the same way, substituting repository library/nginx and tag
# alpine (https://registry-1.docker.io/v2/library/nginx/manifests/alpine).
FROM nginx:alpine@sha256:72aeb3308ef6cb3118242fb16389518923916dfa206e32d1a8377acc328b9870 AS nginx-base
RUN apk add --no-cache curl && \
    chown -R nginx:nginx /usr/share/nginx/html /var/cache/nginx /var/log/nginx /etc/nginx/conf.d && \
    touch /var/run/nginx.pid && \
    chown nginx:nginx /var/run/nginx.pid
EXPOSE 80
# /health, not /: in maintenance mode / is a deliberate 503.
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl --fail --silent http://localhost:80/health || exit 1
CMD ["nginx", "-g", "daemon off;"]

FROM nginx-base AS site-false
COPY --chown=nginx:nginx nginx.conf /etc/nginx/conf.d/default.conf
COPY --chown=nginx:nginx --from=builder /app/dist /usr/share/nginx/html
USER nginx

FROM nginx-base AS site-true
COPY --chown=nginx:nginx maintenance/nginx.conf /etc/nginx/conf.d/default.conf
COPY --chown=nginx:nginx maintenance/index.html /usr/share/nginx/maintenance/index.html
USER nginx

FROM site-${MAINTENANCE_MODE}
