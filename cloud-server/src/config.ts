import path from 'node:path'
import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import dotenv from 'dotenv'
import { z } from 'zod'

const currentDir = path.dirname(fileURLToPath(import.meta.url))
const cloudServerRoot = path.resolve(currentDir, '..')

for (const fileName of ['.env', '.env.local']) {
  const envPath = path.join(cloudServerRoot, fileName)
  if (!existsSync(envPath)) {
    continue
  }

  dotenv.config({
    path: envPath,
    override: true,
  })
}

const booleanFromEnv = z
  .union([z.boolean(), z.string()])
  .transform((value) => {
    if (typeof value === 'boolean') {
      return value
    }

    return value === 'true' || value === '1'
  })

const schema = z.object({
  CLOUD_PORT: z.coerce.number().int().positive().default(8788),
  CLOUD_HOST: z.string().default('0.0.0.0'),
  CLOUD_APP_NAME: z.string().default('LawVerify Cloud'),
  // 两个官网域名指向同一套服务，都要允许跨域调用云端接口。
  CLOUD_WEB_ORIGIN: z.string().default('http://127.0.0.1:4273,http://localhost:4273,https://lawverify.zhijing.fun,https://lawagent.zhijing.fun'),
  // 官网对外链接（下载、注册邀请、支付回跳）的统一域名。
  CLOUD_PUBLIC_BASE_URL: z.string().default('https://lawverify.zhijing.fun'),
  RELEASE_DOWNLOAD_BASE_URL: z.string().url().startsWith('https://').optional(),
  ADMIN_EMAILS: z.string().default('admin,972167580@qq.com'),
  ADMIN_INITIAL_EMAIL: z.string().trim().min(1).default('admin'),
  ADMIN_INITIAL_PASSWORD: z.string().optional(),
  JSON_LIMIT: z.string().default('2mb'),
  DATABASE_URL: z.string().optional(),
  AUTO_RUN_MIGRATIONS: booleanFromEnv.default(false),
  MIGRATIONS_DIR: z.string().optional(),
  DEV_PAYMENT_SIMULATION: booleanFromEnv.default(false),
  REFERRAL_REWARDS_ENABLED: booleanFromEnv.default(false),
  REFERRAL_INVITER_POINTS: z.coerce.number().int().min(0).max(10000).default(100),
  REFERRAL_INVITEE_POINTS: z.coerce.number().int().min(0).max(10000).default(50),
  REFERRAL_MIN_PAYMENT_FEN: z.coerce.number().int().positive().default(1000),
  AI_GATEWAY_ENABLED: booleanFromEnv.default(false),
  LLM_BASE_URL: z.string().optional(),
  LLM_API_KEY: z.string().optional(),
  LLM_MODEL: z.string().optional(),
  LLM_CHAT_MODELS: z.string().optional(),
  ASR_BASE_URL: z.string().url().optional(),
  ASR_API_KEY: z.string().optional(),
  ASR_MODEL: z.string().optional(),
  LLM_VISION_BASE_URL: z.string().optional(),
  LLM_VISION_API_KEY: z.string().optional(),
  LLM_VISION_MODEL: z.string().optional(),
  GLM_OCR_URL: z.string().url().default('https://api.z.ai/api/paas/v4/layout_parsing'),
  GLM_OCR_API_KEY: z.string().optional(),
  LLM_TIMEOUT_MS: z.coerce.number().positive().default(120000),
  LLM_TEXT_FALLBACK_ENABLED: booleanFromEnv.default(true),
  EMBEDDING_BASE_URL: z.string().optional(),
  EMBEDDING_API_KEY: z.string().optional(),
  EMBEDDING_MODEL: z.string().optional(),
  EMBEDDING_DIMENSION: z.coerce.number().int().positive().default(1024),
  LAWVERIFY_MCP_PROVIDERS: z.enum(['pkulaw', 'all']).default('pkulaw'),
  YUANDIAN_API_KEY: z.string().optional(),
  YUANDIAN_MCP_URL: z.string().default('https://open.chineselaw.com/mcp'),
  WK_API_KEY: z.string().optional(),
  WK_MCP_URL: z.string().default('https://mcp.wkinfo.com.cn/mcp-servers/integrated/'),
  PKULAW_API_KEY: z.string().optional(),
  PKULAW_MCP_URL: z.string().optional(),
  JWT_SECRET: z.string().default('lawverify-cloud-dev-secret'),
  JWT_EXPIRES_IN: z.string().default('12h'),
  ALIYUN_SMS_SIGN_NAME: z.string().trim().optional(),
  ALIYUN_SMS_TEMPLATE_CODE: z.string().trim().optional(),
  SMS_OTP_SECRET: z.string().trim().optional(),
  SMS_TRUST_PROXY_CIDRS: z.string().trim().optional(),
  ALIPAY_APP_ID: z.string().optional(),
  ALIPAY_PRIVATE_KEY: z.string().optional(),
  ALIPAY_PUBLIC_KEY: z.string().optional(),
  ALIPAY_GATEWAY: z.string().default('https://openapi.alipay.com/gateway.do'),
  ALIPAY_NOTIFY_URL: z.string().optional(),
  WECHAT_PAY_APP_ID: z.string().optional(),
  WECHAT_PAY_MCH_ID: z.string().optional(),
  WECHAT_PAY_PRIVATE_KEY: z.string().optional(),
  WECHAT_PAY_SERIAL_NO: z.string().optional(),
  WECHAT_PAY_PLATFORM_SERIAL_NO: z.string().optional(),
  WECHAT_PAY_PLATFORM_PUBLIC_KEY: z.string().optional(),
  WECHAT_PAY_API_V3_KEY: z.string().optional(),
  WECHAT_PAY_NOTIFY_URL: z.string().optional(),
  WECHAT_PAY_API_BASE: z.string().default('https://api.mch.weixin.qq.com'),
})

const parsed = schema.parse(process.env)
const corsOrigins = parsed.CLOUD_WEB_ORIGIN.split(',').map((item) => item.trim()).filter(Boolean)

export const config = {
  ...parsed,
  cloudServerRoot,
  corsOrigins,
  primaryWebOrigin: corsOrigins[0] ?? 'http://127.0.0.1:4273',
}
