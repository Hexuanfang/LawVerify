import { Router, type NextFunction, type Request, type Response } from 'express'
import { dirname } from 'node:path'

import { config } from '../config.js'
import { cocreateApplicationSchema, submitCocreateApplication } from '../cocreate-service.js'
import { assertSessionIsActive, verifyToken } from '../commercial/auth-service.js'
import { AppError } from '../core/app-error.js'
import { sendSuccess } from '../http.js'
import { sitePlans } from '../mock-data.js'
import { getReleaseSha256 } from '../release-checksum.js'
import { resolveModelAsset } from '../model-assets.js'
import { buildReleaseDownloadUrl, getLatestPublicRelease, listPublicReleases, resolveReleaseDownloadAsset } from '../release-service.js'

export const siteRouter = Router()

siteRouter.get('/site/config', (_request, response) => {
  sendSuccess(response, {
    siteName: 'LawVerify',
    appName: config.CLOUD_APP_NAME,
    webOrigin: config.primaryWebOrigin,
    supportEmail: 'support@lawverify.com',
    accountCenterUrl: `${config.primaryWebOrigin}/console`,
  })
})

siteRouter.get('/plans', (_request, response) => {
  sendSuccess(response, {
    items: sitePlans,
  })
})

async function getCocreateApplicantUserId(authorization: string | undefined) {
  if (!authorization?.startsWith('Bearer ')) return null
  let claims: ReturnType<typeof verifyToken>
  try {
    claims = verifyToken(authorization.slice('Bearer '.length).trim())
  } catch {
    return null
  }
  try {
    await assertSessionIsActive(claims)
  } catch (error) {
    // 已失效的登录态可匿名提交，校验服务故障时让用户重试以保留账号关联。
    if (error instanceof AppError && error.statusCode === 401) return null
    throw new AppError('暂时无法验证产品账号，请稍后重试。', 503, 'COCREATE_ACCOUNT_UNAVAILABLE')
  }
  return claims.sub
}

siteRouter.post('/cocreate/applications', async (request, response) => {
  if (typeof request.body?.contact === 'string' && request.body.email === undefined && request.body.phone === undefined) {
    throw new AppError('报名表单已更新，请刷新页面后填写邮箱和手机号。', 400, 'COCREATE_FORM_UPDATED')
  }
  const application = cocreateApplicationSchema.parse(request.body)
  const applicantUserId = await getCocreateApplicantUserId(request.header('authorization'))
  const result = await submitCocreateApplication(application, applicantUserId).catch(error => {
    if (error instanceof AppError && error.statusCode < 500) throw error
    throw new AppError('暂时无法保存报名，请稍后重试。', 503, 'COCREATE_SUBMISSION_UNAVAILABLE')
  })
  response.setHeader('Cache-Control', 'no-store')
  sendSuccess(response, result)
})

siteRouter.get('/releases/latest', async (request, response) => {
  const platform = request.query.platform === undefined ? 'win32' : String(request.query.platform)
  const arch = request.query.arch === undefined ? 'x64' : String(request.query.arch)
  const channel = request.query.channel === undefined ? 'stable' : String(request.query.channel)
  const release = await getLatestPublicRelease(platform, arch, channel)
  response.setHeader('Cache-Control', 'no-store')
  sendSuccess(response, release)
})

siteRouter.get('/releases', async (_request, response) => {
  const items = await listPublicReleases()
  sendSuccess(response, {
    items,
  })
})

siteRouter.get('/releases/:releaseId/checksum', async (request, response) => {
  const asset = await resolveReleaseDownloadAsset(String(request.params.releaseId))
  const sha256 = await getReleaseSha256(asset.filePath)
  response.setHeader('Cache-Control', 'no-cache')
  response.setHeader('Content-Disposition', `attachment; filename="${asset.fileName}.sha256"`)
  response.type('text/plain').send(`${sha256}  ${asset.fileName}\n`)
})

async function downloadRelease(request: Request, response: Response, next: NextFunction, immutable = false) {
  const asset = await resolveReleaseDownloadAsset(String(request.params.releaseId))
  const sha256 = await getReleaseSha256(asset.filePath)
  if (!immutable && config.RELEASE_DOWNLOAD_BASE_URL) {
    response.redirect(302, buildReleaseDownloadUrl(asset.id, sha256, asset.fileName))
    return
  }
  if (immutable && (request.params.sha256 !== sha256 || request.params.fileName !== asset.fileName)) {
    throw new AppError('安装包已更新，请从下载中心获取最新版本。', 404, 'RELEASE_NOT_FOUND')
  }
  // Resolve the allowlisted installer within its own directory, even in an isolated build under .work.
  response.download(asset.fileName, asset.fileName, {
    root: dirname(asset.filePath),
    headers: {
      'Cache-Control': immutable
        ? 'public, max-age=31536000, immutable, no-transform'
        : 'public, max-age=0, must-revalidate, no-transform',
      'ETag': `"${sha256}"`,
    },
  }, (error) => {
    if (!error || request.aborted || response.destroyed) return
    if (response.headersSent) {
      response.destroy()
    } else if ((error as Error & { status?: number }).status === 416) {
      response.status(416).setHeader('Content-Length', '0')
      response.end()
    } else {
      next(error)
    }
  })
}

siteRouter.get('/releases/:releaseId/download', downloadRelease)
siteRouter.get('/releases/:releaseId/files/:sha256/:fileName', (request, response, next) => {
  return downloadRelease(request, response, next, true)
})

siteRouter.get('/models/:sha256/:fileName', async (request, response, next) => {
  const sha256 = String(request.params.sha256)
  const fileName = String(request.params.fileName)
  const filePath = await resolveModelAsset(sha256, fileName)
  response.download(filePath, fileName, {
    headers: {
      'Cache-Control': 'public, max-age=31536000, immutable, no-transform',
      'ETag': `"${sha256}"`,
    },
  }, error => {
    if (!error || request.aborted || response.destroyed) return
    if (response.headersSent) response.destroy()
    else if ((error as { status?: number }).status === 416) response.status(416).end()
    else next(error)
  })
})
