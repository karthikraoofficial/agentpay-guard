// The Console's TypeScript snippets (web/src/data/console-snippets.json, #389) must compile
// against this SDK as it is: each is filled in with sample values, pointed at ./src instead
// of the package name, and type-checked with the SDK's own strict settings. Run by `npm test`.
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const source = join(root, "..", "..", "web", "src", "data", "console-snippets.json");
const out = join(root, "dist-snippets");
const values = {
  API_URL: "https://guard.example.com",
  AGENT_KEY: "apg_test_example",
  PAYER_REF: "sandbox-payer",
  WEBHOOK_SECRET: "whsec_example",
};

const snippets = JSON.parse(readFileSync(source, "utf8")).snippets.filter(
  (s) => s.language === "ts",
);
if (snippets.length === 0) throw new Error(`no TypeScript snippets in ${source}`);

rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
const files = snippets.map((snippet) => {
  let code = snippet.template.replace(/\{\{(\w+)\}\}/g, (_, name) => {
    if (!(name in values)) throw new Error(`${snippet.id}: unknown placeholder ${name}`);
    return values[name];
  });
  if (!code.includes('from "agentpay-guard-sdk"')) {
    throw new Error(`${snippet.id}: doesn't import from "agentpay-guard-sdk"`);
  }
  code = code.replaceAll('from "agentpay-guard-sdk"', 'from "../src/index.js"');
  const file = join(out, `${snippet.id}.ts`);
  // An `export {}` makes each file a module, so top-level await is allowed.
  writeFileSync(file, `${code}\nexport {};\n`);
  return file;
});

const tsconfig = join(out, "tsconfig.json");
writeFileSync(
  tsconfig,
  JSON.stringify({ extends: "../tsconfig.json", compilerOptions: { noEmit: true }, include: ["*.ts"] }),
);
const tsc = join(root, "node_modules", "typescript", "bin", "tsc");
execFileSync(process.execPath, [tsc, "-p", tsconfig], { stdio: "inherit" });
console.log(`${files.length} TypeScript snippet(s) compile against the SDK`);
