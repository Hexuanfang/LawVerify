const referencePattern = /(?:银行)?(?:交易|付款|支付|流水|回单)(?:参考)?(?:编号|号码|号)\s*[：:]?\s*([A-Z0-9][A-Z0-9-]{5,39})(?![A-Z0-9-])/gu
const receiptStatusField = /(交易状态|付款状态|支付状态|处理结果|冲正状态|退款状态|撤销状态)\s*[：:]\s*([^，,。；;！？\n\r]+)\s*/gu

export function paymentReferences(text: string) {
  return new Set([...text.normalize('NFKC').toUpperCase().matchAll(referencePattern)].map(match => match[1]))
}

export function paymentReceiptStatus(text: string): 'success' | 'failed' | 'pending' | undefined {
  const values = [...text.normalize('NFKC').matchAll(receiptStatusField)].flatMap(([, field, raw]) => {
    const value = raw.trim()
    if (/冲正状态|退款状态|撤销状态/u.test(field)) return /^(?:未冲正|未退款|未撤销|无)$/u.test(value) ? [] : ['pending' as const]
    if (/^(?:(?:交易|付款|支付)?成功|已入账|已到账)$/u.test(value)) return ['success' as const]
    if (/^(?:(?:交易|付款|支付)?失败|未成功)$/u.test(value)) return ['failed' as const]
    return ['pending' as const]
  })
  if (!values.length) return undefined
  return values.every(value => value === values[0]) ? values[0] : 'pending'
}

export function paymentReceiptAmount(text: string) {
  const field = /(?:交易金额|付款金额|实付金额|金额\s*\(小写\))\s*:\s*([^。；;！？\n\r]+)/iu.exec(text.normalize('NFKC'))
  if (!field) return undefined
  const value = field[1].trim()
  const amount = /^(?:(?:人民币|CNY|RMB|¥)\s*)?(\d[\d,]*(?:\.\d+)?)\s*(万)?\s*(元)?$/iu.exec(value)
  return amount && (amount[3] || /^(?:人民币|CNY|RMB|¥)/iu.test(value)) ? amount : undefined
}
