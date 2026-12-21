FROM cstaelen/tidarr@sha256:3170fafc7078040d5475f38a83e9e7e81ad58b8f42902e4bdd68cad9f3add245 AS builder
WORKDIR /build
COPY . /build/
RUN pnpm install --frozen-lockfile
RUN pnpm exec tsc --project api/tsconfig.test.json && node api/dist-test/src/services/tidal-pkce.test.js
RUN pnpm --filter tidarr-api exec tsc --project tsconfig.json && pnpm --filter tidarr-react run build

FROM cstaelen/tidarr@sha256:3170fafc7078040d5475f38a83e9e7e81ad58b8f42902e4bdd68cad9f3add245
COPY --from=builder /build/api/dist /tidarr/api/dist
COPY --from=builder /build/app/dist /tidarr/app/build
LABEL com.centurylinklabs.watchtower.enable="false" \
      music-upgrader.tidarr-base="92ca49ef19b6af7fc40ee616bd563c14d8902cac" \
      music-upgrader.tidarr-auth-patch="d8a9e7703ccc4cbae35cf848075192e17ed3a363"
