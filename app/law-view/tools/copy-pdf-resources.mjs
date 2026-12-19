// 保留 PDF.js 的本地字体、CMap、ICC 与 WASM 文件名，供原 PDF 渲染使用。
import { cp, mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
const root=fileURLToPath(new URL('..',import.meta.url));
const source=join(root,'node_modules','pdfjs-dist');
const target=join(root,'public','pdfjs');
await mkdir(target,{recursive:true});
for(const folder of ['cmaps','standard_fonts','iccs','wasm','image_decoders'])await cp(join(source,folder),join(target,folder),{recursive:true});
