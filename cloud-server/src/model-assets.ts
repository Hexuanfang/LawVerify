import { lstat, realpath } from 'node:fs/promises'
import path from 'node:path'

import { config } from './config.js'
import { AppError } from './core/app-error.js'
import { getReleaseSha256 } from './release-checksum.js'

export async function resolveModelAsset(sha256: string, fileName: string) {
  const notFound = () => new AppError('未找到请求的模型资源。', 404, 'MODEL_NOT_FOUND')
  if (!/^[a-f0-9]{64}$/.test(sha256) || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/.test(fileName)) {
    throw notFound()
  }
  const directory = path.resolve(config.cloudServerRoot, '..', 'deploy', 'models')
  const filePath = path.join(directory, sha256, fileName)
  try {
    const root = await realpath(directory)
    const actual = await realpath(filePath)
    const info = await lstat(filePath)
    if (!info.isFile() || actual !== path.join(root, sha256, fileName) || await getReleaseSha256(filePath) !== sha256) {
      throw notFound()
    }
    return filePath
  } catch (error) {
    if (['ENOENT', 'ENOTDIR'].includes((error as NodeJS.ErrnoException).code ?? '')) throw notFound()
    throw error
  }
}
