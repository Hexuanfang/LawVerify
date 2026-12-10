const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { prepareParserResources } = require('./parser-resources.cjs')

const project = path.resolve(__dirname, '../..')
const scratch = path.join(project, '.work')
const modelNames = ['PP-OCRv6_det_tiny.onnx', 'PP-OCRv6_rec_tiny.onnx',
  'ch_ppocr_mobile_v2.0_cls_infer.onnx', 'PP-LCNet_x1_0_doc_ori.onnx']

test('Textualization 打包只带解析核心、当前架构运行时和模型', () => {
  fs.mkdirSync(scratch, { recursive: true })
  const directory = fs.mkdtempSync(path.join(scratch, 'textualization-package-'))
  const workerRoot = path.join(directory, 'document-parser')
  const runtime = path.join(directory, '.work/textualization-runtime')
  const models = path.join(directory, '.work/textualization-models')
  const executable = process.platform === 'win32' ? 'python.exe' : 'bin/python3'
  fs.mkdirSync(path.join(workerRoot, 'textualization'), { recursive: true })
  fs.mkdirSync(path.dirname(path.join(runtime, executable)), { recursive: true })
  fs.mkdirSync(models, { recursive: true })
  const rapidOcrPackage = path.join(runtime, 'Lib/site-packages/rapidocr')
  fs.mkdirSync(path.join(rapidOcrPackage, 'models'), { recursive: true })
  fs.writeFileSync(path.join(rapidOcrPackage, 'models/unused.onnx'), 'unused bundled model')
  fs.writeFileSync(path.join(rapidOcrPackage, '__init__.py'), '# fixture')
  for (const name of ['worker.py', 'parsing.py', 'http-worker-pool.mjs',
    'desktop-resources.mjs', 'worker-pool.ts', 'textualization/core.py', 'textualization/LICENSE.txt']) {
    fs.writeFileSync(path.join(workerRoot, name), 'fixture')
  }
  fs.mkdirSync(path.join(workerRoot, 'textualization/web_test'))
  fs.writeFileSync(path.join(runtime, executable), 'fixture')
  fs.writeFileSync(path.join(runtime, 'lawverify-runtime.json'), JSON.stringify({
    platform: process.platform, architecture: process.arch, engineVersion: 'textualization-0.4.0',
  }))
  for (const name of modelNames) {
    fs.writeFileSync(path.join(models, name), 'fixture')
  }
  const target = path.join(directory, 'packaged')
  prepareParserResources(path.join(directory, 'server'), target)
  assert.ok(fs.existsSync(path.join(target, 'python/textualization/core.py')))
  assert.ok(fs.existsSync(path.join(target, 'python/textualization/LICENSE.txt')))
  assert.ok(fs.existsSync(path.join(target, 'textualization-models/PP-OCRv6_det_tiny.onnx')))
  assert.ok(fs.existsSync(path.join(target, 'python-runtime/Lib/site-packages/rapidocr/__init__.py')))
  assert.ok(!fs.existsSync(path.join(target, 'python-runtime/Lib/site-packages/rapidocr/models')))
  assert.ok(!fs.existsSync(path.join(target, 'python/textualization/web_test')))
  assert.throws(() => prepareParserResources(path.join(directory, 'server'), path.join(directory, 'wrong'), {
    runtime, arch: process.arch === 'x64' ? 'arm64' : 'x64',
  }), /架构/)
})

test('按需模式生成固定清单和独立资源包，安装目录只保留脚本', { skip: process.platform !== 'win32' }, () => {
  fs.mkdirSync(scratch, { recursive: true })
  const directory = fs.mkdtempSync(path.join(scratch, 'parser-download-package-'))
  const source = path.join(directory, 'server')
  const runtime = path.join(directory, '.work/textualization-runtime')
  const models = path.join(directory, '.work/textualization-models')
  const workers = path.join(directory, 'document-parser')
  fs.mkdirSync(runtime, { recursive: true })
  fs.mkdirSync(models, { recursive: true })
  fs.writeFileSync(path.join(runtime, 'python.exe'), 'fixture')
  fs.writeFileSync(path.join(runtime, 'lawverify-runtime.json'), JSON.stringify({
    platform: process.platform, architecture: process.arch, engineVersion: 'textualization-0.4.0',
  }))
  fs.mkdirSync(path.join(runtime, 'Lib/__pycache__'), { recursive: true })
  fs.writeFileSync(path.join(runtime, 'Lib/__pycache__/unused.pyc'), 'cache')
  for (const name of modelNames) fs.writeFileSync(path.join(models, name), 'model')
  fs.mkdirSync(workers)
  for (const name of ['worker.py', 'http-worker-pool.mjs', 'desktop-resources.mjs', 'worker-pool.ts']) {
    fs.writeFileSync(path.join(workers, name), 'fixture')
  }
  const target = path.join(directory, 'packaged')
  const outputDirectory = path.join(directory, 'release/parser-resources')
  prepareParserResources(source, target, { mode: 'download', outputDirectory, baseUrl: 'https://lawverify.zhijing.fun' })
  const manifest = JSON.parse(fs.readFileSync(path.join(target, 'parser-resource.json'), 'utf8'))
  assert.match(manifest.sha256, /^[a-f0-9]{64}$/)
  assert.equal(manifest.platform, 'win32')
  assert.equal(manifest.arch, process.arch)
  assert.equal(manifest.url, `https://lawverify.zhijing.fun/api/web/parser-resources/${manifest.sha256}.tar.gz`)
  assert.equal(fs.statSync(path.join(outputDirectory, `${manifest.sha256}.tar.gz`)).size, manifest.size)
  assert.ok(fs.existsSync(path.join(target, 'python/worker.py')))
  assert.ok(!fs.existsSync(path.join(target, 'python-runtime')))
  assert.ok(!fs.existsSync(path.join(target, 'textualization-models')))
  const { execFileSync } = require('node:child_process')
  const listing = execFileSync('tar', ['-tzf', path.join(outputDirectory, `${manifest.sha256}.tar.gz`)], { encoding: 'utf8' })
  assert.match(listing, /python-runtime\/python.exe/)
  assert.match(listing, /textualization-models\/PP-OCRv6_det_tiny.onnx/)
  assert.ok(!listing.includes('__pycache__'))
  const nextTarget = path.join(directory, 'packaged-again')
  fs.utimesSync(path.join(runtime, 'python.exe'), new Date(), new Date(Date.now() + 5000))
  prepareParserResources(source, nextTarget, { mode: 'download', outputDirectory })
  const nextManifest = JSON.parse(fs.readFileSync(path.join(nextTarget, 'parser-resource.json'), 'utf8'))
  assert.equal(nextManifest.sha256, manifest.sha256, '相同资源内容在重新构建时应复用相同资源包')
})
