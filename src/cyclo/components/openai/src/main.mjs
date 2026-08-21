#!/usr/bin/env node

import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { Code, ConnectError } from "@connectrpc/connect";
import {
  COMPONENT_API_HOST,
  COMPONENT_API_PORT,
  closeHostAPIServer,
  listenHostAPIServer,
  serverFailure,
} from "@cyclo/component/http";

import { createOpenAIHTTPServer } from "./http.mjs";
import { createOpenAIServices } from "./services.mjs";
import { createProviderBinding } from "./upstream.mjs";

export const OPENAI_HTTP_HOST = COMPONENT_API_HOST;
export const OPENAI_HTTP_PORT = COMPONENT_API_PORT;

export async function runOpenAI({
  env = process.env,
  signalSource = process,
  createProvider = createProviderBinding,
  createServices = createOpenAIServices,
  createHTTPServer = createOpenAIHTTPServer,
  httpListenOptions,
  onListening = ({ openai }) => {
    console.error(
      `Cyclo OpenAI component listening at `
      + `http://${displayHost(openai.address)}:${openai.port}/v1`,
    );
  },
} = {}) {
  const shutdown = new AbortController();
  let notifySignal;
  const signaled = new Promise((resolve) => {
    notifySignal = resolve;
  });
  const onSignal = (name) => {
    if (!shutdown.signal.aborted) {
      shutdown.abort(new ConnectError(
        `openai component received ${name}`,
        Code.Unavailable,
      ));
    }
    notifySignal(name);
  };
  const onSigterm = () => onSignal("SIGTERM");
  const onSigint = () => onSignal("SIGINT");
  signalSource.once("SIGTERM", onSigterm);
  signalSource.once("SIGINT", onSigint);

  let httpServer;
  try {
    const provider = await createProvider({ env });
    if (shutdown.signal.aborted) return;
    const services = createServices({ provider });
    httpServer = createHTTPServer({
      client: provider.client,
      component: services.component,
      apiKey: environmentAPIKey(env.CYCLO_OPENAI_API_KEY),
      shutdownSignal: shutdown.signal,
    });
    const httpFailure = serverFailure(httpServer);
    void httpFailure.catch(() => {});

    const openAIAddress = await listenHostAPIServer(httpServer, {
      host: httpListenOptions?.host ?? nonEmpty(env.CYCLO_OPENAI_HOST) ?? OPENAI_HTTP_HOST,
      port: httpListenOptions?.port ?? environmentPort(env.CYCLO_OPENAI_PORT),
    });
    onListening?.({ openai: openAIAddress });
    await Promise.race([
      signaled,
      httpFailure,
    ]);
  } finally {
    signalSource.removeListener("SIGTERM", onSigterm);
    signalSource.removeListener("SIGINT", onSigint);
    if (!shutdown.signal.aborted) {
      shutdown.abort(new ConnectError("openai component stopped", Code.Unavailable));
    }
    if (httpServer) await closeHostAPIServer(httpServer);
  }
}

export async function main(argv = process.argv.slice(2), options = {}) {
  if (argv.length !== 0) throw new Error("usage: cyclo-openai-component");
  await runOpenAI(options);
}

function environmentPort(raw) {
  if (raw === undefined || raw === "") return OPENAI_HTTP_PORT;
  const port = Number(raw);
  if (!Number.isSafeInteger(port) || port < 0 || port > 65_535) {
    throw new TypeError("CYCLO_OPENAI_PORT must be an integer between 0 and 65535");
  }
  return port;
}

function nonEmpty(value) {
  return typeof value === "string" && value ? value : undefined;
}

function environmentAPIKey(value) {
  if (value === undefined) return undefined;
  if (typeof value !== "string" || !value) {
    throw new TypeError("CYCLO_OPENAI_API_KEY must be a non-empty string when set");
  }
  return value;
}

function displayHost(address) {
  return ["0.0.0.0", "::"].includes(address) ? "127.0.0.1" : address;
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
