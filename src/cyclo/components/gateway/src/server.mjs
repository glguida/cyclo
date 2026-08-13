import { readFile } from "node:fs/promises";
import { resolveBindings } from "@cyclo/component/bindings";
import { Component } from "@cyclo/component/contract";
import { parseDeclaration } from "@cyclo/component/declaration";
import { createComponentServer } from "@cyclo/component/server";
import { Admin, Discovery, Usage } from "@cyclo/gateway-protocol/contract";
import { Provider } from "@cyclo/provider/contract";

const defaultComponentConf = new URL("../component.conf", import.meta.url);

export async function createGatewayServer({
  services,
  shutdownSignal,
  componentConf = defaultComponentConf,
} = {}) {
  const declaration = parseDeclaration(await readFile(componentConf, "utf8"), {
    source: componentConf instanceof URL ? componentConf.pathname : String(componentConf),
  });
  const bindings = resolveBindings(declaration, [
    Component,
    Discovery,
    Usage,
    Admin,
    Provider,
  ]);

  if (bindings.requires.size !== 0) {
    throw new TypeError("the gateway component must not require another component");
  }

  const implementations = new Map([
    [Component.typeName, services?.component],
    [Discovery.typeName, services?.discovery],
    [Usage.typeName, services?.usage],
    [Admin.typeName, services?.admin],
    [Provider.typeName, services?.provider],
  ]);

  return createComponentServer({ bindings, implementations, shutdownSignal });
}
