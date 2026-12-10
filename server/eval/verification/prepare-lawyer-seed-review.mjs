import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'

const readSeed = async name => JSON.parse(await readFile(new URL(`./fixtures/seed/${name}.json`, import.meta.url), 'utf8'))

export async function prepareLawyerSeedReview() {
  const [documents, sources, expected, provenance] = await Promise.all(
    ['documents', 'sources', 'expected', 'provenance'].map(readSeed),
  )
  const byDocument = new Map(documents.map(document => [document.id, document]))
  const { prototypePath, normalizedSha256 } = provenance
  return {
    schemaVersion: 1,
    dataset: 'c1/c2 演示种子复标',
    provenance: { prototypePath, normalizedSha256 },
    reviewer: null,
    reviewedAt: null,
    instructions: [
      '在独立副本上标注。先读同一文书的相关段落和卷内材料，再决定每个原文片段应拆成零条、一条或多条主张。',
      '位置采用从 0 开始的段号和 UTF-16 字符偏移；结束位置不包含在引文内。表格行列仅在能核对原表时填写。',
      '为每条主张填写类型、原文位置、通过/预警/不通过/缺源/待核、适用检查、主出处、反证和导出预期。无结论的字段保持空值。',
      '材料目录和摘录源自演示原型。法源版本、真实页行和出处真实性须对照原件，无法核对时记录限制或待核。',
      '填写每段是否完成。审完后没有可核验主张时，保留空清单并填写原因。材料侧问题记录在材料核对项。',
    ],
    documents,
    caseSources: sources.map(({ caseId, materials, excerpts }) => ({ caseId, materials, excerpts })),
    reviewItems: expected.map(({ documentId, paragraphIndex }, index) => {
      const document = byDocument.get(documentId)
      if (!document || (paragraphIndex !== null && typeof document.paragraphs[paragraphIndex] !== 'string')) {
        throw new Error(`种子复标入口无法定位到文书原文：${documentId} / ${paragraphIndex}`)
      }
      return {
        reviewId: `R${String(index + 1).padStart(2, '0')}`,
        documentId,
        paragraphIndex,
        kind: paragraphIndex === null ? 'materials' : 'paragraph',
        reviewed: false,
        claims: [],
        notes: null,
      }
    }),
    claimTemplate: {
      type: null, quote: null, location: { paragraphIndex: null, start: null, end: null, row: null, column: null },
      verdict: null, checks: {}, lawyerPrimarySource: null, otherSources: [], conflicts: [], allowExport: null, notes: null,
    },
    sourceTemplate: { id: null, locator: null },
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const { values: { out } } = parseArgs({ options: { out: { type: 'string' } } })
  if (!out) throw new Error('用法：node eval/verification/prepare-lawyer-seed-review.mjs --out <path>')
  const packet = await prepareLawyerSeedReview()
  const output = resolve(out)
  await mkdir(dirname(output), { recursive: true })
  await writeFile(output, `${JSON.stringify(packet, null, 2)}\n`, { flag: 'wx' })
  console.log(`已生成 ${packet.reviewItems.length} 个复标入口：${output}`)
}
