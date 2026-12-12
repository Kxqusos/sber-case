# Use the same PostgreSQL major, Alpine libc and headers as the existing data volume.
ARG POSTGRES_BASE=postgres:17-alpine
FROM ${POSTGRES_BASE} AS build
RUN apk add --no-cache build-base curl
WORKDIR /build
# On Alpine ARM64 musl may omit FLT16_MAX. Use pgvector's portable half-conversion path.
RUN curl -fsSL --retry 3 --proto '=https' -o vector.tar.gz \
      https://codeload.github.com/pgvector/pgvector/tar.gz/refs/tags/v1.0.0 \
    && echo '4c51677b5620bce4544f06b34e354805ce05662be58927ae6119ce54c4d15952  vector.tar.gz' | sha256sum -c - \
    && tar -xzf vector.tar.gz --strip-components=1 \
    && flags="" && if [ "$(uname -m)" = aarch64 ]; then flags="-U__FLT16_MAX__"; fi \
    && make -j2 with_llvm=no OPTFLAGS="$flags" \
    && make install with_llvm=no DESTDIR=/stage \
    && install -D -m 644 LICENSE /stage/usr/local/share/doc/pgvector/LICENSE

FROM ${POSTGRES_BASE}
COPY --from=build /stage/usr/local/ /usr/local/
