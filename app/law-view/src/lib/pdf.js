import * as pdfjs from 'pdfjs-dist/build/pdf.mjs';
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

const base=new URL(import.meta.env.BASE_URL+'pdfjs/',document.baseURI).href;
pdfjs.GlobalWorkerOptions.workerSrc=workerUrl;

export const localPdfLib={...pdfjs,getDocument(source){
  const input=typeof source==='string'||source instanceof URL?{url:source}:
    source instanceof ArrayBuffer||ArrayBuffer.isView(source)?{data:source}:source;
  return pdfjs.getDocument({...input,cMapPacked:true,cMapUrl:base+'cmaps/',standardFontDataUrl:base+'standard_fonts/',iccUrl:base+'iccs/',wasmUrl:base+'wasm/',useSystemFonts:true});
}};
