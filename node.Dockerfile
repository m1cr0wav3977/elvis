# Runs the prebuilt binary from build/elvis-node (see scripts/build.sh); no build steps here.
FROM debian:trixie-slim

WORKDIR /app
RUN mkdir -m 700 /app/configs
COPY build/elvis-node ./elvis-node

ENTRYPOINT ["/app/elvis-node"]
CMD ["--config", "/app/configs/manager1.ini"]