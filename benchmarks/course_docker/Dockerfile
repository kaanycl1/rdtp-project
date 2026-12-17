# upstream/FileListServer/Dockerfile with two changes:
# - openjdk:8-jre-alpine no longer exists on Docker Hub; eclipse-temurin:8-jre-alpine
#   is its successor (Alpine, Java 8 JRE).
# - The clone is pinned to the commit the upstream submodule records.
FROM alpine/git as clone
WORKDIR /app
RUN git clone https://github.com/streaming-university/rdtp.git \
    && git -C rdtp checkout 282acbb04d6b508733c58f2bac0209edf3f92e2d

FROM maven:3.5-jdk-8-alpine as build
WORKDIR /app
COPY --from=clone /app/rdtp/FileListServer /app
RUN ["mvn", "compile"]
RUN ["mvn", "verify"]
RUN ["mvn", "package"]

FROM eclipse-temurin:8-jre-alpine
WORKDIR /app
COPY --from=build /app/target/FileListServer-1.0.0.jar /app
COPY --from=build /app/target/lib /app/lib
COPY --from=build /app/tc /app/tc
COPY --from=build /app/files /app/files
RUN apk update && apk add bash iproute2 && apk add nano
