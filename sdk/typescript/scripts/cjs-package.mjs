// The package is "type": "module"; this marks dist/cjs as CommonJS so `require` loads it.
import { writeFileSync } from "node:fs";

writeFileSync("dist/cjs/package.json", JSON.stringify({ type: "commonjs" }) + "\n");
