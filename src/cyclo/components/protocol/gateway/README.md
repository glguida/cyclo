# Gateway protocol

`cyclo.gateway.v1.Discovery` is the read-only authentication-provider
catalogue. `cyclo.gateway.v1.Admin` owns credential-changing operations.
`cyclo.gateway.v1.Usage` is a separate read-only audit query.

`Admin.Login` is a unary operation whose lifetime scopes an interactive
exchange over the gateway component's attached standard input and output.
Its `interactive` flag controls whether API-key stdin is prompted as a terminal
or consumed silently as one line; the secret is never an RPC field.
`Admin.Logout` and `Admin.Rename` are ordinary unary calls.
