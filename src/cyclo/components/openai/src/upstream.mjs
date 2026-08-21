import { readFile } from "node:fs/promises";

import { createClient } from "@connectrpc/connect";
import { resolveBindings } from "@cyclo/component/bindings";
import { parseDeclaration } from "@cyclo/component/declaration";
import { createDCompTransport } from "@cyclo/component/transport";
import { Provider } from "@cyclo/provider/contract";

const defaultComponentConf = new URL("../component.conf", import.meta.url);

export async function createProviderBinding({
  env = process.env,
  componentConf = defaultComponentConf,
} = {}) {
  const declaration = parseDeclaration(await readFile(componentConf, "utf8"), {
    source: componentConf instanceof URL ? componentConf.pathname : String(componentConf),
  });
  const bindings = resolveBindings(declaration, [Provider]);
  const provider = bindings.requires.get("provider");
  if (
    bindings.provides.size !== 0
    || bindings.requires.size !== 1
    || provider?.typeName !== Provider.typeName
  ) {
    throw new TypeError("openai must require exactly one provider Provider input");
  }
  const client = createClient(
    provider,
    createDCompTransport("provider", env),
  );

  return Object.freeze({
    client,
    callOptions(signal, timeoutMs) {
      const options = { signal };
      if (timeoutMs !== undefined) options.timeoutMs = timeoutMs;
      return options;
    },
  });
}
