# Linux environment for shaped runs on hosts without tc, such as macOS.
FROM eclipse-temurin:17-jdk
RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 python3 psmisc procps \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /work
