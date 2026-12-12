export const hasFiles = dataTransfer => dataTransfer?.types.includes('Files') ?? false;

function readEntries(reader) {
  return new Promise((resolve, reject) => reader.readEntries(resolve, reject));
}

async function appendEntry(entry, files) {
  if (entry.isFile) {
    const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
    const path = entry.fullPath.slice(1);
    if (path.includes('/')) Object.defineProperty(file, 'webkitRelativePath', { value: path });
    files.push(file);
  } else if (entry.isDirectory) {
    const reader = entry.createReader();
    let entries = await readEntries(reader);
    while (entries.length) {
      for (const child of entries) await appendEntry(child, files);
      entries = await readEntries(reader);
    }
  }
}

export async function droppedFiles(dataTransfer) {
  const items = Array.from(dataTransfer.items).filter(item => item.kind === 'file');
  const entries = items.map(item => item.webkitGetAsEntry?.() || item.getAsFile());
  if (!entries.some(Boolean)) return Array.from(dataTransfer.files);
  const files = [];
  for (const entry of entries) {
    if (entry instanceof File) files.push(entry);
    else if (entry) await appendEntry(entry, files);
  }
  return files;
}
