import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { resolveBindings } from "@cyclo/component/bindings";
import { parseDeclaration } from "@cyclo/component/declaration";
import {
  closeComponentServer,
  createComponentServer,
} from "@cyclo/component/server";
import { Provider } from "@cyclo/provider/contract";
import { encodePayload } from "@cyclo/provider/protocol";
import OpenAI from "openai";

import { main, runOpenAI } from "../src/main.mjs";
import { deferred, providerModel, textEvents } from "./helpers.mjs";

const declarationUrl = new URL("../component.conf", import.meta.url);

test("is declared as an independent terminal component with one Provider input", async () => {
  const declaration = parseDeclaration(await readFile(declarationUrl, "utf8"));
  assert.deepEqual(declaration, {
    name: "openai",
    provides: [],
    requires: [{ name: "provider", service: Provider.typeName }],
  });
});

test("runs its own health and OpenAI routes over a real Provider link", async () => {
  const observed = { headers: [], requests: [], failList: false };
  const upstream = providerServer(observed);
  const signalSource = new EventEmitter();
  const listening = deferred();
  const upstreamFixture = await listenInputFixture(upstream);
  const running = runOpenAI({
    env: {
      DCOMP_IN_PROVIDER: upstreamFixture.target,
      CYCLO_OPENAI_API_KEY: "edge-secret",
    },
    signalSource,
    httpListenOptions: { host: "127.0.0.1", port: 0 },
    onListening: listening.resolve,
  });

  try {
    const addresses = await withTimeout(listening.promise);
    const healthURL = `http://127.0.0.1:${addresses.openai.port}/health`;
    const health = await fetch(healthURL);
    assert.equal(health.status, 200);
    assert.deepEqual(await health.json(), { status: "ready", message: "ready" });

    const openai = new OpenAI({
      apiKey: "edge-secret",
      baseURL: `http://127.0.0.1:${addresses.openai.port}/v1`,
      maxRetries: 0,
    });
    const response = await openai.responses.create({
      model: "work/test-model",
      input: "component path",
      store: false,
    });
    assert.equal(response.output_text, "component output");
    assert.equal(observed.requests.length, 1);
    assert.equal(observed.requests[0].model, "work/test-model");
    assert.equal(observed.headers.at(-1).get("authorization"), null);

    observed.failList = true;
    assert.equal((await fetch(healthURL)).status, 503);

    signalSource.emit("SIGTERM");
    await withTimeout(running);
    await assert.rejects(fetch(`http://127.0.0.1:${addresses.openai.port}/v1/models`));
  } finally {
    signalSource.emit("SIGTERM");
    await running.catch(() => {});
    await closeComponentServer(upstream).catch(() => {});
    await upstreamFixture.cleanup();
  }
});

test("requires its Provider link and accepts no command arguments", async () => {
  await assert.rejects(
    runOpenAI({ env: {}, signalSource: new EventEmitter() }),
    /DCOMP_IN_PROVIDER is empty/u,
  );
  await assert.rejects(
    runOpenAI({
      env: {
        CYCLO_OPENAI_API_KEY: "",
      },
      signalSource: new EventEmitter(),
      createProvider: () => ({
        client: {},
        callOptions() { return {}; },
      }),
      createServices: () => ({ component: {} }),
    }),
    /CYCLO_OPENAI_API_KEY must be a non-empty string/u,
  );
  await assert.rejects(main(["serve"]), /usage: cyclo-openai-component/u);
});

function providerServer(observed) {
  const bindings = resolveBindings(parseDeclaration(`
    component fixture
    provide cyclo.provider.v1.Provider
  `), [Provider]);
  return createComponentServer({
    bindings,
    implementations: new Map([
      [Provider.typeName, {
        listModels(_request, context) {
          observed.headers.push(new Headers(context.requestHeader));
          if (observed.failList) throw new Error("private fixture failure");
          return { models: [providerModel()] };
        },
        async *infer(request, context) {
          observed.headers.push(new Headers(context.requestHeader));
          observed.requests.push(request);
          const events = textEvents("component output");
          for (const event of events) yield { payload: encodePayload(event) };
        },
      }],
    ]),
  });
}

async function listenInputFixture(server) {
  const root = await mkdtemp(join(tmpdir(), "cyclo-dcomp-input-"));
  const path = join(root, "provider.sock");
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(path, resolve);
  });
  return {
    target: `unix://${path}`,
    cleanup: () => rm(root, { recursive: true, force: true }),
  };
}

function withTimeout(promise, timeoutMs = 2_000) {
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      setTimeout(() => reject(new Error("timed out")), timeoutMs).unref();
    }),
  ]);
}
