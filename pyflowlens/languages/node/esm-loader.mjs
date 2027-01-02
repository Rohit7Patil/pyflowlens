import * as nodeModule from "node:module";
import { fileURLToPath } from "node:url";

const require = nodeModule.createRequire(import.meta.url);
const { instrument, stripTypes, alreadyDone, shouldRecord } = require("./instrument.cjs");

export async function load(url, context, nextLoad) {
  const result = await nextLoad(url, context);
  if (!url.startsWith("file:") || !["module", "module-typescript"].includes(result.format)) return result;
  const filename = fileURLToPath(url);
  if (!shouldRecord(filename)) return result;
  let source = Buffer.from(result.source).toString("utf8");
  if (alreadyDone(source)) return result;     // require() of this file has seen to it
  if (result.format === "module-typescript") {
    if (!nodeModule.stripTypeScriptTypes) return result;
    source = stripTypes(source);
  }
  return { ...result, format: "module", source: instrument(source, filename, "module"), shortCircuit: true };
}
