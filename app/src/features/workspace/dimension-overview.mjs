import { createDimensionVerifier } from '../../services/local-api/dimension-checks.mjs';
import { validCandidate } from '../../services/local-api/docling.mjs';
import { numberReviewItems } from '../document-editor/review-boxes.mjs';
import { reportedDimensions } from './review-details.mjs';

export function reviewDimensionOverview(doc, materials = []) {
  const items = doc && numberReviewItems(doc).items.filter(item => item.chunkId && Array.isArray(item.candidates));
  if (!items?.length) return null;
  const counts = reportedDimensions.map(dimension => ({ ...dimension, pass:0, warning:0, unknown:0 }));
  const blocks = new Map();
  const differences = [];
  const verify = createDimensionVerifier(materials);
  for (const item of items) {
    const block = { ...item, candidates:item.candidates.filter(candidate => validCandidate(candidate, materials)), dimensionFindings:{} };
    if (doc.phase === 'ready' && !item.awaitingRecheck && !item.rechecking && item.status !== 'pending') {
      block.dimensionFindings = verify(block);
    }
    blocks.set(block.id, block);
    for (const count of counts) {
      const finding = block.dimensionFindings[count.code];
      const status = finding?.status;
      count[status === '通过' ? 'pass' : status === '预警' ? 'warning' : 'unknown']++;
      if (status !== '预警') continue;
      finding.rows.forEach((row,index) => {
        if (row.equal !== false) return;
        differences.push({ ...row, key:`${block.id}/${count.code}/${index}`,
          itemId:block.id, number:block.reviewNumber, code:count.code, dimension:count.name });
      });
    }
  }
  return { blocks, counts, differences, total:items.length };
}
