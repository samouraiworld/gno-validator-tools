# Same runtime layout as the gnoland, gnokey and gnocontribs targets of gno's
# Dockerfile, from binaries built on the host by build.sh.
FROM alpine:3.20 AS base
WORKDIR /gnoroot
ENV GNOROOT="/gnoroot"
RUN apk add --no-cache ca-certificates

FROM base AS gnoland
COPY bin/gnoland /usr/bin/gnoland
COPY gnoroot/ /gnoroot/
EXPOSE 26656 26657
ENTRYPOINT ["/usr/bin/gnoland"]

FROM base AS gnokey
COPY bin/gnokey /usr/bin/gnokey
ENTRYPOINT ["/usr/bin/gnokey"]

FROM base AS gnocontribs
COPY bin/gnogenesis /usr/bin/gnogenesis
COPY gnoroot/ /gnoroot/
ENTRYPOINT ["/bin/sh", "-c"]
