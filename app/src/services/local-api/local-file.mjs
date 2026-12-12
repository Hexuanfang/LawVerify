export function filePickerBridge() {
  if (typeof navigator !== 'undefined' && navigator.userAgent.includes('Windows')) {
    return globalThis.__TAURI__?.core?.invoke;
  }
}

export function asBrowserFile(file) {
  return file.toBrowserFile ? file.toBrowserFile() : file;
}

export function localFile(invoke, [id, name, webkitRelativePath, size, lastModified]) {
  const extension = name.split('.').pop().toLowerCase();
  const type = ({
    avif: 'image/avif', bmp: 'image/bmp', gif: 'image/gif', jpeg: 'image/jpeg', jpg: 'image/jpeg',
    png: 'image/png', svg: 'image/svg+xml', tif: 'image/tiff', tiff: 'image/tiff', webp: 'image/webp',
    txt: 'text/plain', md: 'text/markdown', markdown: 'text/markdown', csv: 'text/csv', tsv: 'text/tab-separated-values', pdf: 'application/pdf',
    docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  })[extension] || 'application/octet-stream';
  async function toBrowserFile() {
    const bytes = await invoke('read_import_file', { id });
    const file = new File([bytes], name, { type, lastModified });
    Object.defineProperty(file, 'webkitRelativePath', { value: webkitRelativePath });
    return file;
  }
  return {
    name, webkitRelativePath, size, lastModified, type, toBrowserFile,
    async text() { return (await toBrowserFile()).text(); },
  };
}
