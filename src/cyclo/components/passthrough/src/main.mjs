#!/usr/bin/env node

import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { Code, ConnectError } from "@connectrpc/connect";
import {
  closeComponentServer,
  serveComponentOutput,
} from "@cyclo/component/server";
import {
  closeHostAPIServer,
  listenHostAPIServer,
  serverFailure,
} from "@cyclo/component/http";
import { createProviderHTTPServer } from "@cyclo/provider/http";

import { createPassthroughServices } from "./services.mjs";
import { createPassthroughServer } from "./server.mjs";
import { createUpstreamBinding } from "./upstream.mjs";

export async function runPassthrough({
  env = process.env,
  signalSource = process,
  createUpstream = createUpstreamBinding,
  apiListenOptions,
  onListening,
  createHTTPServer = createProviderHTTPServer,
  serveOutput = serveComponentOutput,
} = {}) {
  const shutdown = new AbortController();
  let notifySignal;
  const signaled = new Promise((resolve) => {
    notifySignal = resolve;
  });
  const onSignal = () => {
    if (!shutdown.signal.aborted) {
      shutdown.abort(new ConnectError("passthrough is shutting down", Code.Unavailable));
    }
    notifySignal();
  };
  signalSource.once("SIGTERM", onSignal);
  signalSource.once("SIGINT", onSignal);

  let server;
  let httpServer;
  let outputLoop;
  try {
    const upstream = await createUpstream({ env });
    if (shutdown.signal.aborted) return;
    const services = createPassthroughServices({ upstream });
    server = await createPassthroughServer({
      services,
      shutdownSignal: shutdown.signal,
    });
    httpServer = createHTTPServer({
      component: services.component,
      provider: services.provider,
      shutdownSignal: shutdown.signal,
    });
    const componentFailure = serverFailure(server);
    const httpFailure = serverFailure(httpServer);
    outputLoop = serveOutput(server, "provider", {
      signal: shutdown.signal,
      env,
    });
    const outputFailure = unexpectedOutputStop(outputLoop, shutdown.signal);
    for (const failure of [componentFailure, httpFailure, outputFailure]) {
      void failure.catch(() => {});
    }
    const address = await listenHostAPIServer(httpServer, apiListenOptions);
    onListening?.(address);
    await Promise.race([
      signaled,
      outputFailure,
      componentFailure,
      httpFailure,
    ]);
  } finally {
    signalSource.removeListener("SIGTERM", onSignal);
    signalSource.removeListener("SIGINT", onSignal);
    if (!shutdown.signal.aborted) {
      shutdown.abort(new ConnectError("passthrough stopped", Code.Unavailable));
    }
    await Promise.all([
      server ? closeComponentServer(server) : Promise.resolve(),
      httpServer ? closeHostAPIServer(httpServer) : Promise.resolve(),
      outputLoop ? outputLoop.catch(() => {}) : Promise.resolve(),
    ]);
  }
}

export async function main(argv = process.argv.slice(2)) {
  if (argv.length !== 0) {
    throw new Error("usage: cyclo-passthrough-component");
  }
  await runPassthrough();
}

async function unexpectedOutputStop(outputLoop, signal) {
  await outputLoop;
  if (!signal.aborted) throw new Error("passthrough Provider output stopped");
}

function isMain() {
  if (!process.argv[1]) return false;
  try {
    return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (isMain()) {
  main().catch((error) => {
    console.error(error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  });
}
