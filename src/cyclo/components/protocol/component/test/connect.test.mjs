import assert from "node:assert/strict";
import test from "node:test";

import { createClient } from "@connectrpc/connect";

import { Component, HealthStatus } from "@cyclo/component/contract";
import { resolveBindings } from "../src/bindings.mjs";
import { parseDeclaration } from "../src/declaration.mjs";
import {
  closeComponentServer,
  createComponentServer,
} from "../src/server.mjs";
import {
  createTestTransport,
  listenTestServer,
} from "../src/test-support.mjs";

test("generated handler and client communicate over ConnectRPC TCP", async () => {
  const declaration = parseDeclaration(`
    component health-proxy
    provide cyclo.component.v1.Component
    require upstream cyclo.component.v1.Component
  `);
  const bindings = resolveBindings(declaration, [Component]);
  const provided = bindings.provides.get(Component.typeName);
  const required = bindings.requires.get("upstream");
  let status = HealthStatus.READY;

  const server = createComponentServer({
    bindings,
    implementations: new Map([
      [
        provided.typeName,
        {
          health() {
            return { status, message: "test" };
          },
        },
      ],
    ]),
  });

  try {
    const address = await listenTestServer(server);
    const client = createClient(required, createTestTransport(address.port));

    const response = await client.health({});
    assert.equal(response.status, HealthStatus.READY);
    assert.equal(response.message, "test");
    status = HealthStatus.UNSPECIFIED;
    assert.equal((await client.health({})).status, HealthStatus.UNSPECIFIED);
    status = HealthStatus.NOT_READY;
    assert.equal((await client.health({})).status, HealthStatus.NOT_READY);
    await closeComponentServer(server);
    await assert.rejects(client.health({}));
  } finally {
    await closeComponentServer(server);
  }
});
