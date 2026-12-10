import type { SuperDoc } from 'superdoc'

type DocumentApi = NonNullable<NonNullable<SuperDoc['activeEditor']>['doc']>
type SelectionTarget = NonNullable<ReturnType<SuperDoc['ui']['selection']['getSnapshot']>['selectionTarget']>
type Command = 'edit' | 'delete' | 'split' | 'merge' | 'insert'

export type DocumentContextMenuItem = { label: string; disabled?: boolean; select: () => void }

export async function applyDocumentContextEdit(doc: DocumentApi, command: Command, target: SelectionTarget,
  blockIds: readonly string[], text: string, isCurrent: () => boolean) {
  const checkCurrent = () => {
    if (!isCurrent()) throw new Error('正文已变化，请重新选择位置后再操作。')
  }
  checkCurrent()
  switch (command) {
    case 'edit':
      return (await doc.replace({ target, text })).success
    case 'delete':
      return (await doc.delete({ target, behavior: 'exact' })).success
    case 'insert':
      return (await doc.insert({ target, type: 'text', value: text })).success
  }

  const addresses = await Promise.all(blockIds.map(async nodeId => {
    const { address } = await doc.getNodeById({ nodeId, story: target.story })
    if (address.kind !== 'block') throw new Error('无法定位选中的段落。')
    return address
  }))
  checkCurrent()
  if (command === 'split') {
    if (target.start.kind !== 'text' || target.end.kind !== 'text' || addresses.length !== 1) return false
    return (await doc.blocks.split({ target: addresses[0], offset: target.start.offset || target.end.offset })).success
  }
  if (addresses.length !== 2) return false
  const [first, second] = addresses
  return (await doc.blocks.merge({ first, second })).success
}
