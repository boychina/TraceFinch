FROM rust:1.90-bookworm AS build
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src src
COPY ui ui
RUN cargo build --locked --release

FROM debian:bookworm-slim
RUN mkdir /data && chown 10001:10001 /data
COPY --from=build /src/target/release/tracefinch /usr/local/bin/tracefinch
USER 10001:10001
ENV FINCH_CONTAINER=1 FINCH_STRICT=1 FINCH_DB=/data/tracefinch.db FINCH_REPLAY_PORT=17002
EXPOSE 17001 17002
ENTRYPOINT ["/usr/local/bin/tracefinch"]
