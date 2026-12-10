type Region = { page: number; bbox: number[]; coordinateSpace: string; text: string; locator?: string }

export type EvidenceBox = { bounds: number[]; space: 'normalized' | 'pdf' | 'pixel' }

export function evidenceRegion(blocks: Region[], engine: string, quote: string, locator: string, page?: number) {
  const compact = (text: string) => text.replace(/\s/gu, '')
  const excerpt = compact(quote)
  if (!excerpt) return undefined
  const candidates = blocks.filter(block => Number.isInteger(block.page) && block.page >= 1 && (page === undefined || block.page === page)
    && block.bbox.length === 4 && block.bbox.every(Number.isFinite)
    && block.bbox[2] > block.bbox[0] && block.bbox[3] > block.bbox[1]
    && (compact(block.text) === excerpt || (excerpt.length >= 8 && compact(block.text).includes(excerpt))))
  const exactLocator = candidates.filter(block => block.locator && block.locator === locator)
  const exactQuote = candidates.filter(block => compact(block.text) === excerpt)
  const eligible = exactLocator.length ? exactLocator : exactQuote.length ? exactQuote : candidates
  const distinct = new Map(eligible.map(block => [JSON.stringify([block.page, block.coordinateSpace, block.bbox]), block]))
  if (distinct.size !== 1) return undefined
  const [block] = distinct.values()
  const { coordinateSpace: space } = block
  if (space !== 'normalized' && space !== 'pdf' && space !== 'pixel') return undefined
  const scale = space === 'normalized' && !engine.startsWith('textualization-') ? 1000 : 1
  const bounds = block.bbox.map(value => value / scale)
  if (space === 'normalized' && bounds.some(value => value < 0 || value > 1)) return undefined
  const box: EvidenceBox = { bounds, space }
  return { page: block.page, box }
}
