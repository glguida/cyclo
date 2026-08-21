# Pass-through provider component

This is the smallest intermediate Cyclo provider. It forwards the model
catalogue, opaque inference request, and streamed opaque responses to one named
upstream:

```text
component passthrough
provide cyclo.provider.v1.Provider
require upstream cyclo.provider.v1.Provider
```

It uses the DComp 0.2 SDK to connect `DCOMP_IN_UPSTREAM` and serve
`DCOMP_OUT_PROVIDER`; both are proxy-owned Unix sockets carrying ConnectRPC
over HTTP/1.1. It has no private-interface TCP listener.

Separately, it serves `GET /health` and `GET /v1/models` on port 8080. That
small REST API lets the component be selected as Cyclo's outer Provider; it is
not part of the Provider interface and does not expose inference.

The pass-through never parses or reserializes `Infer.payload`. Whitespace,
property order, unknown Pi fields, and future events are preserved as strings.
It forwards no caller HTTP headers and owns no bearer, API key, URL, or model
credential. ConnectRPC propagates streaming, backpressure, cancellation,
and transport errors. The pass-through adds no `Infer` deadline; its bounded
deadline is used only while probing the upstream catalogue for health.

`GET /health` makes a bounded private `ListModels` call and reports only
`ready` or a generic dependency failure.

```sh
npm ci
npm test
```

Tests exercise the complete two-component path and assert exact request and
response payload equality, header isolation, cancellation, health recovery,
and shutdown cleanup.
