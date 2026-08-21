# Provider components and protocol

## Scope

Cyclo separates component wiring from application semantics:

- DComp declares component inputs and outputs, proxies their Unix sockets,
  injects endpoint targets, and owns Docker lifecycle.
- Cyclo defines the `cyclo.provider.v1.Provider` application interface and
  compiles gateway, provider, terminal edge, and team components into one
  DComp system.
- Provider implementations decide what transformation or policy to apply.

DComp does not inspect Provider messages. Cyclo does not proxy inference
traffic on the host.

## Component source

A provider source is a directory containing `component.dcomp`:

```text
docker example/passthrough:1
input cyclo.provider.v1.Provider upstream
output cyclo.provider.v1.Provider provider
```

The Provider-declaration grammar is:

```text
docker IMAGE
input PROTOBUF_SERVICE LOCAL_NAME
output PROTOBUF_SERVICE LOCAL_NAME
```

Blank lines and text following `#` are ignored. `docker` appears exactly once.
Input and output names are local to the component and use lower-case letters,
digits, and hyphens. Service names are fully qualified protobuf service names.

Cyclo requires every installed provider to expose exactly one
`cyclo.provider.v1.Provider` output. It may declare additional application
interfaces. Every input must be bound by `host.conf`.

If the directory contains a `Dockerfile`, Cyclo builds it. Otherwise `IMAGE`
must already be present in the selected local Docker Engine. The image must
define an OCI health check and serve declared interfaces through the DComp 0.2
socket contract.

Every Provider that may be outer must also own a separate REST API on container
port 8080 with `GET /health` and `GET /v1/models`. That API is not declared in
`component.dcomp` and does not expose `Infer`.

Cyclo also recognizes the source token `pooler`. It resolves to Cyclo's
installed pooler source and uses the installed components directory as its
fixed Docker build context. A `context=PATH` override on that bundled source is
rejected.

## Host runtime configuration

Install component instances in `host.conf`:

```text
provider trace ./providers/passthrough upstream=gateway.provider -- label=trace
provider policy ./providers/policy upstream=trace.provider
```

The grammar is:

```text
provider NAME SOURCE [context=PATH] INPUT=COMPONENT.OUTPUT ... [-- ARGUMENT ...]
```

- `gateway.provider` is the fixed root output.
- Relative source paths resolve beside `host.conf`; `~` is not expanded.
- `pooler` selects the packaged pooler source.
- `context=PATH` selects a Docker build context containing `SOURCE`.
- Each `INPUT` must name an input from the source descriptor.
- Each target must name a declared output with the same service identity.
- Every input is bound exactly once.
- Declarations are resolved as one set, so a target may appear earlier or later
  in the file and cyclic address wiring is valid.
- Arguments after `--` replace the image command arguments. They are
  whitespace-delimited tokens, not a shell command.
- The last provider line is the outer Provider. With no provider lines, the
  gateway is outer.

Declaration order selects the outer endpoint; it does not define startup order.
DComp links are address bindings, not dependency edges.
Standalone `component` directives may coexist in `host.conf`; they are not
Provider declarations and do not participate in outer-Provider selection.

### Bundled pooler

Provider-wide mode takes at least two gateway provider prefixes:

```text
provider pool pooler upstream=gateway.provider -- account-a account-b
```

It preserves the upstream catalogue and adds `pool/LOCAL_MODEL` for each local
model ID advertised by at least two selected providers. Exact-model mode takes
at least two public model IDs and a final output name:

```text
provider pool pooler upstream=gateway.provider -- account-a/model account-b/model model=balanced
```

Members of a virtual model must have compatible inference format,
capabilities, and extensions. The virtual limits are the conservative minima.
The pooler may move an inference request only after typed
`RESOURCE_EXHAUSTED(retry_at)` arrives before the first response. Once any
response has been emitted, and for malformed or ambiguous failures, it
propagates the result without replay. It holds no credentials and treats
payload strings as opaque.

## Runtime links

Cyclo materializes each Provider source as a DComp component and each binding as
a DComp link. For:

```text
provider policy ./policy upstream=trace.provider
```

DComp's per-system proxy pairs the declared input and output sockets and
injects targets such as:

```text
DCOMP_IN_UPSTREAM=unix:///run/dcomp/in/upstream
DCOMP_OUT_PROVIDER=unix:///run/dcomp/out/provider
```

The targets are consumed through the official DComp Node SDK. Built-in Cyclo
components carry ConnectRPC over HTTP/1.1 on those sockets and open no private
interface TCP listener. DComp's host proxy pairs connections; no bearer token
or service registry participates in the link.

Components receive no sockets for undeclared inputs or outputs. Output fan-out
is handled by the proxy without joining component network namespaces.

The gateway has external egress for native provider calls and a dynamic
`127.0.0.1` publication of its port-8080 REST API. The outer Provider's
port-8080 REST API is separately published on a dynamic `127.0.0.1` port so
the Cyclo host can call `GET /v1/models`. Intermediate providers are not
published on the host.

## Provider service

The versioned service is:

```proto
service Provider {
  rpc ListModels(ListModelsRequest) returns (ListModelsResponse);
  rpc Infer(InferRequest) returns (stream InferResponse);
}
```

### Catalogue control plane

`ListModels` returns typed model records. A model includes:

- a public `PROVIDER/MODEL` identifier;
- display metadata;
- input/output modalities and capabilities;
- optional context/output limits;
- extension metadata; and
- an `inference_format` ABI identifier.

The provider prefix is a Cyclo route name. The model-local suffix is otherwise
opaque and may contain `/`. Public IDs must be unique in the outer catalogue.
Teams select exact IDs from this catalogue.

Provider components assembling a catalogue must reject or isolate entries whose
inference format they cannot serve. The Pi adapter accepts only the pinned Pi
format and requires the Pi-specific positive token limits. This is endpoint ABI
validation, not inspection of prompts or tool calls.

### Opaque inference data plane

The data-plane messages are deliberately small:

```proto
message InferRequest {
  string model = 1;
  string payload = 2;
}

message InferResponse {
  string payload = 1;
}
```

For the current team runtime:

- the request payload is one JSON string containing Pi's native call frame;
- each response payload is one JSON string containing one native Pi assistant
  event; and
- stream order, event meaning, tool schemas, reasoning, and termination remain
  Pi semantics.

A transparent provider forwards the payload strings exactly. It must not parse,
validate, normalize, or reserialize them. Only the gateway adapter that invokes
the native provider and the Pi adapter inside the team decode these strings.

A component may intentionally inspect payloads to implement policy, auditing,
fusion, or routing. Such inspection is the component's advertised behavior,
not a requirement of the Provider transport.

Cancellation travels through ConnectRPC. `Infer` has no pipeline-wide absolute
deadline: Pi's native-provider timeout must not be converted into a deadline
covering every provider component. The endpoint that invokes the native API
owns that request's network timeout; health and catalogue callers retain their
own bounded deadlines. Routing and transport failures use Connect errors.
Provider/model failures represented by Pi remain opaque Pi events, with one
pre-stream control-plane exception:

- A provider that rejects an unadmitted request for exhausted capacity returns
  `RESOURCE_EXHAUSTED` with a typed
  `cyclo.provider.v1.ResourceExhaustion.retry_at` absolute timestamp.
- This error is valid only before the first streamed response. It explicitly
  means replay through another provider is safe.
- An intermediate provider either handles it by selecting another route or
  propagates it unchanged. If no component handles it, the terminal team
  adapter waits until `retry_at` and retries the identical request.
- Once any response has been streamed, neither the gateway nor an intermediate
  component may convert a later failure into this error or replay the request.

## Health

Every image must define a meaningful OCI `HEALTHCHECK`. DComp observes Docker's
container and health states; it does not require or query a particular health
protocol. Cyclo's built-in Providers probe their component-owned
`GET /health` route. An external provider may use any bounded OCI probe that
accurately represents readiness, but it must still implement `GET /health` if
it can be selected as the outer Provider.

A provider is operational only when its exact DComp component is running and
Docker reports it healthy. Cyclo exposes that fact through:

```sh
cyclo component status NAME
cyclo providers status
cyclo doctor
```

The selected outer component is the only route; a failed component remains
visible and makes the system non-operational.

## Security properties

- Only the gateway receives the credential volume.
- A provider receives inference payloads and link targets only for its declared
  inputs.
- Team and provider components receive no Docker socket or DComp/Cyclo state.
- Private Provider links are reachable only through DComp endpoint sockets.
- Host-side Provider REST calls are restricted to the DComp-reported loopback port.
- Provider source and Dockerfiles are trusted inputs to the Cyclo runtime.

This protocol does not provide per-team quotas, semantic filtering, or
confidentiality from a provider in the selected path. Those policies belong in
explicit Provider components or separate runtimes.

## Implementing a provider

A provider repository should:

1. define its application protobuf services and generated bindings;
2. add `component.dcomp`;
3. use the DComp SDK to connect each `DCOMP_IN_*` and serve each
   `DCOMP_OUT_*` socket;
4. implement private `ListModels` and streaming `Infer`;
5. serve independent `GET /health` and `GET /v1/models` routes on port 8080;
6. define a bounded OCI health check against the REST health route; and
7. perform bounded graceful shutdown on Docker's stop signal.

Validate its descriptor and host bindings with:

```sh
cyclo providers check
```

Exercise it independently before installing it in a production `host.conf`.
