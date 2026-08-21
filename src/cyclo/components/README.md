# Cyclo components

This directory is the build root for Cyclo's containerized component system.
Its layout follows runtime responsibility:

```text
protocol/
  component/      declarations, DComp transport adapters, and host HTTP helpers
  provider/       model catalogue and opaque inference transport contract
gateway/          credential-owning root provider component
passthrough/      example intermediate provider component
pooler/           quota-aware intermediate provider component
openai/           terminal OpenAI HTTP-to-Provider edge component
team/             per-team component implementation
  agentws/        job loop, tools, roles, and read-only viewer
  pi/             in-process Provider adapter for Pi
  runtime.py      component supervisor
vendor/
  dcomp-component/ pinned DComp 0.2 Node SDK package
```

`gateway`, `passthrough`, `pooler`, and `openai` are independently runnable
components. Each has a `component.conf`, implementation, tests, and—where
runnable as a container—a Dockerfile. The packages below `protocol/` are shared
interface definitions, not running services. Cyclo creates one DComp component
from `team/` for every configured team instance. Its Pi bridge runs in that
component's process and is not an independent DComp component.

DComp interfaces are private graph edges. Components that talk to the host or
another external caller own an ordinary HTTP API separately from those
interfaces. Gateway and Provider host APIs listen on container port 8080;
OpenAI and AgentWS likewise remain explicit external HTTP surfaces.

All Dockerfiles use this directory as their build context. They copy only the
protocol and implementation sources they require; their adjacent
`Dockerfile.dockerignore` files enforce that boundary.
