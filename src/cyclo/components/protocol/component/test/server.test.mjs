import assert from "node:assert/strict";
import test from "node:test";

import { createClient } from "@connectrpc/connect";
import { Component, HealthStatus } from "@cyclo/component/contract";

import { resolveBindings } from "../src/bindings.mjs";
import { parseDeclaration } from "../src/declaration.mjs";
import {
  closeComponentServer,
  createComponentServer,
  serveComponentOutput,
} from "../src/server.mjs";
import {
  createTestTransport,
  listenTestServer,
} from "../src/test-support.mjs";

test("component server handles ConnectRPC in an isolated TCP fixture", async () => {
  const server = healthServer();
  try {
    const address = await listenTestServer(server);
    const client = createClient(Component, createTestTransport(address.port));
    assert.equal((await client.health({})).status, HealthStatus.READY);
    await Promise.all([
      closeComponentServer(server),
      closeComponentServer(server),
    ]);
    await assert.rejects(client.health({}));
  } finally {
    await closeComponentServer(server);
  }
});

test("requires the DComp 0.2 output environment", async () => {
  const server = healthServer();
  await assert.rejects(
    serveComponentOutput(server, "health", { env: {} }),
    /DCOMP_OUT_HEALTH/u,
  );
  await closeComponentServer(server);
});

function healthServer() {
  const bindings = resolveBindings(
    parseDeclaration(`
      component test-health
      provide cyclo.component.v1.Component
    `),
    [Component],
  );
  return createComponentServer({
    bindings,
    implementations: new Map([[Component.typeName, {
      health() {
        return { status: HealthStatus.READY, message: "ready" };
      },
    }]]),
  });
}
