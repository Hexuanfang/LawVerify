import original from '../../../app/vite.config.ts'

export default (context) => {
  const config = original(context)
  return {
    ...config,
    plugins: config.plugins.filter(plugin => !['superdoc-license', 'pdf-preview-assets'].includes(plugin.name)),
    define: { ...config.define, __RELEASE_LOGIN_BASE_URL__: JSON.stringify('http://127.0.0.1:38087') },
  }
}
