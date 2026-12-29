
# Web image: builds the React app and serves it with Caddy, which also terminates HTTPS (automatic
# Let's Encrypt certificates) and forwards /api and /health to the backend container.
# Used by docker-compose.prod.yml (see DEPLOYMENT.md). Build context: frontend/.

FROM node:22.23.4-bookworm-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# Empty (default): the app calls the same-origin path /api, which Caddy forwards to the backend.
# Set it only when the API is served from another origin, e.g. https://api.example.com/api.
ARG VITE_API_BASE_URL=
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
ARG VITE_REGISTRATION_ENABLED=false
ENV VITE_REGISTRATION_ENABLED=${VITE_REGISTRATION_ENABLED}
RUN npm run build

FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
# Refresh the runtime distribution's security fixes; the application lock stays unchanged.
RUN apk upgrade --no-cache
COPY Caddyfile /etc/caddy/Caddyfile
# Access snippets selected by ACCESS_MODE (open | basic_auth); see caddy/access/.
COPY caddy/access /etc/caddy/access
COPY caddy/scheme /etc/caddy/scheme
COPY --from=build /src/dist /srv
