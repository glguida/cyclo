# Credential gateway component

The gateway is Cyclo's fixed root Provider and credential boundary. It owns
accounts, API keys, OAuth refresh state, the concrete Pi model catalogue,
native provider calls, and usage accounting. It does not parse `host.conf` or
manage intermediate components. Each account is backed by an account-scoped
native Pi `Models` runtime, `CredentialStore`, and `ModelsStore` projection.

```text
component gateway
provide cyclo.provider.v1.Provider
```

The Provider interface is private ConnectRPC served through the DComp 0.2 SDK's
`DCOMP_OUT_PROVIDER` Unix socket. Independently, the gateway listens on port
8080 for a component-owned REST API:

```text
GET  /health
GET  /v1/models
GET  /v1/providers
GET  /v1/usage
POST /v1/login
POST /v1/logout
POST /v1/rename
```

DComp publishes that HTTP port only on a dynamic host-loopback port. The REST
surface is not a set of DComp interfaces and it never exposes inference. Only
the gateway container mounts
`/var/lib/cyclo-gateway`, containing `auth.json`, `models-cache.json`, and
`usage.jsonl`.

## Inference boundary

Cyclo routes an `Infer` request using only its outer `model` field and passes
the opaque payload to that account's Pi runtime.

That adapter parses only the Pi call frame (`context` plus `options`) and calls
the pinned `pi-ai` `Models.streamSimple` with the gateway-owned native model.
Pi owns provider dispatch, API-key and OAuth resolution, locked OAuth refresh,
credential-specific model filtering, provider environment, headers, and base
URL preparation. The gateway does not interpret or validate prompt content,
history, tools, JSON Schema, reasoning, tool arguments, or returned Pi events.
Every native Pi event is serialized immediately into one response payload.
The one gateway-specific egress check is schema-independent: if a serialized
event exactly reflects an API key or authentication-header value injected by
the gateway, the event is discarded and inference fails with a generic
`DATA_LOSS` error. Events without gateway authentication material remain
unchanged.

The caller cannot choose credentials or gateway process controls. `apiKey`,
arbitrary headers/environment, injected clients, callbacks, and the abort
signal are gateway-owned; all other JSON Pi options pass without a Cyclo
allowlist. ConnectRPC carries cancellation out of band.

Incoming RPC headers are never forwarded. Provider credentials never appear in
the model catalogue, request payload, Docker arguments, logs, or downstream
containers. Login runs the provider's native Pi login flow against a staged
credential store, verifies Pi's available models, and atomically replaces only
that account in `auth.json`; an unknown provider or unusable catalogue leaves
the previous credential store and running gateway untouched. Successful login,
logout, and rename REST requests reload the in-process catalogue before their
response, so the updated models become visible without a service restart.
Credential mutations use the same kernel lock and atomic replacement as OAuth
refresh, and never rewrite `usage.jsonl`. Rename preserves the concrete provider
when upgrading a legacy credential that inferred it from its old account name.
Pi's dynamic per-account model catalogue is persisted separately in
`models-cache.json` and follows account rename/logout.

All built-in Pi text providers and all text APIs in the pinned Pi release are
eligible for publication; there is no Cyclo API allowlist. Pi image generation
uses a different request/result contract and is not part of Cyclo's streaming
Provider ABI.

Login selects OAuth when the pi-ai provider offers it and otherwise enters the
provider's native API-key or ambient-credential flow. `--api-key-stdin` and
`--api-key-env` explicitly select API-key login for a provider that also offers
OAuth. In a terminal, the native flow can ask for structured fields such as a
Cloudflare account/gateway. Piped stdin and `--api-key-env` provide one secret
value and are suitable for ordinary single-key providers. Cyclo does not inject
host credential files or environment into the gateway, so Bedrock AWS-profile
and credential-chain choices and Google Vertex ADC and service-account-file
choices are omitted. Bedrock bearer tokens and Google Vertex API keys remain
available.
OAuth URLs and device codes are printed through the attached terminal. A
provider flow whose only completion path is a loopback browser callback inside
the container is not supported; choose its manual-code or device-code option
when available.

Login, logout, and rename are serialized with each other. They do not block
Provider inference or the REST model, provider, and usage reads while a user
is answering login prompts. Read paths use the current immutable catalogue
snapshot; a successful credential mutation builds and swaps in its replacement
before replying. The gateway coordinates account persistence with snapshot
replacement: inference for affected accounts drains before commit, and a hard
catalogue reload failure restores the affected credential and model-cache
entries before the REST request fails. Login uses the component's standard
input and output through a temporary DComp attachment.

Models using the Pi inference format must publish positive context-window and
output-token limits. The gateway excludes an unusable model without hiding
valid models from the same account, and reports a bounded safe reason at
startup logs. The team-side Pi adapter repeats this check because an
intermediate provider may supply its own catalogue; it logs and ignores only
the bad entry. Intermediate relays preserve the typed catalogue fields
unchanged.

A definite native HTTP 429 before the first Pi event becomes the Provider
protocol's typed `RESOURCE_EXHAUSTED` error. The gateway reports the absolute
retry time immediately instead of sleeping, allowing an intermediate pooler to
select another account. It never includes the native error text, account, or
headers in that error. Ambiguous transport and server failures are not replayed;
no request is retried after output starts.

Usage is observed at the native Pi endpoint and appended to the private audit
file. Accounting observes terminal event usage but does not alter or reorder
the payload stream. A client-abandoned or failed stream is recorded with its
transport outcome. Records are newline-committed: startup truncates only an
incomplete crash tail, and a write failure keeps health not-ready until that
restart repair has run.

## Files

| Path | Purpose | Access |
| --- | --- | --- |
| `/var/lib/cyclo-gateway/auth.json` | API keys and OAuth credentials | private, writable |
| `/var/lib/cyclo-gateway/models-cache.json` | Pi dynamic model catalogues, scoped by account | private, writable |
| `/var/lib/cyclo-gateway/usage.jsonl` | request/token audit | private, writable |
| TCP port `8080` | Component-owned health, catalogue, discovery, usage, and account REST API | dynamic host-loopback publication |

## Build and test

From `src/cyclo/components`:

```sh
npm --prefix protocol/component ci
npm --prefix protocol/gateway ci
npm --prefix protocol/provider ci
npm --prefix gateway ci
npm --prefix protocol/component test
npm --prefix protocol/gateway test
npm --prefix protocol/provider test
npm --prefix gateway test
docker build -f gateway/Dockerfile -t cyclo-gateway-component .
```

Cyclo does not launch a second copy of this image for administration. It calls
the running component's REST routes while holding Cyclo's runtime operation
lock, and combines `POST /v1/login` with `dcomp attach` so the login code uses
the running component's fd 0/1/2. The lock excludes concurrent Cyclo lifecycle
work; the attachment keeps the selected login generation stable for the HTTP
request lifetime. Logout is local removal and does not attempt provider-side
token revocation.

The dynamic gateway publication is loopback-only, but the gateway REST API has
no per-request authentication. Host processes able to reach that port are
inside the gateway administration boundary; it must not be published on an
untrusted interface.
