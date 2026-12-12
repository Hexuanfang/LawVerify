const colors = { fail: 'FBE5E3', miss: 'FBE5E3', warn: 'FFF3D9' };
export const wordNamespaces = { w: 'http://schemas.openxmlformats.org/wordprocessingml/2006/main' };
export const xmlEscape = value => value.replace(/[&<>"']/g, char =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);

function run(text, { bold = false, size = 22, color } = {}) {
  return `<w:r><w:rPr><w:rFonts w:ascii="SimSun" w:hAnsi="SimSun" w:eastAsia="SimSun"/><w:sz w:val="${size}"/>` +
    (bold ? '<w:b/>' : '') + (color ? `<w:shd w:val="clear" w:fill="${color}"/>` : '') +
    `</w:rPr><w:t xml:space="preserve">${xmlEscape(text)}</w:t></w:r>`;
}

export function bodyProjection(doc, highlights, samplePreview = false) {
  const body = doc.paragraphs.map((text, index) => {
    const format = doc.format?.[index];
    const heading = format === 'heading';
    const indent = format === 'indent';
    const review = highlights && doc.items.find(item => item.block === index);
    const color = review && colors[review.status];
    const properties = '<w:pPr>' +
      `<w:spacing w:before="${heading ? 300 : 0}" w:after="120" w:line="432" w:lineRule="exact"/>` +
      (samplePreview && index === doc.previewPageBreak ? '<w:pageBreakBefore/>' : '') +
      (indent ? '<w:ind w:firstLine="450"/>' : '') +
      (heading ? '' : '<w:jc w:val="both"/>') + '</w:pPr>';
    const label = text.match(/^(原告|被告)：/u)?.[0];
    const size = samplePreview ? (heading ? 28 : 27) : 22;
    const content = heading ? run(text, { bold: true, size }) :
      label ? run(label, { bold: true, color, size }) + run(text.slice(label.length), { color, size }) : run(text, { color, size });
    return '<w:p>' + properties + content + '</w:p>';
  });
  return body.join('');
}

export function titleProjection(title, size = 20) {
  return `<p style="text-align:center;margin-bottom:18px;line-height:38.4px"><span style="font-family:SimSun;font-size:${size}px;font-weight:700">${xmlEscape(title)}</span></p>`;
}

export function fallbackProjection(doc, highlights) {
  return titleProjection(doc.title) + doc.paragraphs.map((text, index) => {
    const format = doc.format?.[index];
    const heading = format === 'heading';
    const indent = format === 'indent' ? '　　' : '';
    const review = highlights && doc.items.find(item => item.block === index);
    const color = review && colors[review.status];
    const style = `font-family:SimSun;font-size:15px;font-weight:${heading ? 700 : 400};`;
    return `<p style="line-height:28.8px;margin:${heading ? 20 : 0}px 0 8px"><span style="${style}background-color:#${color || 'FFFFFF'}">${indent}${xmlEscape(text)}</span></p>`;
  }).join('');
}
