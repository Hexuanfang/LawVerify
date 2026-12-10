export type RoleType = import('../../server/src/intelligence/case-roles').CaseRole
export type PointLogType = 'consume' | 'recharge' | 'refund' | 'adjust' | 'freeze' | 'unfreeze'
export type PointActionType =
  | 'document_parse'
  | 'evidence_summary'
  | 'legal_check'
  | 'case_reference'
  | 'evidence_match'
  | 'crosscheck_paragraph'
  | 'crosscheck_full'
  | 'pleading_full'

export type EvidenceType = 'pdf' | 'ppt' | 'image' | 'word' | 'text' | 'other'
export type EvidenceFragmentType = 'document' | 'page' | 'paragraph' | 'ocr_block' | 'image_region' | 'audio_segment'
export type EvidenceFragmentSourceKind = 'native_text' | 'ocr' | 'asr' | 'vision'
export type ClaimUnitStatus = 'unmatched' | 'linked' | 'matched' | 'conflicted' | 'insufficient'
export type ClaimEvidenceRelation = 'support' | 'partial' | 'contradict' | 'unrelated' | 'insufficient'
export type ClaimEvidenceMatchSource = 'manual' | 'heuristic' | 'model'
export type EvidenceInsightStatus = 'idle' | 'processing' | 'ready' | 'failed'

export interface UserAccount {
  id: string
  name: string
  phone: string
  email: string
  organization: string
  title: string
  points: number
  pointLogs: Array<{
    id: string
    type: PointLogType
    amount: number
    note: string
    createdAt: string
  }>
}

export type PaymentProvider = 'alipay' | 'wechat'
export type RechargeOrderStatus = 'pending' | 'paid' | 'closed' | 'failed'

export interface RechargePackage {
  id: string
  title: string
  description: string
  points: number
  amountFen: number
}

export interface PaymentProviderStatus {
  id: PaymentProvider
  label: string
  enabled: boolean
  reason?: string
}

export interface ReleaseItem {
  id: string
  version: string
  platform?: 'win32' | 'darwin'
  arch?: 'x64' | 'arm64'
  channel: string
  sizeLabel: string
  publishedAt: string
  sha256: string
  notes: string[]
  downloadUrl: string
}

export interface RechargeOrder {
  id: string
  userId: string
  packageId: string
  channel: PaymentProvider
  title: string
  description: string
  amountFen: number
  points: number
  outTradeNo: string
  status: RechargeOrderStatus
  qrCodeContent?: string
  paymentUrl?: string
  providerOrderId?: string
  providerMessage?: string
  pointLogId?: string
  createdAt: string
  updatedAt: string
  expiresAt: string
  paidAt?: string
}

export const EVIDENCE_PARSING_LABELS = {
  queued: '等待解析', processing: '正在解析', ready: '解析已完成',
  review_required: '待人工审核', failed: '解析失败，待审核',
} as const

export interface Evidence {
  parsing?: {
    status: 'queued' | 'processing' | 'ready' | 'review_required' | 'failed'
    revision: string
    sourceKey: string
    artifactKey?: string
    mode: 'auto' | 'document' | 'chat'
    engineVersion?: string
    warnings?: string[]
    error?: string
    updatedAt: string
    reviewedAt?: string
  }
  id: string
  caseId: string
  number: string
  name: string
  type: EvidenceType
  fileName: string
  relativePath?: string
  contentHash?: string
  sourceFingerprint?: string
  duplicateOf?: string
  directoryId?: string
  sourceNumber?: string
  uploadedAt: string
  ocrText: string
  previewDataUrl?: string
  sourceDataUrl?: string
  storageKey?: string
  storageUrl?: string
  pageImageDataUrls?: string[]
  sourceMimeType?: string
  pages?: number
  anchorHint?: string
  summaryText?: string
  summaryStatus?: 'idle' | 'processing' | 'ready' | 'failed'
  summaryError?: string
  summaryUpdatedAt?: string
  summaryCacheKey?: string
}

export interface EvidenceFragment {
  id: string
  caseId: string
  evidenceId: string
  fragmentType: EvidenceFragmentType
  sourceKind: EvidenceFragmentSourceKind
  sequence: number
  locator: string
  text: string
  summary: string
  keywords: string[]
  page?: number
  timeStartMs?: number
  timeEndMs?: number
  confidence?: number
}

export interface EvidenceLink {
  id?: string
  propositionId?: string
  propositionQuote?: string
  evidenceId: string
  locator: string
  quote: string
  sentenceIndex?: number
  sentenceText?: string
  note?: string
  relation?: 'support' | 'contradict' | 'context'
  reason?: string
}

export type ParagraphReferenceType = 'case' | 'statute'

export type LegalFinding = {
  from: number; to: number; text: string; kind: 'statute' | 'case'
  status: 'repealed' | 'amended' | 'verified' | 'unverified' | 'invalid_format'
  message: string; sourceUrl?: string; checkedAt?: string
}

export interface ParagraphReference {
  id?: string
  propositionId?: string
  propositionQuote?: string
  type: ParagraphReferenceType
  targetId: string
  sourceTitle: string
  label: string
  locator: string
  quote: string
  sourceUrl?: string
  caseDetails?: Pick<import('../../server/src/intelligence/verification/protocol').CaseVerification, 'caseNumber' | 'court' | 'judgmentDate'>
  sentenceIndex?: number
  sentenceText?: string
  note?: string
  reason?: string
  warning?: 'statute-repealed' | 'statute-amended' | 'statute-content-missing'
}

export type { DocKey } from '../../server/src/intelligence/verification/protocol'

export interface CertificateParagraph {
  aiOrigin?: import('../../server/src/intelligence/verification/protocol').Declaration['aiOrigin']
  evidenceCell?: import('../../server/src/intelligence/verification/protocol').EvidenceCell
  id: string
  text: string
  richText?: string
  note?: string
  verified: boolean
  link?: EvidenceLink
  links?: EvidenceLink[]
  references?: ParagraphReference[]
  linkageFocus?: SentenceLinkageFocus[]
}

export interface SentenceLinkageFocus {
  sentenceIndex: number
  sentenceText: string
  kind: 'fact' | 'dispute' | 'legal_issue' | 'identity' | 'background' | 'heading'
  priority: 'high' | 'normal' | 'skip'
  reason: string
  evidenceNeeded: boolean
  statuteNeeded: boolean
  caseNeeded: boolean
}

export interface ClaimUnit {
  id: string
  caseId: string
  certificateId: string
  paragraphId: string
  sentenceIndex: number
  text: string
  normalizedText: string
  sourceParagraphText: string
  labels: string[]
  status: ClaimUnitStatus
}

export interface ClaimEvidenceMatch {
  id: string
  caseId: string
  claimUnitId: string
  evidenceId: string
  evidenceFragmentId: string
  relation: ClaimEvidenceRelation
  score: number
  reason?: string
  quote?: string
  locator: string
  source: ClaimEvidenceMatchSource
  verified: boolean
}

export interface EvidenceInsight {
  id: string
  caseId: string
  evidenceId: string
  version: number
  summary: string
  keyFacts: string[]
  entities: string[]
  timelineEvents: string[]
  amounts: string[]
  positions: string[]
  issues: string[]
  materialRole?: 'source_evidence' | 'identity' | 'working_draft' | 'party_statement' | 'reference_material' | 'unknown'
  proofPurposes?: string[]
  proofLimitations?: string[]
  disputedPoints?: string[]
  keyExcerpts?: { quote: string; significance: string; pageNumber?: number }[]
  sourceFragmentIds: string[]
  confidence: number
  status: EvidenceInsightStatus
  error?: string
  // 超大材料走检索式理解时的覆盖情况。
  coverage?: EvidenceInsightCoverage
  // 规则扫描出的程序与形式风险。
  risks?: EvidenceRiskFinding[]
  updatedAt: string
}

export interface EvidenceInsightCoverage {
  mode: 'full' | 'retrieval'
  totalChunks: number
  coveredChunks: number
  coveredChars: number
  totalChars: number
  coveredChunkIndexes: number[]
  queries: string[]
}

export type EvidenceRiskKind =
  | 'limitation-deadline'
  | 'evidence-form'
  | 'original-missing'
  | 'signature-seal'
  | 'page-continuity'
  | 'delivery-address'
  | 'party-identity'

export interface EvidenceRiskFinding {
  kind: EvidenceRiskKind
  severity: 'high' | 'medium' | 'low'
  message: string
  excerpt?: string
}

export interface CaseContextSupportItem {
  fact: string
  evidenceIds: string[]
  evidenceNumbers: string[]
}

export interface CaseContextMemory {
  id: string
  caseId: string
  version: number
  summary: string
  parties: string[]
  disputeFocuses: string[]
  claimsAndDefenses: string[]
  disputedFacts: string[]
  timeline: string[]
  paymentFlow: string[]
  keyPersons: string[]
  keyAmounts: string[]
  lawyerFocuses: string[]
  evidenceWeaknesses: string[]
  proceduralRisks: string[]
  contradictions: string[]
  openQuestions: string[]
  supportMatrix: CaseContextSupportItem[]
  evidenceInsightIds: string[]
  updatedAt: string
}

export interface DraftMemoryParagraphPlan {
  paragraphId: string
  intent: string
  evidenceNumbers: string[]
}

export interface DraftMemory {
  id: string
  caseId: string
  certificateId: string
  writingGoal: string
  caseContextMemoryId?: string
  usedEvidenceInsightIds: string[]
  paragraphPlans: DraftMemoryParagraphPlan[]
  updatedAt: string
}

export interface Certificate {
  docKey?: import('../../server/src/intelligence/verification/protocol').DocKey
  documentClassification?: import('../../server/src/intelligence/verification/protocol').DocumentClassification
  verification?: import('../../server/src/intelligence/verification/protocol').VerificationResult
  officeFile?: {
    id: string
    fileName: string
    format: 'doc' | 'docx' | 'txt' | 'md' | 'markdown'
    version: number
    sha256: string
    contentHash: string
    updatedAt: string
    sessionId?: string
  }
  id: string
  caseId: string
  title: string
  role: RoleType
  focus: string
  paragraphIds: string[]
  paragraphs: CertificateParagraph[]
  createdAt: string
  // 上次联动所依赖的材料指纹：材料新增、删除或重新理解后会变化。
  linkageInputKey?: string
  // 联动结果是否已因材料变化而过时。
  linkageStale?: boolean
}

/** 全局搜索范围 */
export type SearchScope = 'evidence' | 'paragraph' | 'statute' | 'case'

export interface SearchResult {
  id: string
  scope: SearchScope
  title: string
  snippet: string
  score: number
  target: {
    caseId?: string
    evidenceId?: string
    certificateId?: string
    paragraphId?: string
    statuteId?: string
    knowledgeCaseId?: string
  }
}

export interface WorkspaceSearchResponse {
  results: SearchResult[]
  truncated: boolean
  externalCaseSearch: { query: string; available: boolean }
}

export interface CaseBasicInfo {
  plaintiff?: string
  defendant?: string
  ourSide?: 'plaintiff' | 'defendant' | null
  cause?: string
  court?: string
  caseNumber?: string
}

export interface CaseFolder {
  id: string
  name: string
  description: string
  basicInfo?: CaseBasicInfo
  createdAt: string
  status: 'draft' | 'in_review' | 'ready'
  agent?: CaseAgentState
}

export interface CasePositionDraft {
  party: string
  role: RoleType
  goals: string[]
  admissions: string[]
  disputes: string[]
  boundaries: string[]
}

export interface CaseAgentState {
  autoAnalyze?: boolean
  position?: CasePositionDraft & { version: number; confirmedAt: string }
  task?: { revision: number; status: 'queued' | 'processing' | 'ready' | 'failed'; stage: string; error?: string; evidenceIds?: string[]; skippedEvidenceIds?: string[]; duplicateEvidenceIds?: string[]; startedAt?: string }
  messages?: Array<{ id: string; role: 'user' | 'assistant'; content: string; createdAt: string }>
  strategy?: {
    inputKey: string
    positionVersion: number
    memoryVersion: number
    summary: string
    nextSteps: string[]
    warnings: string[]
    claims: Array<{
      id: string
      claim: string
      requirements: string[]
      burden: string
      supportEvidenceIds: string[]
      adverseEvidenceIds: string[]
      gaps: string[]
      counterargument: string
      response: string
      status: 'supported' | 'needs_evidence' | 'alternative'
    }>
  }
}

export interface KnowledgeCaseExcerpt {
  id: string
  caseId: string
  excerptType: 'holding' | 'reasoning' | 'issue'
  locator: string
  content: string
  summary: string
  keywords: string[]
}

export interface KnowledgeCase {
  id: string
  title: string
  caseNumber: string
  courtName: string
  judgeNames?: string[]
  searchScore?: number
  searchMatches?: { courtMatched: boolean; judgeMatched: boolean }
  courtLevel: string
  region: string
  trialLevel: string
  caseType: string
  cause: string
  judgmentDate: string
  effectiveDate: string
  issueSummary: string
  holdingSummary: string
  reasoningSummary: string
  resultSummary: string
  sourceUrl?: string
  sourceType: string
  keywords: string[]
  focusTags: string[]
  referencedStatutes: string[]
  excerpts: KnowledgeCaseExcerpt[]
}

export interface KnowledgeStatuteArticle {
  id: string
  documentId: string
  articleNumber: string
  clauseNumber?: string
  itemNumber?: string
  content: string
  plainText: string
  aliases: string[]
  topicTags: string[]
}

export type LegalSourceProvider = 'npc_flk' | 'moj_xzfg' | 'gov_gjgzk' | 'moj_regulations'

export interface KnowledgeStatuteDocument {
  id: string
  title: string
  docType: string
  issuer: string
  effectiveStatus: 'effective' | 'amended' | 'repealed'
  effectiveDate: string
  publishDate: string
  revisionDate?: string
  version: string
  sourceUrl?: string
  sourceTextUrl?: string
  sourcePdfUrl?: string
  sourceProvider?: LegalSourceProvider
  sourceAuthority?: string
  sourceDocumentId?: string
  sourceVerifiedAt?: string
  keywords: string[]
  articles: KnowledgeStatuteArticle[]
}

export type KnowledgeFileKind = 'word' | 'pdf' | 'text' | 'other'
export type KnowledgeFileProcessingStatus = 'ready' | 'pending' | 'failed'

export interface KnowledgeFileRecord {
  id: string
  title: string
  fileName: string
  fileExtension: string
  mimeType: string
  fileKind: KnowledgeFileKind
  uploadedAt: string
  updatedAt: string
  fileSize?: number
  extractionStatus: KnowledgeFileProcessingStatus
  extractionError?: string
  extractedText: string
  summary: string
  vectorStatus: KnowledgeFileProcessingStatus
  vectorError?: string
  vectorChunkCount: number
  vectorKeywords: string[]
  vectorUpdatedAt?: string
  linkedStatuteIds: string[]
}

export interface AppState {
  aiBillingMode?: 'cloud' | 'client'
  user: UserAccount
  cases: CaseFolder[]
  evidences: Evidence[]
  evidenceFragments: EvidenceFragment[]
  evidenceInsights: EvidenceInsight[]
  caseContextMemories: CaseContextMemory[]
  draftMemories: DraftMemory[]
  certificates: Certificate[]
  claimUnits: ClaimUnit[]
  claimEvidenceMatches: ClaimEvidenceMatch[]
  knowledgeCases: KnowledgeCase[]
  knowledgeFiles: KnowledgeFileRecord[]
  knowledgeStatutes: KnowledgeStatuteDocument[]
  paymentOrders: RechargeOrder[]
}

export interface LoginPayload {
  account: string
  password: string
  loginType: 'password' | 'code'
}
