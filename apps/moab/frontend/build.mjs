import { build } from "esbuild";
import { statSync } from "node:fs";

const out = "../static/shell/canvas.js";
await build({
  entryPoints: ["src/main.jsx"],
  bundle: true,
  minify: true,
  format: "iife",
  target: "es2020",
  jsx: "automatic",
  define: { "process.env.NODE_ENV": '"production"' },
  legalComments: "none",
  outfile: out,
  logLevel: "info",
});
console.log(`${out}: ${(statSync(out).size / 1024).toFixed(0)} KiB`);
