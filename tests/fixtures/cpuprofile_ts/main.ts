
import { generic } from "./src/lib.ts";
let t = 0;
for (let i = 0; i < 300; i++) { t += generic(1, 200000); }
import { mapper } from "./src/lib.ts";
for (let i = 0; i < 100; i++) { t += mapper(100000); }
console.log(t);

