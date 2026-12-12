import { Router } from 'express'
import { z } from 'zod'

import { getAdminDashboard, getAdminUsers, getAdminUsage, getAdminUsageActivity } from '../admin-service.js'
import { grantAdminUserPoints, maxUserPointGrant } from '../admin-point-service.js'
import { deleteAdminUser } from '../admin-user-deletion.js'
import { approveCocreateApplication, cocreateSearchSchema, grantCocreatePoints, searchCocreateApplications } from '../cocreate-service.js'
import { AppError } from '../core/app-error.js'
import { getAdminFeedbackInsights, listAdminFeedback, updateAdminFeedbackStatus } from '../feedback-service.js'
import { sendSuccess } from '../http.js'
import { authenticate, requirePlatformAdmin } from '../middleware/authenticate.js'
import { getProductAnalytics } from '../analytics-service.js'

export const adminRouter = Router()

const feedbackUpdateSchema = z.object({
  status: z.enum(['pending', 'reviewing', 'resolved', 'ignored']),
  adminNote: z.string().max(500, '管理员备注请控制在 500 字以内。').optional(),
})
const feedbackQueueSchema = z.object({
  view: z.literal('queue'),
  query: z.string().trim().max(254).default(''),
  status: z.enum(['all', 'pending', 'reviewing', 'resolved', 'ignored']).default('all'),
  type: z.enum(['all', 'bug', 'suggestion', 'experience', 'other']).default('all'),
  page: z.coerce.number<string>().int().min(1).max(100_000).default(1),
})
const cocreateGrantSchema = z.strictObject({ idempotencyKey: z.uuidv4(), recipientUserId: z.uuidv4() })
const grantAmountMessage = '请输入有效范围内的正整数积分。'
const userGrantSchema = z.strictObject({
  points: z.number(grantAmountMessage).int(grantAmountMessage).min(1, grantAmountMessage).max(maxUserPointGrant, grantAmountMessage),
  idempotencyKey: z.uuidv4(),
})
const userDeleteSchema = z.strictObject({
  email: z.string().trim().min(1, '请输入要删除用户的完整邮箱。').max(254),
})

adminRouter.use(authenticate)
adminRouter.use(requirePlatformAdmin)

adminRouter.post('/cocreate/applications/search', async (req, res) => {
  const filters = cocreateSearchSchema.parse(req.body ?? {})
  res.setHeader('Cache-Control', 'no-store')
  sendSuccess(res, await searchCocreateApplications(filters))
})

adminRouter.patch('/cocreate/applications/:id/approve', async (req, res) => {
  const id = z.uuidv4().parse(req.params.id)
  res.setHeader('Cache-Control', 'no-store')
  sendSuccess(res, await approveCocreateApplication(id, req.actor!.userId))
})

adminRouter.post('/cocreate/applications/:id/grant-points', async (req, res) => {
  const id = z.uuidv4().parse(req.params.id)
  const { idempotencyKey, recipientUserId } = cocreateGrantSchema.parse(req.body)
  res.setHeader('Cache-Control', 'no-store')
  const result = await grantCocreatePoints(id, idempotencyKey, recipientUserId, req.actor!.userId).catch(error => {
    if (error instanceof AppError) throw error
    throw new AppError('暂时无法发放积分，请稍后重试。', 500, 'COCREATE_POINTS_UNAVAILABLE')
  })
  sendSuccess(res, result)
})

adminRouter.get('/analytics', async (_req, res) => {
  res.json({ success: true, data: await getProductAnalytics() })
})

adminRouter.get('/dashboard', async (req, res, next) => {
  try {
    const data = await getAdminDashboard()
    res.json({ success: true, data })
  } catch (error) {
    next(error)
  }
})

adminRouter.get('/users', async (req, res, next) => {
  try {
    const data = await getAdminUsers()
    res.setHeader('Cache-Control', 'no-store')
    res.json({ success: true, data })
  } catch (error) {
    next(error)
  }
})

adminRouter.delete('/users/:id', async (req, res) => {
  const userId = z.uuid().parse(req.params.id).toLowerCase()
  const { email } = userDeleteSchema.parse(req.body)
  res.setHeader('Cache-Control', 'no-store')
  const result = await deleteAdminUser(userId, email, req.actor!).catch(error => {
    if (error instanceof AppError) throw error
    throw new AppError('暂时无法删除用户，请稍后重试。', 500, 'ADMIN_USER_DELETE_UNAVAILABLE')
  })
  sendSuccess(res, result)
})

adminRouter.post('/users/:id/grant-points', async (req, res) => {
  const userId = z.uuid().parse(req.params.id).toLowerCase()
  const { points, idempotencyKey } = userGrantSchema.parse(req.body)
  res.setHeader('Cache-Control', 'no-store')
  const result = await grantAdminUserPoints(userId, points, idempotencyKey, req.actor!.userId).catch(error => {
    if (error instanceof AppError) throw error
    throw new AppError('暂时无法发放积分，请稍后重试。', 500, 'ADMIN_POINTS_UNAVAILABLE')
  })
  sendSuccess(res, result)
})

adminRouter.get('/usage', async (req, res, next) => {
  try {
    const data = await getAdminUsage()
    res.json({ success: true, data })
  } catch (error) {
    next(error)
  }
})

adminRouter.get('/usage/activity', async (_req, res) => {
  res.setHeader('Cache-Control', 'no-store')
  sendSuccess(res, await getAdminUsageActivity())
})

adminRouter.get('/feedback', async (req, res, next) => {
  try {
    res.setHeader('Cache-Control', 'no-store')
    const data = req.query.view === 'queue'
      ? await listAdminFeedback(feedbackQueueSchema.parse(req.query))
      : await getAdminFeedbackInsights()
    res.json({ success: true, data })
  } catch (error) {
    next(error)
  }
})

adminRouter.patch('/feedback/:feedbackId', async (req, res, next) => {
  try {
    const payload = feedbackUpdateSchema.parse(req.body ?? {})
    const data = await updateAdminFeedbackStatus(req.actor!, req.params.feedbackId, payload)
    res.json({ success: true, data })
  } catch (error) {
    next(error)
  }
})
