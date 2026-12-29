import * as nodeModule from "node:module";
import { fileURLToPath } from "node:url";

const require = nodeModule.createRequire(import.meta.url);
const { instrument, shouldRecord } = require("./instrument.cjs");

export async function load(url, context, nextLoad) {
  const result = await nextLoad(url, context);
  if (!url.startsWith("file:") || !["module", "module-typescript"].includes(result.format)) return result;
  const filename = fileURLToPath(url);
  if (!shouldRecord(filename)) return result;
  let source = Buffer.from(result.source).toString("utf8");
  if (result.format === "module-typescript") {
    if (!nodeModule.stripTypeScriptTypes) return result;
    source = nodeModule.stripTypeScriptTypes(source);
  }
  return { ...result, format: "module", source: instrument(source, filename, "module"), shortCircuit: true };
}
