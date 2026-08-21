# Component-owned HTTP APIs

Cyclo separates two kinds of communication:

- DComp interfaces are private component-to-component graph edges. The current
  Provider interface carries ConnectRPC over DComp 0.2 Unix sockets.
- A component that talks to the host or another external caller owns an
  ordinary HTTP API independently of its DComp interfaces.

There is no aggregate host-edge component in this design. The gateway,
effective outer Provider, OpenAI edge, and AgentWS server each own the external
surface appropriate to that component.

## Gateway and Provider listener

The built-in gateway, passthrough, and pooler listen on `0.0.0.0:8080`. Cyclo
publishes the gateway and the selected outer Provider to dynamic
`127.0.0.1` host ports discovered from DComp status. Intermediate Providers
still run the listener for their OCI health check, but Cyclo does not publish
it. When no intermediate Provider is configured, the gateway is also the
outer Provider and one publication serves both host roles.

A custom Provider image that may be outer must implement the same two routes:

### `GET /health`

A ready component returns HTTP 200:

```json
{"status":"ready","message":"ready"}
```

A live but unavailable component returns HTTP 503 with
`"status":"not_ready"`. The route must be bounded and must not reveal
credentials or upstream error bodies.

### `GET /v1/models`

Returns HTTP 200 and the Provider catalogue using the protobuf field names and
JSON scalar conventions:

```json
{
  "models": [
    {
      "id": "account/model",
      "displayName": "Model",
      "capabilities": {
        "inputModalities": ["MODALITY_TEXT"],
        "outputModalities": ["MODALITY_TEXT"]
      },
      "contextWindowTokens": "128000",
      "maxOutputTokens": "4096",
      "inferenceFormat": "pi-ai@VERSION"
    }
  ]
}
```

Enum names are symbolic and 64-bit integers are decimal strings. An empty
catalogue is `{"models":[]}`. Unknown protobuf `Any` extensions remain
portable without a descriptor registry: each extension is encoded as
`{"typeUrl":"...","value":"BASE64"}`. This API deliberately exposes no
inference route; `Provider.Infer` remains a private DComp interface.

## Gateway administration

The gateway adds these loopback-only routes:

| Method and path | Request | Response |
| --- | --- | --- |
| `GET /v1/providers` | none | `{"providers":[{"id":"openai","description":"...","oauth":true,"api_key":true}]}` |
| `GET /v1/usage` | none | usage document described below |
| `POST /v1/login` | `{"provider":"openai","account":"work","authentication":"auto","interactive":true}` | `{"account":"work","authentication":"oauth"}` |
| `POST /v1/logout` | `{"account":"work"}` | `{"account":"work"}` |
| `POST /v1/rename` | `{"account":"work","new_account":"personal"}` | `{"account":"work","new_account":"personal"}` |

`authentication` is `auto`, `oauth`, or `api_key`; successful login responses
contain only the selected concrete method. Login prompts and secrets travel
through the concurrent DComp standard-I/O attachment, never in the HTTP body.

Usage field names are snake case. Every counter, including values in
`outcomes`, is a non-negative decimal string so JSON number precision cannot
truncate host-client results:

```json
{
  "version": 1,
  "totals": {
    "requests": "1",
    "latency_ms": "20",
    "input_tokens": "10",
    "output_tokens": "5",
    "total_tokens": "15",
    "cached_input_tokens": "0",
    "reasoning_tokens": "0",
    "outcomes": {"ok":"1"}
  },
  "by_provider": {},
  "by_model": {}
}
```

## Errors and trust boundary

Non-success responses use:

```json
{"error":{"code":"invalid_request","message":"..."}}
```

These APIs have no per-request authentication. Cyclo publishes the gateway and
outer Provider only on host loopback; any wider publication requires a
separate trusted network/authentication boundary. The OpenAI edge has its own
OpenAI-compatible authentication option and API contract, and AgentWS retains
its own HTTP contract.
