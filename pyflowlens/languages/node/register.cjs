"use strict";
// Loaded into every Node process through NODE_OPTIONS.

const { isMainThread } = require("worker_threads");

if (isMainThread && process.env.PYFLOWLENS_EVENTS && !globalThis.__pyfl) {
  const Module = require("module");
  const { pathToFileURL } = require("url");
  const path = require("path");
  const { instrumentRequired, quietly, shouldRecord } = require("./instrument.cjs");

  let runtime;
  // Created on first use, so tools like npm leave no empty recordings.
  const get = () => {
    if (!runtime) { runtime = require("./runtime.cjs"); runtime.watchRequests(); }
    return runtime;
  };
  globalThis.__pyfl = {
    enter: (...a) => get().enter(...a),
    module: (...a) => get().module(...a),
    own: (...a) => get().own(...a),
  };

  const compile = Module.prototype._compile;
  Module.prototype._compile = function (content, filename, format, ...rest) {
    if (shouldRecord(filename)) {
      get();
      const changed = instrumentRequired(content, filename, format);
      if (changed) ({ content, format } = changed);
    }
    return compile.call(this, content, filename, format, ...rest);
  };

  // ES modules (import/export) take a separate route.
  if (Module.register) quietly(() => Module.register(pathToFileURL(path.join(__dirname, "esm-loader.mjs"))));
}
